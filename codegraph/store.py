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
from memorymesh.codegraph.polyglot import (
    extract_go_imports,
    extract_js_imports,
    extract_rust_targets,
    is_polyglot_test_file,
    load_go_modules,
    load_ts_path_aliases,
    resolve_go_targets,
    resolve_js_target,
)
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

CREATE TABLE IF NOT EXISTS ws_cg_file_hashes (
    project_id TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
    relpath    TEXT NOT NULL,
    sha256     TEXT NOT NULL,
    PRIMARY KEY (project_id, relpath)
);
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



def _detect_source_roots(root: Path, relpaths: Iterable[str]) -> list[str]:
    """Detect Python source roots in a monorepo (subdirectories with manifests/entry scripts/src)."""
    markers = {
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "requirements.txt",
        "pipfile",
        "poetry.lock",
        "uv.lock",
        "manage.py",
        "run.py",
        "wsgi.py",
        "asgi.py",
    }
    roots: set[str] = set()
    for rel in relpaths:
        parts = rel.split("/")
        fname = parts[-1].lower()
        parent = "/".join(parts[:-1])
        if fname in markers and parent:
            roots.add(parent)
        if fname == "pyproject.toml":
            try:
                import tomllib
                data = tomllib.loads((root / rel).read_text(encoding="utf-8"))
                tool = data.get("tool") or {}
                pkg_dir = (tool.get("setuptools") or {}).get("package-dir") or {}
                if isinstance(pkg_dir, dict):
                    for pkg_name, mapped in pkg_dir.items():
                        if str(pkg_name).strip() == "" and str(mapped).strip() not in {".", "", "./"}:
                            sub = str(mapped).strip().strip("./")
                            cand = f"{parent}/{sub}" if parent else sub
                            roots.add(cand)
                find_where = ((tool.get("setuptools") or {}).get("packages") or {}).get("find", {}).get("where")
                pytest_pp = (tool.get("pytest") or {}).get("ini_options", {}).get("pythonpath")
                ruff_src = (tool.get("ruff") or {}).get("src")
                isort_src = (tool.get("isort") or {}).get("src_paths")
                pyright_ep = (tool.get("pyright") or {}).get("extraPaths")
                mypy_path = (tool.get("mypy") or {}).get("mypy_path")
                for raw_list in (find_where, pytest_pp, ruff_src, isort_src, pyright_ep, mypy_path):
                    items = [raw_list] if isinstance(raw_list, str) else (raw_list if isinstance(raw_list, list) else [])
                    for item in items:
                        if isinstance(item, str):
                            sub = item.replace("\\", "/").strip().strip("./")
                            if sub and sub != ".":
                                roots.add(f"{parent}/{sub}" if parent else sub)
            except Exception:
                pass
    return sorted(roots)


def _detect_package_prefix(root: Path) -> str | None:
    """Detect Python import package prefix from pyproject.toml package-dir/project.name or folder name."""
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            import tomllib
            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            pkg_dir = (data.get("tool") or {}).get("setuptools", {}).get("package-dir") or {}
            if isinstance(pkg_dir, dict):
                for pkg_name, mapped in pkg_dir.items():
                    if str(mapped).strip() in {".", "", "./"} and pkg_name:
                        return str(pkg_name).strip()
            proj_name = (data.get("project") or {}).get("name")
            if proj_name and (root / "__init__.py").is_file():
                return str(proj_name).strip().replace("-", "_")
        except Exception:
            pass
    return root.name if (root / "__init__.py").is_file() else None


_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[^'"]+\s+from\s+)?|require\s*\(\s*)['"](\.\.?/[^'"]+)['"]""",
)
_JS_CLASS_RE = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?class\s+([A-Z][A-Za-z0-9_]*)", re.M)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", re.M
)
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>",
    re.M,
)
_JS_METHOD_RE = re.compile(r"^\s{2,4}(?:async\s+)?([a-zA-Z_$][A-Za-z0-9_$]*)\s*\([^)]*\)\s*\{", re.M)
_JS_CONTROL_WORDS = {"if", "for", "while", "switch", "catch", "constructor", "return", "else", "try"}

