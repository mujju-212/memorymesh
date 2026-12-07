"""SQLite persistence, incremental rebuild, impact analysis, and export for the code graph."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import xml.etree.ElementTree as ET
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator

from memorymesh.codegraph.model import ClaimRef, CodeEdge, CodeNode, ImpactReport
from memorymesh.codegraph.python_ast import FileParseResult, parse_python_file, resolve_import_edges
from memorymesh.scan.walker import SkipFile, list_project_files, read_file
from memorymesh.workspace import DEFAULT_IGNORE

_GRAPH_SCHEMA = """
CREATE TABLE IF NOT EXISTS ws_code_nodes (
    project_id TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
    node_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,
    path       TEXT NOT NULL,
    name       TEXT NOT NULL,
    sha        TEXT NOT NULL,
    lang       TEXT NOT NULL,
    PRIMARY KEY (project_id, node_id)
);
CREATE INDEX IF NOT EXISTS idx_ws_code_nodes_path ON ws_code_nodes(project_id, path);

CREATE TABLE IF NOT EXISTS ws_code_edges (
    project_id TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
    src        TEXT NOT NULL,
    dst        TEXT NOT NULL,
    kind       TEXT NOT NULL,
    PRIMARY KEY (project_id, src, dst, kind)
);
CREATE INDEX IF NOT EXISTS idx_ws_code_edges_dst ON ws_code_edges(project_id, dst, kind);