_GO_FUNC_RE = re.compile(r"^func\s+(?:\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.M)
_GO_TYPE_RE = re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface)\b", re.M)
_RUST_FN_RE = re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]", re.M)
_RUST_TYPE_RE = re.compile(r"^\s*(?:pub\s+)?(?:struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_JAVA_CLASS_RE = re.compile(r"^\s*(?:public|private|protected)?\s*(?:abstract|final)?\s*(?:class|interface|enum)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_JAVA_METHOD_RE = re.compile(r"^\s*(?:public|private|protected)\s+(?:static\s+)?[A-Za-z0-9_<>,\[\]\s]+?\s+([a-z][A-Za-z0-9_]*)\s*\(", re.M)
_SQL_TABLE_RE = re.compile(r"""CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"']?([A-Za-z_][A-Za-z0-9_.]*)[`"']?""", re.I)
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+\.md)\)")
_MD_HEADING_RE = re.compile(r"^#{1,2}\s+(.{3,80})$", re.M)


def _index_polyglot_files(
    project_id: str,
    root: Path,
    relpaths: list[str],
) -> tuple[list[CodeNode], list[CodeEdge]]:
    """Polyglot file, symbol, and import indexing for JS/TS/TSX, Go, Rust, Java, C/C++, SQL, Markdown, and PDF."""
    ext_lang = {
        ".ts": "typescript",
        ".tsx": "typescript",
        ".js": "javascript",
        ".jsx": "javascript",
        ".mts": "typescript",
        ".cts": "typescript",
        ".mjs": "javascript",
        ".cjs": "javascript",
        ".go": "go",
        ".rs": "rust",
        ".java": "java",
        ".c": "c",
        ".cpp": "cpp",
        ".h": "c",
        ".sql": "sql",
        ".md": "markdown",
        ".pdf": "pdf",
    }
    rel_set = set(relpaths)
    ts_configs = load_ts_path_aliases(root, relpaths)
    go_modules = load_go_modules(root, relpaths)
    go_files_by_dir: dict[str, list[str]] = {}
    for r in relpaths:
        if r.endswith(".go") and not r.endswith("_test.go"):
            d = "" if "/" not in r else r.rsplit("/", 1)[0]
            go_files_by_dir.setdefault(d, []).append(r)
    nodes: list[CodeNode] = []
    edges: list[CodeEdge] = []

    for rel in relpaths:
        suffix = Path(rel).suffix.lower()
        lang = ext_lang.get(suffix)
        if not lang:
            continue

        if lang == "pdf":
            pdf_path = root / rel
            if not pdf_path.is_file():
                continue
            try:
                raw_bytes = pdf_path.read_bytes()
            except OSError:
                continue
            sha = hashlib.sha256(raw_bytes).hexdigest()
            fnid = f"file:{rel}"
            nodes.append(CodeNode(project_id, fnid, "file", rel, Path(rel).name, sha, "pdf"))
            try:
                import pypdf  # optional
                reader = pypdf.PdfReader(str(pdf_path))
                for idx, pg in enumerate(reader.pages[:10], start=1):
                    first_line = (pg.extract_text() or "").strip().splitlines()[0][:70] if (pg.extract_text() or "").strip() else ""
                    if first_line:
                        snid = f"section:{rel}:p{idx}"
                        nodes.append(CodeNode(project_id, snid, "section", rel, f"p.{idx}: {first_line}", sha, "pdf"))
                        edges.append(CodeEdge(project_id, fnid, snid, "defines"))
            except Exception:
                pass
            continue

        try:
            data, content = read_file(root, rel)
        except SkipFile:
            continue
        sha = hashlib.sha256(data).hexdigest()
        fnid = f"file:{rel}"
        nodes.append(CodeNode(project_id, fnid, "file", rel, Path(rel).name, sha, lang))

        base_dir = Path(rel).parent
        seen_syms: set[str] = set()

        def _add_sym(kind: str, sym_name: str) -> None:
            sym = sym_name.strip()
            if not sym or sym in seen_syms or sym in _JS_CONTROL_WORDS:
                return
            seen_syms.add(sym)
            snid = f"{kind}:{rel}:{sym}"
            nodes.append(CodeNode(project_id, snid, kind, rel, sym, sha, lang))
            edges.append(CodeEdge(project_id, fnid, snid, "defines"))

        if lang in {"typescript", "javascript"}:
            for m in _JS_CLASS_RE.finditer(content):
                _add_sym("class", m.group(1))
            for m in _JS_FUNC_RE.finditer(content):
                _add_sym("function", m.group(1))
            for m in _JS_ARROW_RE.finditer(content):
                _add_sym("function", m.group(1))
            for m in _JS_METHOD_RE.finditer(content):
                _add_sym("function", m.group(1))
            is_test = is_polyglot_test_file(rel, lang)
            for spec in extract_js_imports(content):
                hit = resolve_js_target(rel, spec, rel_set, ts_configs)
                if hit and hit != rel:
                    edges.append(CodeEdge(project_id, fnid, f"file:{hit}", "imports"))
                    if is_test:
                        edges.append(CodeEdge(project_id, fnid, f"file:{hit}", "tests"))
        elif lang == "go":
            for m in _GO_TYPE_RE.finditer(content):
                _add_sym("class", m.group(1))
            for m in _GO_FUNC_RE.finditer(content):
                _add_sym("function", m.group(1))
            is_test = is_polyglot_test_file(rel, lang)
            for spec in extract_go_imports(content):
                for tgt in resolve_go_targets(spec, go_modules, go_files_by_dir):
                    if tgt != rel:
                        edges.append(CodeEdge(project_id, fnid, f"file:{tgt}", "imports"))
                        if is_test:
                            edges.append(CodeEdge(project_id, fnid, f"file:{tgt}", "tests"))
            if is_test:
                pkg_dir = "" if "/" not in rel else rel.rsplit("/", 1)[0]
                for peer in go_files_by_dir.get(pkg_dir, []):
                    if peer != rel:
                        edges.append(CodeEdge(project_id, fnid, f"file:{peer}", "tests"))
        elif lang == "rust":
            for m in _RUST_TYPE_RE.finditer(content):
                _add_sym("class", m.group(1))
            for m in _RUST_FN_RE.finditer(content):
                _add_sym("function", m.group(1))
            is_test = is_polyglot_test_file(rel, lang)
            for tgt in extract_rust_targets(rel, content, rel_set):
                edges.append(CodeEdge(project_id, fnid, f"file:{tgt}", "imports"))
                if is_test:
                    edges.append(CodeEdge(project_id, fnid, f"file:{tgt}", "tests"))
        elif lang == "java":
            for m in _JAVA_CLASS_RE.finditer(content):
                _add_sym("class", m.group(1))
            for m in _JAVA_METHOD_RE.finditer(content):
                _add_sym("function", m.group(1))
        elif lang == "sql":
            for m in _SQL_TABLE_RE.finditer(content):
                _add_sym("table", m.group(1))
        elif lang == "markdown":
            for m in _MD_HEADING_RE.finditer(content):
                heading = re.sub(r"[^A-Za-z0-9 _.:/()-]", "", m.group(1)).strip()
                if len(heading) >= 3 and len(seen_syms) < 8:
                    _add_sym("section", heading[:60])
            for m in _MD_LINK_RE.finditer(content):
                raw_target = m.group(1)
                cand = (base_dir / raw_target).as_posix()
                if cand in rel_set:
                    edges.append(CodeEdge(project_id, fnid, f"file:{cand}", "references"))
    return nodes, edges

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
                conn.execute("DELETE FROM ws_cg_file_hashes WHERE project_id=?", (project_id,))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _compute_file_sha(self, root: Path, rel: str) -> str | None:
        try:
            if rel.lower().endswith(".pdf"):
                return hashlib.sha256((root / rel).read_bytes()).hexdigest()
            data, _ = read_file(root, rel)
            return hashlib.sha256(data).hexdigest()
        except (SkipFile, OSError):
            return None

    def build_project(
        self,
        project_id: str,
        project_dir: Path,
        ignore: Iterable[str] = DEFAULT_IGNORE,
        *,
        full_rebuild: bool = False,
    ) -> dict[str, int]:
        """Build or incrementally rebuild the Python AST & polyglot code graph for a project."""
        from datetime import datetime, timezone
        from memorymesh.registry import ProjectRegistry

        _POLY_EXTS = {
            ".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs",
            ".go", ".rs", ".java", ".c", ".cpp", ".h", ".sql", ".md", ".pdf",
        }
        root = Path(project_dir).resolve()
        all_rel_files = list_project_files(root, ignore)
        tracked_files = [
            p for p in all_rel_files
            if p.endswith(".py") or Path(p).suffix.lower() in _POLY_EXTS
        ]

        prior_hashes: dict[str, str] = {}
        if not full_rebuild:
            with _connect(self.db_path) as conn:
                rows = conn.execute(
                    "SELECT relpath, sha256 FROM ws_cg_file_hashes WHERE project_id=?",
                    (project_id,),
                ).fetchall()
                prior_hashes = {str(r["relpath"]): str(r["sha256"]) for r in rows}

        do_full = full_rebuild or not prior_hashes

        current_hashes: dict[str, str] = {}
        skipped = 0
        for rel in tracked_files:
            sha = self._compute_file_sha(root, rel)
            if sha is None:
                skipped += 1
                continue
            current_hashes[rel] = sha

        if not do_full:
            deleted_files = sorted(set(prior_hashes) - set(current_hashes))
            changed_files = sorted(
                r for r, sha in current_hashes.items() if prior_hashes.get(r) != sha
            )
            unchanged_count = len(current_hashes) - len(changed_files)
            if not deleted_files and not changed_files:
                with _connect(self.db_path) as conn:
                    node_cnt = conn.execute(
                        "SELECT COUNT(*) FROM ws_code_nodes WHERE project_id=?", (project_id,)
                    ).fetchone()[0]
                    edge_cnt = conn.execute(
                        "SELECT COUNT(*) FROM ws_code_edges WHERE project_id=?", (project_id,)
                    ).fetchone()[0]
                return {
                    "files_parsed": 0,
                    "files_skipped": skipped,
                    "files_unchanged": unchanged_count,
                    "files_deleted": 0,
                    "nodes": int(node_cnt),
                    "edges": int(edge_cnt),
                }

            changed_set = set(changed_files)
            stale_paths = set(deleted_files) | changed_set
            changed_py = [r for r in changed_files if r.endswith(".py")]
            parsed: list[FileParseResult] = []
            for rel in changed_py:
                try:
                    data, text = read_file(root, rel)
                except SkipFile:
                    skipped += 1
                    continue
                sha = current_hashes.get(rel) or hashlib.sha256(data).hexdigest()
                res = parse_python_file(project_id, rel, text, sha)
                if res is None:
                    skipped += 1
                    continue
                parsed.append(res)

            new_nodes: list[CodeNode] = []
            new_edges: list[CodeEdge] = []
            for pf in parsed:
                new_nodes.extend(pf.nodes)
                new_edges.extend(pf.local_edges)

            if parsed:
                pkg_prefix = _detect_package_prefix(root)
                src_roots = _detect_source_roots(root, all_rel_files)
                new_edges.extend(
                    resolve_import_edges(project_id, parsed, package_prefix=pkg_prefix, source_roots=src_roots)
                )

            changed_poly = [r for r in changed_files if not r.endswith(".py")]
            if changed_poly:
                poly_nodes, poly_edges = _index_polyglot_files(project_id, root, changed_poly)
                new_nodes.extend(poly_nodes)
                new_edges.extend(poly_edges)

            with _connect(self.db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for rel in stale_paths:
                        old_nids = [
                            str(r["node_id"])
                            for r in conn.execute(
                                "SELECT node_id FROM ws_code_nodes WHERE project_id=? AND path=?",
                                (project_id, rel),
                            ).fetchall()
                        ]
                        if old_nids:
                            ph = ",".join("?" for _ in old_nids)
                            conn.execute(
                                f"DELETE FROM ws_code_edges WHERE project_id=? AND src IN ({ph})",
                                (project_id, *old_nids),
                            )
                            if rel in deleted_files:
                                conn.execute(
                                    f"DELETE FROM ws_code_edges WHERE project_id=? AND dst IN ({ph})",
                                    (project_id, *old_nids),
                                )
                                conn.execute(
                                    f"DELETE FROM ws_claim_refs WHERE project_id=? AND node_id IN ({ph})",
                                    (project_id, *old_nids),
                                )
                        conn.execute(
                            "DELETE FROM ws_code_nodes WHERE project_id=? AND path=?",
                            (project_id, rel),
                        )
                    for rel in deleted_files:
                        conn.execute(
                            "DELETE FROM ws_cg_file_hashes WHERE project_id=? AND relpath=?",
                            (project_id, rel),
                        )
                    conn.executemany(
                        "INSERT OR REPLACE INTO ws_code_nodes(project_id,node_id,kind,path,name,sha,lang) "
                        "VALUES(?,?,?,?,?,?,?)",
                        [(n.project_id, n.node_id, n.kind, n.path, n.name, n.sha, n.lang) for n in new_nodes],
                    )
                    conn.executemany(
                        "INSERT OR IGNORE INTO ws_code_edges(project_id,src,dst,kind) VALUES(?,?,?,?)",
                        [(e.project_id, e.src, e.dst, e.kind) for e in new_edges],
                    )
                    conn.executemany(
                        "INSERT OR REPLACE INTO ws_cg_file_hashes(project_id,relpath,sha256) VALUES(?,?,?)",
                        [(project_id, rel, current_hashes[rel]) for rel in changed_files if rel in current_hashes],
                    )
                    node_cnt = conn.execute(
                        "SELECT COUNT(*) FROM ws_code_nodes WHERE project_id=?", (project_id,)
                    ).fetchone()[0]
                    edge_cnt = conn.execute(
                        "SELECT COUNT(*) FROM ws_code_edges WHERE project_id=?", (project_id,)
                    ).fetchone()[0]
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise

            return {
                "files_parsed": len(parsed) + len(changed_poly),
                "files_skipped": skipped,
                "files_unchanged": unchanged_count,
                "files_deleted": len(deleted_files),
                "nodes": int(node_cnt),
                "edges": int(edge_cnt),
            }

        # Full rebuild path
        py_files = [p for p in all_rel_files if p.endswith(".py")]
        parsed = []
        for rel in py_files:
            try:
                data, text = read_file(root, rel)
            except SkipFile:
                continue
            sha = current_hashes.get(rel) or hashlib.sha256(data).hexdigest()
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
        pkg_prefix = _detect_package_prefix(root)
        src_roots = _detect_source_roots(root, all_rel_files)
        all_edges.extend(resolve_import_edges(project_id, parsed, package_prefix=pkg_prefix, source_roots=src_roots))
        poly_nodes, poly_edges = _index_polyglot_files(project_id, root, all_rel_files)
        all_nodes.extend(poly_nodes)
        all_edges.extend(poly_edges)

        ProjectRegistry(self.db_path)
        now_iso = datetime.now(timezone.utc).isoformat()
        rel_val = str(root)
        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                existing_proj = conn.execute(
                    "SELECT 1 FROM ws_projects WHERE project_id=?", (project_id,)
                ).fetchone()
                if existing_proj is None:
                    path_taken = conn.execute(
                        "SELECT 1 FROM ws_projects WHERE rel_path=?", (rel_val,)
                    ).fetchone()
                    safe_rel = f"{rel_val}#{project_id}" if path_taken is not None else rel_val
                    conn.execute(
                        "INSERT OR IGNORE INTO ws_projects(project_id, name, rel_path, created_at) "
                        "VALUES(?, ?, ?, ?)",
                        (project_id, project_id, safe_rel, now_iso),
                    )
                conn.execute("DELETE FROM ws_code_edges WHERE project_id=?", (project_id,))
                conn.execute("DELETE FROM ws_code_nodes WHERE project_id=?", (project_id,))
                conn.execute("DELETE FROM ws_cg_file_hashes WHERE project_id=?", (project_id,))
                conn.executemany(
                    "INSERT OR REPLACE INTO ws_code_nodes(project_id,node_id,kind,path,name,sha,lang) "
                    "VALUES(?,?,?,?,?,?,?)",
                    [(n.project_id, n.node_id, n.kind, n.path, n.name, n.sha, n.lang) for n in all_nodes],
                )
                conn.executemany(
                    "INSERT OR IGNORE INTO ws_code_edges(project_id,src,dst,kind) VALUES(?,?,?,?)",
                    [(e.project_id, e.src, e.dst, e.kind) for e in all_edges],
                )
                conn.executemany(
                    "INSERT OR REPLACE INTO ws_cg_file_hashes(project_id,relpath,sha256) VALUES(?,?,?)",
                    [(project_id, rel, sha) for rel, sha in current_hashes.items()],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        return {
            "files_parsed": len(parsed),
            "files_skipped": skipped,
            "files_unchanged": 0,
            "files_deleted": 0,
            "nodes": len(all_nodes),
            "edges": len(all_edges),
        }

    def link_claims(self, project_id: str, facts: Iterable[dict]) -> int:
        """Link MemoryMesh facts to code nodes in O(F + N) using an inverted token/path/module index."""
        with _connect(self.db_path) as conn:
            node_rows = conn.execute(
                "SELECT node_id, kind, path, name FROM ws_code_nodes "
                "WHERE project_id=? AND kind IN ('file', 'module', 'class')",
                (project_id,),
            ).fetchall()

        refs: list[ClaimRef] = []
        seen: set[tuple[str, str]] = set()
        prefix = f"project:{project_id}/"

        # Build inverted maps once: variant -> list[node_id]
        path_index: dict[str, list[str]] = {}
        mod_index: dict[str, list[str]] = {}
        class_index: dict[str, list[str]] = {}

        for nr in node_rows:
            nid = str(nr["node_id"])
            kind = str(nr["kind"])
            path_l = str(nr["path"]).lower().replace("\\", "/")
            name_l = str(nr["name"]).lower()
            if kind == "file" and path_l:
                path_index.setdefault(path_l, []).append(nid)
                if "/" in path_l:
                    parts = path_l.split("/")
                    for i in range(1, len(parts) - 1):
                        sub_p = "/".join(parts[i:])
                        if len(sub_p) >= 8:
                            path_index.setdefault(sub_p, []).append(nid)
            elif kind == "module" and name_l:
                if len(name_l) >= 4:
                    mod_index.setdefault(name_l, []).append(nid)
                mparts = name_l.split(".")
                for i in range(1, len(mparts)):
                    sub_m = ".".join(mparts[i:])
                    if len(sub_m) >= 5 and "." in sub_m:
                        mod_index.setdefault(sub_m, []).append(nid)
            elif kind == "class" and len(name_l) >= 4:
                class_index.setdefault(name_l, []).append(nid)

        _PATH_TOK_RE = re.compile(r"(?:\./)?[a-z0-9_./-]+\.[a-z0-9_]+")
        _MOD_TOK_RE = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)+")
        _WORD_TOK_RE = re.compile(r"[a-z0-9_]{4,}")

        def _add_ref(fid: str, nid: str, reason: str) -> None:
            if (fid, nid) not in seen:
                seen.add((fid, nid))
                refs.append(ClaimRef(project_id, fid, nid, reason))

        for f in facts:
            ent = str(f.get("entity_id") or f.get("entity") or "")
            if ent.startswith("project:") and ent != f"project:{project_id}" and not ent.startswith(prefix):
                continue
            fid = str(f.get("fact_id") or "")
            if not fid:
                continue
            local_ent = ent[len(prefix) :] if ent.startswith(prefix) else ("" if ent == f"project:{project_id}" else ent)
            hay = f"{local_ent} {f.get('value', '')} {f.get('quote', '')}".lower().replace("\\", "/")

            for tok in _PATH_TOK_RE.findall(hay):
                norm = tok.lstrip("./").rstrip(".,:;)")
                if norm in path_index:
                    for nid in path_index[norm]:
                        _add_ref(fid, nid, "path_match")

            for tok in _MOD_TOK_RE.findall(hay):
                norm = tok.strip(".")
                if norm in mod_index:
                    for nid in mod_index[norm]:
                        _add_ref(fid, nid, "module_match")

            for tok in _WORD_TOK_RE.findall(hay):
                if tok in mod_index:
                    for nid in mod_index[tok]:
                        _add_ref(fid, nid, "module_match")
                if tok in class_index:
                    for nid in class_index[tok]:
                        _add_ref(fid, nid, "symbol_match")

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
            nodes: list[str] = []
            for i in range(0, len(neighbor_paths), 500):
                chunk = neighbor_paths[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                nodes.extend(
                    str(r["node_id"])
                    for r in conn.execute(
                        f"SELECT node_id FROM ws_code_nodes WHERE project_id=? AND path IN ({ph})",
                        [project_id, *chunk],
                    ).fetchall()
                )
            if not nodes:
                return []
            fact_ids: list[str] = []
            seen_fids: set[str] = set()
            for i in range(0, len(nodes), 500):
                chunk = nodes[i : i + 500]
                ph_n = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT DISTINCT fact_id FROM ws_claim_refs WHERE project_id=? AND node_id IN ({ph_n})",
                    [project_id, *chunk],
                ).fetchall()
                for r in rows:
                    fid = str(r["fact_id"])
                    if fid not in seen_fids:
                        seen_fids.add(fid)
                        fact_ids.append(fid)
        return fact_ids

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