CREATE TABLE IF NOT EXISTS ws_claim_refs (
    project_id TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
    fact_id    TEXT NOT NULL,
    node_id    TEXT NOT NULL,
    reason     TEXT NOT NULL,
    PRIMARY KEY (project_id, fact_id, node_id)
);
CREATE INDEX IF NOT EXISTS idx_ws_claim_refs_node ON ws_claim_refs(project_id, node_id);
"""


@contextmanager
def _connect(db_path: str | Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        yield conn
    finally:
        conn.close()


class CodeGraphStore:
    """Derived, rebuildable code graph backed by ws_code_* tables."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        with _connect(self.db_path) as conn:
            conn.executescript(_GRAPH_SCHEMA)

    def clear_project(self, project_id: str) -> None:
        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM ws_claim_refs WHERE project_id=?", (project_id,))
                conn.execute("DELETE FROM ws_code_edges WHERE project_id=?", (project_id,))
                conn.execute("DELETE FROM ws_code_nodes WHERE project_id=?", (project_id,))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def build_project(
        self,
        project_id: str,
        project_dir: Path,
        ignore: Iterable[str] = DEFAULT_IGNORE,
        *,
        full_rebuild: bool = False,
    ) -> dict[str, int]:
        """Build or rebuild the Python AST graph for a project."""
        del full_rebuild  # derived tables are rebuilt cleanly from AST parse
        root = Path(project_dir).resolve()
        py_files = [p for p in list_project_files(root, ignore) if p.endswith(".py")]

        parsed: list[FileParseResult] = []
        skipped = 0
        for rel in py_files:
            try:
                data, text = read_file(root, rel)
            except SkipFile:
                skipped += 1
                continue
            sha = hashlib.sha256(data).hexdigest()
            res = parse_python_file(project_id, rel, text, sha)
            if res is None:
                skipped += 1
                continue
            parsed.append(res)

        all_nodes: list[CodeNode] = []
        all_edges: list[CodeEdge] = []
        for pf in parsed:
            all_nodes.extend(pf.nodes)
            all_edges.extend(pf.local_edges)
        pkg_prefix = root.name if (root / "__init__.py").is_file() else None
        all_edges.extend(resolve_import_edges(project_id, parsed, package_prefix=pkg_prefix))

        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM ws_code_edges WHERE project_id=?", (project_id,))
                conn.execute("DELETE FROM ws_code_nodes WHERE project_id=?", (project_id,))
                conn.executemany(
                    "INSERT OR REPLACE INTO ws_code_nodes(project_id,node_id,kind,path,name,sha,lang) "
                    "VALUES(?,?,?,?,?,?,?)",
                    [(n.project_id, n.node_id, n.kind, n.path, n.name, n.sha, n.lang) for n in all_nodes],
                )
                conn.executemany(
                    "INSERT OR IGNORE INTO ws_code_edges(project_id,src,dst,kind) VALUES(?,?,?,?)",
                    [(e.project_id, e.src, e.dst, e.kind) for e in all_edges],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        return {
            "files_parsed": len(parsed),
            "files_skipped": skipped,
            "nodes": len(all_nodes),
            "edges": len(all_edges),
        }

    def link_claims(self, project_id: str, facts: Iterable[dict]) -> int:
        """Link MemoryMesh facts to code nodes when subject/value references a file or module."""
        with _connect(self.db_path) as conn:
            node_rows = conn.execute(
                "SELECT node_id, kind, path, name FROM ws_code_nodes "
                "WHERE project_id=? AND kind IN ('file', 'module', 'class')",
                (project_id,),
            ).fetchall()

        refs: list[ClaimRef] = []
        seen: set[tuple[str, str]] = set()
        prefix = f"project:{project_id}/"

        for f in facts:
            ent = str(f.get("entity_id") or f.get("entity") or "")
            if ent.startswith("project:") and ent != f"project:{project_id}" and not ent.startswith(prefix):
                continue
            fid = str(f.get("fact_id") or "")
            if not fid:
                continue
            local_ent = ent[len(prefix) :] if ent.startswith(prefix) else ("" if ent == f"project:{project_id}" else ent)
            hay = f"{local_ent} {f.get('value', '')}".lower()
            for nr in node_rows:
                nid = str(nr["node_id"])
                path_l = str(nr["path"]).lower()
                name_l = str(nr["name"]).lower()
                matched_reason: str | None = None
                if path_l and path_l in hay:
                    matched_reason = "path_match"
                elif nr["kind"] == "module" and len(name_l) >= 4 and name_l in hay:
                    matched_reason = "module_match"
                elif nr["kind"] == "class" and len(name_l) >= 4 and re.search(rf"\b{re.escape(name_l)}\b", hay):
                    matched_reason = "symbol_match"
                if matched_reason and (fid, nid) not in seen:
                    seen.add((fid, nid))
                    refs.append(ClaimRef(project_id, fid, nid, matched_reason))

        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM ws_claim_refs WHERE project_id=?", (project_id,))
                conn.executemany(
                    "INSERT OR IGNORE INTO ws_claim_refs(project_id,fact_id,node_id,reason) VALUES(?,?,?,?)",
                    [(r.project_id, r.fact_id, r.node_id, r.reason) for r in refs],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return len(refs)

    def impact(self, project_id: str, relpath: str, *, facts_by_id: dict[str, dict] | None = None) -> ImpactReport:
        """Compute direct & transitive importers, related tests, and linked facts for a file."""
        norm = relpath.replace("\\", "/").lstrip("./")
        target_nid = f"file:{norm}"

        with _connect(self.db_path) as conn:
            edges = conn.execute(
                "SELECT src, dst, kind FROM ws_code_edges WHERE project_id=?",
                (project_id,),
            ).fetchall()
            node_rows = conn.execute(
                "SELECT node_id, kind, path, name FROM ws_code_nodes WHERE project_id=?",
                (project_id,),
            ).fetchall()
            ref_rows = conn.execute(
                "SELECT fact_id, node_id, reason FROM ws_claim_refs WHERE project_id=?",
                (project_id,),
            ).fetchall()

        rev_imports: dict[str, set[str]] = {}
        tests_for: dict[str, set[str]] = {}
        defines: list[str] = []
        for e in edges:
            if e["kind"] == "imports":
                rev_imports.setdefault(e["dst"], set()).add(e["src"])
            elif e["kind"] == "tests":
                tests_for.setdefault(e["dst"], set()).add(e["src"])
            elif e["kind"] == "defines" and e["src"] == target_nid:
                defines.append(str(e["dst"]))

        direct = sorted(rev_imports.get(target_nid, set()))
        visited: set[str] = set()
        queue: deque[str] = deque(direct)
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for parent in rev_imports.get(cur, set()):
                if parent not in visited and parent != target_nid:
                    queue.append(parent)

        affected_files = {target_nid, *visited}
        rel_tests: set[str] = set()
        for af in affected_files:
            rel_tests.update(tests_for.get(af, set()))

        target_nodes = {r["node_id"] for r in node_rows if r["path"] == norm}
        linked: list[dict] = []
        seen_fids: set[str] = set()
        for rr in ref_rows:
            if rr["node_id"] in target_nodes and rr["fact_id"] not in seen_fids:
                seen_fids.add(rr["fact_id"])
                if facts_by_id and rr["fact_id"] in facts_by_id:
                    linked.append(facts_by_id[rr["fact_id"]])
                else:
                    linked.append({"fact_id": rr["fact_id"], "node_id": rr["node_id"], "reason": rr["reason"]})

        def _strip(nid: str) -> str:
            return nid[len("file:") :] if nid.startswith("file:") else nid

        return ImpactReport(
            project_id=project_id,
            target_path=norm,
            target_node_id=target_nid,
            direct_importers=tuple(_strip(x) for x in direct),
            transitive_importers=tuple(sorted(_strip(x) for x in visited)),
            related_tests=tuple(sorted(_strip(x) for x in rel_tests)),
            linked_facts=tuple(linked),
            defines=tuple(sorted(defines)),
        )

    def explain_module(self, project_id: str, relpath: str) -> dict:
        """Summarize what a file defines, imports, and is imported by."""
        norm = relpath.replace("\\", "/").lstrip("./")
        target_nid = f"file:{norm}"
        with _connect(self.db_path) as conn:
            nodes = conn.execute(
                "SELECT node_id, kind, name FROM ws_code_nodes WHERE project_id=? AND path=? ORDER BY kind, name",
                (project_id, norm),
            ).fetchall()
            outgoing = conn.execute(
                "SELECT dst, kind FROM ws_code_edges WHERE project_id=? AND src=? ORDER BY kind, dst",
                (project_id, target_nid),
            ).fetchall()
            incoming = conn.execute(
                "SELECT src, kind FROM ws_code_edges WHERE project_id=? AND dst=? ORDER BY kind, src",
                (project_id, target_nid),
            ).fetchall()
        return {
            "project_id": project_id,
            "path": norm,
            "nodes": [dict(r) for r in nodes],
            "imports": [r["dst"].removeprefix("file:") for r in outgoing if r["kind"] == "imports"],
            "imported_by": [r["src"].removeprefix("file:") for r in incoming if r["kind"] == "imports"],
            "tested_by": [r["src"].removeprefix("file:") for r in incoming if r["kind"] == "tests"],
        }

    def nearby_fact_ids(self, project_id: str, paths: Iterable[str]) -> list[str]:
        """Return fact_ids linked to the given file paths or their 1-hop neighbors."""
        norm_paths = {p.replace("\\", "/").lstrip("./") for p in paths if p}
        if not norm_paths:
            return []
        file_nids = {f"file:{p}" for p in norm_paths}
        with _connect(self.db_path) as conn:
            edges = conn.execute(
                "SELECT src, dst FROM ws_code_edges WHERE project_id=? AND kind='imports'",
                (project_id,),
            ).fetchall()
            neighbor_files = set(file_nids)
            for e in edges:
                if e["src"] in file_nids:
                    neighbor_files.add(e["dst"])
                if e["dst"] in file_nids:
                    neighbor_files.add(e["src"])
            neighbor_paths = [n.removeprefix("file:") for n in neighbor_files]
            ph = ",".join("?" for _ in neighbor_paths)
            nodes = [
                r["node_id"]
                for r in conn.execute(
                    f"SELECT node_id FROM ws_code_nodes WHERE project_id=? AND path IN ({ph})",
                    [project_id, *neighbor_paths],
                ).fetchall()
            ]
            if not nodes:
                return []
            ph_n = ",".join("?" for _ in nodes)
            rows = conn.execute(
                f"SELECT DISTINCT fact_id FROM ws_claim_refs WHERE project_id=? AND node_id IN ({ph_n})",
                [project_id, *nodes],
            ).fetchall()
        return [str(r["fact_id"]) for r in rows]

    def export(self, project_id: str, fmt: str = "json") -> str:
        """Export the file-level code graph as JSON, Mermaid, or GraphML."""
        with _connect(self.db_path) as conn:
            nodes = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM ws_code_nodes WHERE project_id=? AND kind='file' ORDER BY node_id",
                    (project_id,),
                ).fetchall()
            ]
            edges = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM ws_code_edges WHERE project_id=? AND kind IN ('imports','tests') "
                    "ORDER BY src, dst, kind",
                    (project_id,),
                ).fetchall()
            ]
        fmt_norm = fmt.strip().lower()
        if fmt_norm == "json":
            return json.dumps({"nodes": nodes, "edges": edges}, indent=2)
        if fmt_norm == "mermaid":
            lines = ["graph LR"]
            id_map = {n["node_id"]: f"f{i}" for i, n in enumerate(nodes)}
            for n in nodes:
                lbl = n["path"].replace('"', "'")
                lines.append(f'  {id_map[n["node_id"]]}["{lbl}"]')
            for e in edges:
                if e["src"] in id_map and e["dst"] in id_map:
                    lines.append(f"  {id_map[e['src']]} -->|{e['kind']}| {id_map[e['dst']]}")
            return "\n".join(lines)
        if fmt_norm == "graphml":
            root = ET.Element("graphml", xmlns="http://graphml.graphdrawing.org/xmlns")
            ET.SubElement(root, "key", id="d_path", **{"for": "node", "attr.name": "path", "attr.type": "string"})
            ET.SubElement(root, "key", id="d_kind", **{"for": "edge", "attr.name": "kind", "attr.type": "string"})
            g = ET.SubElement(root, "graph", id=f"codegraph-{project_id}", edgedefault="directed")
            for n in nodes:
                el = ET.SubElement(g, "node", id=n["node_id"])
                d = ET.SubElement(el, "data", key="d_path")
                d.text = n["path"]
            for i, e in enumerate(edges):
                el = ET.SubElement(g, "edge", id=f"e{i}", source=e["src"], target=e["dst"])
                d = ET.SubElement(el, "data", key="d_kind")
                d.text = e["kind"]
            return ET.tostring(root, encoding="unicode")
        raise ValueError(f"Unsupported format {fmt!r}; expected json, mermaid, or graphml")

    def state_hash(self, project_id: str) -> str:
        """Deterministic SHA-256 hash of a project's code graph for rebuild-equivalence checks."""
        with _connect(self.db_path) as conn:
            nodes = [
                dict(r)
                for r in conn.execute(
                    "SELECT node_id, kind, path, name, sha, lang FROM ws_code_nodes "
                    "WHERE project_id=? ORDER BY node_id",
                    (project_id,),
                ).fetchall()
            ]
            edges = [
                dict(r)
                for r in conn.execute(
                    "SELECT src, dst, kind FROM ws_code_edges WHERE project_id=? ORDER BY src, dst, kind",
                    (project_id,),
                ).fetchall()
            ]
        payload = json.dumps({"nodes": nodes, "edges": edges}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
