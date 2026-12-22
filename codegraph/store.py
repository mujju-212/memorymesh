"""SQLite persistence, incremental rebuild, impact analysis, and export for the code graph."""
from __future__ import annotations

import ast
import hashlib
import json
import re
import sqlite3
import subprocess
import xml.etree.ElementTree as ET
from collections import deque
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Iterator

from memorymesh.codegraph.model import (
    ClaimRef,
    CodeEdge as _BaseCodeEdge,
    CodeNode,
    ImpactReport as _BaseImpactReport,
)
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


@dataclass(frozen=True)
class CodeEdge(_BaseCodeEdge):
    line_no: int | None = None
    commit_sha: str | None = None
    source_file: str | None = None


@dataclass(frozen=True)
class ImpactReport(_BaseImpactReport):
    edge_provenance: list[dict] = field(default_factory=list)
    cross_repo_dependents: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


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
    project_id  TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
    src         TEXT NOT NULL,
    dst         TEXT NOT NULL,
    kind        TEXT NOT NULL,
    line_no     INTEGER,
    commit_sha  TEXT,
    source_file TEXT,
    PRIMARY KEY (project_id, src, dst, kind)
);
CREATE INDEX IF NOT EXISTS idx_ws_code_edges_dst ON ws_code_edges(project_id, dst, kind);

CREATE TABLE IF NOT EXISTS ws_cross_repo_edges (
    src_project TEXT NOT NULL,
    src_node    TEXT NOT NULL,
    dst_project TEXT NOT NULL,
    dst_node    TEXT NOT NULL,
    kind        TEXT NOT NULL,
    reason      TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (src_project, src_node, dst_project, dst_node, kind)
);
CREATE INDEX IF NOT EXISTS idx_ws_xrepo_dst ON ws_cross_repo_edges(dst_project, dst_node);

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

_EDGE_MIGRATION_COLS: tuple[tuple[str, str], ...] = (
    ("line_no", "INTEGER"),
    ("commit_sha", "TEXT"),
    ("source_file", "TEXT"),
)


def _ensure_schema(conn: sqlite3.Connection) -> None:
    """Create code-graph tables and idempotently migrate older ws_code_edges schemas."""
    conn.executescript(_GRAPH_SCHEMA)
    existing = {
        str(row["name"])
        for row in conn.execute("PRAGMA table_info(ws_code_edges)").fetchall()
    }
    for col_name, col_type in _EDGE_MIGRATION_COLS:
        if col_name not in existing:
            conn.execute(f"ALTER TABLE ws_code_edges ADD COLUMN {col_name} {col_type}")


def _git_head_sha(root: Path) -> str | None:
    """Return short git HEAD commit SHA for root, or None if not a git repo."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            sha = proc.stdout.strip()
            return sha or None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _line_no_at(content: str, pos: int) -> int:
    return content.count("\n", 0, pos) + 1


def _find_line_no(content: str, needle: str) -> int | None:
    if not needle:
        return None
    idx = content.find(needle)
    if idx < 0:
        return None
    return _line_no_at(content, idx)


def _extract_python_provenance(
    relpath: str,
    text: str,
) -> tuple[dict[tuple[str, str, str], int], list[tuple[str, tuple[str, ...], int, int]]]:
    """Extract exact AST lineno metadata for local edges and imports in a Python file."""
    edge_lines: dict[tuple[str, str, str], int] = {}
    import_sites: list[tuple[str, tuple[str, ...], int, int]] = []
    try:
        tree = ast.parse(text, filename=relpath)
    except SyntaxError:
        return edge_lines, import_sites

    file_nid = f"file:{relpath}"
    defined_funcs: dict[str, str] = {}
    func_stmts: list[tuple[ast.AST, str]] = []
    _try_types: tuple[type[ast.AST], ...] = (ast.Try,)
    if hasattr(ast, "TryStar"):
        _try_types = (ast.Try, ast.TryStar)

    def _walk(stmts: list[ast.stmt], parent_nid: str, qual_prefix: str, is_top_level: bool) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.ClassDef):
                qname = f"{qual_prefix}.{stmt.name}" if qual_prefix else stmt.name
                cls_nid = f"class:{relpath}:{qname}"
                edge_lines.setdefault((parent_nid, cls_nid, "defines"), stmt.lineno)
                _walk(stmt.body, cls_nid, qname, False)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{qual_prefix}.{stmt.name}" if qual_prefix else stmt.name
                fn_nid = f"func:{relpath}:{qname}"
                edge_lines.setdefault((parent_nid, fn_nid, "defines"), stmt.lineno)
                if is_top_level:
                    defined_funcs[stmt.name] = fn_nid
                func_stmts.append((stmt, fn_nid))
                _walk(stmt.body, fn_nid, qname, False)
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                _walk(stmt.body, parent_nid, qual_prefix, is_top_level)
                _walk(stmt.orelse, parent_nid, qual_prefix, is_top_level)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                _walk(stmt.body, parent_nid, qual_prefix, is_top_level)
            elif isinstance(stmt, _try_types):
                _walk(stmt.body, parent_nid, qual_prefix, is_top_level)
                for handler in stmt.handlers:
                    _walk(handler.body, parent_nid, qual_prefix, is_top_level)
                _walk(stmt.orelse, parent_nid, qual_prefix, is_top_level)
                _walk(stmt.finalbody, parent_nid, qual_prefix, is_top_level)

    _walk(tree.body, file_nid, "", True)

    mod_short = Path(relpath).stem
    for stmt, src_nid in func_stmts:
        for child in ast.walk(stmt):
            if isinstance(child, ast.Call):
                callee: str | None = None
                fn = child.func
                if isinstance(fn, ast.Name):
                    callee = fn.id
                elif isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) and fn.value.id == mod_short:
                    callee = fn.attr
                if callee and callee in defined_funcs:
                    dst_nid = defined_funcs[callee]
                    if dst_nid != src_nid:
                        edge_lines.setdefault((src_nid, dst_nid, "calls"), getattr(child, "lineno", stmt.lineno))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                import_sites.append((alias.name, (), 0, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names = tuple(a.name for a in node.names)
            import_sites.append((mod, names, node.level or 0, node.lineno))

    return edge_lines, import_sites


def _match_import_lineno(
    dst_nid: str,
    import_sites: list[tuple[str, tuple[str, ...], int, int]],
) -> int | None:
    """Best-effort match from a resolved file node id to the exact import lineno in source."""
    if not import_sites or not dst_nid.startswith("file:"):
        return None
    dst_rel = dst_nid[len("file:") :]
    if dst_rel.endswith("/__init__.py"):
        dst_mod = dst_rel[: -len("/__init__.py")].replace("/", ".")
    elif dst_rel == "__init__.py":
        dst_mod = ""
    elif dst_rel.endswith(".py"):
        dst_mod = dst_rel[:-3].replace("/", ".")
    else:
        dst_mod = dst_rel.replace("/", ".")
    dst_stem = dst_mod.rsplit(".", 1)[-1] if dst_mod else ""
    parts = dst_mod.split(".") if dst_mod else []
    suffixes = {".".join(parts[i:]) for i in range(len(parts))} if parts else set()

    # Exact or suffix match on full module path first
    for mod, names, _level, lineno in import_sites:
        if mod and (mod == dst_mod or mod in suffixes or dst_mod.endswith(f".{mod}")):
            return lineno
        if names and dst_stem in names:
            if not mod or dst_mod.endswith(f"{mod}.{dst_stem}") or mod.rsplit(".", 1)[-1] in parts:
                return lineno
    # Fallback: match module stem anywhere in import names or tail of module
    for mod, names, _level, lineno in import_sites:
        if dst_stem and (mod == dst_stem or mod.endswith(f".{dst_stem}") or dst_stem in names):
            return lineno
    return None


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
_JS_CLASS_RE = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Z][A-Za-z0-9_]*)", re.M)
_JS_INTERFACE_RE = re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.M)
_JS_ENUM_RE = re.compile(r"^\s*(?:export\s+)?enum\s+([A-Za-z_$][A-Za-z0-9_$]*)", re.M)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", re.M
)
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::\s*[^=]+)?=\s*(?:async\s*)?(?:<[^>]+>\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)(?:\s*:\s*[^=]+)?\s*=>",
    re.M,
)
_JS_METHOD_RE = re.compile(
    r"^\s{2,8}(?:(?:public|private|protected|static|readonly|override|abstract)\s+)*(?:async\s+)?([a-zA-Z_$][A-Za-z0-9_$]*)(?:\s*<[^>]+>)?\s*\([^)]*\)(?:\s*:\s*[^{=;]+)?\s*\{",
    re.M,
)
_JS_CONTROL_WORDS = {"if", "for", "while", "switch", "catch", "constructor", "return", "else", "try", "do", "new"}

_GO_FUNC_RE = re.compile(r"^func\s+(\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*[\[(]", re.M)
_GO_TYPE_RE = re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s*\[[^\]]+\])?\s+(struct|interface)\b", re.M)
_RUST_FN_RE = re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]", re.M)
_RUST_TYPE_RE = re.compile(r"^\s*(?:pub\s+)?(struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_JAVA_CLASS_RE = re.compile(r"^\s*(?:public|private|protected)?\s*(?:abstract|final)?\s*(class|interface|enum)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
_JAVA_METHOD_RE = re.compile(r"^\s*(?:public|private|protected)\s+(?:static\s+)?[A-Za-z0-9_<>,\[\]\s]+?\s+([a-z][A-Za-z0-9_]*)\s*\(", re.M)
_SQL_TABLE_RE = re.compile(
    r"""CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:TEMP|TEMPORARY)\s+)?(?:MATERIALIZED\s+)?(?:TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"']?([A-Za-z_][A-Za-z0-9_.]*)[`"']?""",
    re.I,
)
_MD_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+\.md)\)")
_MD_HEADING_RE = re.compile(r"^#{1,2}\s+(.{3,80})$", re.M)


def _resolve_java_import(spec: str, rel_set: set[str], java_by_suffix: dict[str, str]) -> str | None:
    cleaned = spec.strip().rstrip(";").strip()
    if not cleaned or cleaned.endswith(".*"):
        return None
    suffix = cleaned.replace(".", "/") + ".java"
    if suffix in rel_set:
        return suffix
    hit = java_by_suffix.get(suffix)
    if hit:
        return hit
    return None


def _resolve_c_include(rel: str, spec: str, rel_set: set[str]) -> str | None:
    cleaned = spec.strip().strip('<>"')
    if not cleaned:
        return None
    base_dir = Path(rel).parent
    cand = (base_dir / cleaned).as_posix()
    # Normalize any .. segments manually
    parts: list[str] = []
    for part in cand.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if parts:
                parts.pop()
        else:
            parts.append(part)
    norm = "/".join(parts)
    if norm in rel_set:
        return norm
    if cleaned in rel_set:
        return cleaned
    return None


def _index_polyglot_files(
    project_id: str,
    root: Path,
    relpaths: list[str],
    *,
    commit_sha: str | None = None,
    target_relpaths: Iterable[str] | None = None,
) -> tuple[list[CodeNode], list[CodeEdge]]:
    """Polyglot file, symbol, and import indexing for JS/TS/TSX, Go, Rust, Java, C/C++, SQL, Markdown, and PDF."""
    ext_lang = {
        ".ts": "typescript",
        ".tsx": "tsx",
        ".js": "javascript",
        ".jsx": "jsx",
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
    ts_parse_file_ast = None
    try:
        from memorymesh.codegraph.treesitter_parser import parse_file_ast as ts_parse_file_ast  # type: ignore[import-not-found]
    except Exception:
        ts_parse_file_ast = None

    rel_set = set(relpaths)
    ts_configs = load_ts_path_aliases(root, relpaths)
    go_modules = load_go_modules(root, relpaths)
    go_files_by_dir: dict[str, list[str]] = {}
    java_by_suffix: dict[str, str] = {}
    for r in relpaths:
        if r.endswith(".go") and not r.endswith("_test.go"):
            d = "" if "/" not in r else r.rsplit("/", 1)[0]
            go_files_by_dir.setdefault(d, []).append(r)
        elif r.endswith(".java"):
            parts = r.split("/")
            for i in range(len(parts)):
                suf = "/".join(parts[i:])
                java_by_suffix.setdefault(suf, r)
    nodes: list[CodeNode] = []
    edges: list[CodeEdge] = []

    targets = list(target_relpaths) if target_relpaths is not None else relpaths
    for rel in targets:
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
                        edges.append(CodeEdge(project_id, fnid, snid, "defines", line_no=idx, commit_sha=commit_sha, source_file=rel))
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

        def _add_sym(kind: str, sym_name: str, line_no: int | None = None) -> None:
            sym = sym_name.strip()
            if not sym or sym in seen_syms or sym in _JS_CONTROL_WORDS:
                return
            seen_syms.add(sym)
            snid = f"{kind}:{rel}:{sym}"
            nodes.append(CodeNode(project_id, snid, kind, rel, sym, sha, lang))
            edges.append(
                CodeEdge(
                    project_id,
                    fnid,
                    snid,
                    "defines",
                    line_no=line_no,
                    commit_sha=commit_sha,
                    source_file=rel,
                )
            )

        def _add_edge(src: str, dst: str, kind: str, line_no: int | None = None) -> None:
            edges.append(
                CodeEdge(
                    project_id,
                    src,
                    dst,
                    kind,
                    line_no=line_no,
                    commit_sha=commit_sha,
                    source_file=rel,
                )
            )

        used_ts = False
        if ts_parse_file_ast is not None and lang in {"typescript", "tsx", "javascript", "jsx", "go", "rust", "java", "c", "cpp"}:
            try:
                ts_res = ts_parse_file_ast(rel, content)
            except Exception:
                ts_res = None
            if ts_res:
                symbols = getattr(ts_res, "symbols", None)
                imports = getattr(ts_res, "imports", None)
                if symbols is None and isinstance(ts_res, dict):
                    symbols = ts_res.get("symbols")
                    imports = ts_res.get("imports")
                if symbols is not None:
                    used_ts = True
                    is_test = is_polyglot_test_file(rel, lang)
                    for sym in symbols:
                        if isinstance(sym, dict):
                            s_kind = str(sym.get("kind") or "function")
                            s_name = str(sym.get("name") or "")
                            s_line = sym.get("line_no") or sym.get("line")
                        else:
                            s_kind = str(getattr(sym, "kind", "function"))
                            s_name = str(getattr(sym, "name", ""))
                            s_line = getattr(sym, "line_no", None) or getattr(sym, "line", None)
                        _add_sym(s_kind, s_name, int(s_line) if s_line is not None else _find_line_no(content, s_name))
                    for imp in imports or ():
                        if isinstance(imp, dict):
                            spec = str(imp.get("target") or imp.get("spec") or imp.get("name") or "")
                            i_line = imp.get("line_no") or imp.get("line")
                        elif isinstance(imp, str):
                            spec = imp
                            i_line = _find_line_no(content, spec)
                        else:
                            spec = str(getattr(imp, "target", "") or getattr(imp, "spec", "") or getattr(imp, "name", ""))
                            i_line = getattr(imp, "line_no", None) or getattr(imp, "line", None)
                        ln = int(i_line) if i_line is not None else _find_line_no(content, spec)
                        if not spec:
                            continue
                        if lang in {"typescript", "tsx", "javascript", "jsx"}:
                            hit = resolve_js_target(rel, spec, rel_set, ts_configs)
                            if hit and hit != rel:
                                _add_edge(fnid, f"file:{hit}", "imports", ln)
                                if is_test:
                                    _add_edge(fnid, f"file:{hit}", "tests", ln)
                        elif lang == "go":
                            for tgt in resolve_go_targets(spec, go_modules, go_files_by_dir):
                                if tgt != rel:
                                    _add_edge(fnid, f"file:{tgt}", "imports", ln)
                                    if is_test:
                                        _add_edge(fnid, f"file:{tgt}", "tests", ln)
                        elif lang == "java":
                            hit = _resolve_java_import(spec, rel_set, java_by_suffix)
                            if hit and hit != rel:
                                _add_edge(fnid, f"file:{hit}", "imports", ln)
                                if is_test:
                                    _add_edge(fnid, f"file:{hit}", "tests", ln)
                        elif lang in {"c", "cpp"}:
                            hit = _resolve_c_include(rel, spec, rel_set)
                            if hit and hit != rel:
                                _add_edge(fnid, f"file:{hit}", "imports", ln)
                                if is_test:
                                    _add_edge(fnid, f"file:{hit}", "tests", ln)
                    if lang == "rust":
                        for tgt in extract_rust_targets(rel, content, rel_set):
                            if tgt != rel:
                                ln = _find_line_no(content, Path(tgt).stem)
                                _add_edge(fnid, f"file:{tgt}", "imports", ln)
                                if is_test:
                                    _add_edge(fnid, f"file:{tgt}", "tests", ln)
                    elif lang == "go" and is_test:
                        pkg_dir = "" if "/" not in rel else rel.rsplit("/", 1)[0]
                        for peer in go_files_by_dir.get(pkg_dir, []):
                            if peer != rel:
                                _add_edge(fnid, f"file:{peer}", "tests", None)

        if used_ts:
            continue

        if lang in {"typescript", "tsx", "javascript", "jsx"}:
            for m in _JS_CLASS_RE.finditer(content):
                _add_sym("class", m.group(1), _line_no_at(content, m.start()))
            for m in _JS_INTERFACE_RE.finditer(content):
                _add_sym("interface", m.group(1), _line_no_at(content, m.start()))
            for m in _JS_ENUM_RE.finditer(content):
                _add_sym("enum", m.group(1), _line_no_at(content, m.start()))
            for m in _JS_FUNC_RE.finditer(content):
                _add_sym("function", m.group(1), _line_no_at(content, m.start()))
            for m in _JS_ARROW_RE.finditer(content):
                _add_sym("function", m.group(1), _line_no_at(content, m.start()))
            for m in _JS_METHOD_RE.finditer(content):
                _add_sym("method", m.group(1), _line_no_at(content, m.start()))
            is_test = is_polyglot_test_file(rel, lang)
            for spec in extract_js_imports(content):
                hit = resolve_js_target(rel, spec, rel_set, ts_configs)
                if hit and hit != rel:
                    ln = _find_line_no(content, spec)
                    _add_edge(fnid, f"file:{hit}", "imports", ln)
                    if is_test:
                        _add_edge(fnid, f"file:{hit}", "tests", ln)
        elif lang == "go":
            for m in _GO_TYPE_RE.finditer(content):
                _add_sym(m.group(2), m.group(1), _line_no_at(content, m.start()))
            for m in _GO_FUNC_RE.finditer(content):
                _add_sym("method" if m.group(1) else "function", m.group(2), _line_no_at(content, m.start()))
            is_test = is_polyglot_test_file(rel, lang)
            for spec in extract_go_imports(content):
                ln = _find_line_no(content, spec)
                for tgt in resolve_go_targets(spec, go_modules, go_files_by_dir):
                    if tgt != rel:
                        _add_edge(fnid, f"file:{tgt}", "imports", ln)
                        if is_test:
                            _add_edge(fnid, f"file:{tgt}", "tests", ln)
            if is_test:
                pkg_dir = "" if "/" not in rel else rel.rsplit("/", 1)[0]
                for peer in go_files_by_dir.get(pkg_dir, []):
                    if peer != rel:
                        _add_edge(fnid, f"file:{peer}", "tests", None)
        elif lang == "rust":
            for m in _RUST_TYPE_RE.finditer(content):
                _add_sym(m.group(1), m.group(2), _line_no_at(content, m.start()))
            for m in _RUST_FN_RE.finditer(content):
                _add_sym("function", m.group(1), _line_no_at(content, m.start()))
            is_test = is_polyglot_test_file(rel, lang)
            for tgt in extract_rust_targets(rel, content, rel_set):
                ln = _find_line_no(content, Path(tgt).stem)
                _add_edge(fnid, f"file:{tgt}", "imports", ln)
                if is_test:
                    _add_edge(fnid, f"file:{tgt}", "tests", ln)
        elif lang == "java":
            for m in _JAVA_CLASS_RE.finditer(content):
                _add_sym(m.group(1), m.group(2), _line_no_at(content, m.start()))
            for m in _JAVA_METHOD_RE.finditer(content):
                _add_sym("method", m.group(1), _line_no_at(content, m.start()))
        elif lang in {"c", "cpp"}:
            for m in re.finditer(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', content, re.M):
                hit = _resolve_c_include(rel, m.group(1), rel_set)
                if hit and hit != rel:
                    _add_edge(fnid, f"file:{hit}", "imports", _line_no_at(content, m.start()))
        elif lang == "sql":
            for m in _SQL_TABLE_RE.finditer(content):
                _add_sym("table", m.group(1), _line_no_at(content, m.start()))
        elif lang == "markdown":
            for m in _MD_HEADING_RE.finditer(content):
                heading = re.sub(r"[^A-Za-z0-9 _.:/()-]", "", m.group(1)).strip()
                if len(heading) >= 3 and len(seen_syms) < 8:
                    _add_sym("section", heading[:60], _line_no_at(content, m.start()))
            for m in _MD_LINK_RE.finditer(content):
                raw_target = m.group(1)
                cand = (base_dir / raw_target).as_posix()
                if cand in rel_set:
                    _add_edge(fnid, f"file:{cand}", "references", _line_no_at(content, m.start()))
    return nodes, edges

class CodeGraphStore:
    """Derived, rebuildable code graph backed by ws_code_* tables."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        with _connect(self.db_path) as conn:
            _ensure_schema(conn)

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
        _POLY_CONFIG_NAMES = {"tsconfig.json", "jsconfig.json", "go.mod"}
        root = Path(project_dir).resolve()
        commit_sha = _git_head_sha(root)
        all_rel_files = list_project_files(root, ignore)
        tracked_files = [
            p for p in all_rel_files
            if (
                p.endswith(".py")
                or Path(p).suffix.lower() in _POLY_EXTS
                or Path(p).name.lower() in _POLY_CONFIG_NAMES
            )
        ]

        def _wrap_python_edges(
            local_parsed: list[FileParseResult],
            import_edges: list[_BaseCodeEdge],
            py_prov: dict[str, tuple[dict[tuple[str, str, str], int], list[tuple[str, tuple[str, ...], int, int]]]],
        ) -> list[CodeEdge]:
            wrapped: list[CodeEdge] = []
            for pf in local_parsed:
                edge_lines, _ = py_prov.get(pf.relpath, ({}, []))
                for e in pf.local_edges:
                    ln = edge_lines.get((e.src, e.dst, e.kind))
                    wrapped.append(
                        CodeEdge(
                            e.project_id,
                            e.src,
                            e.dst,
                            e.kind,
                            line_no=ln,
                            commit_sha=commit_sha,
                            source_file=pf.relpath,
                        )
                    )
            for e in import_edges:
                src_rel = e.src[len("file:") :] if e.src.startswith("file:") else e.src
                _, import_sites = py_prov.get(src_rel, ({}, []))
                ln = _match_import_lineno(e.dst, import_sites)
                wrapped.append(
                    CodeEdge(
                        e.project_id,
                        e.src,
                        e.dst,
                        e.kind,
                        line_no=ln,
                        commit_sha=commit_sha,
                        source_file=src_rel,
                    )
                )
            return wrapped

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
            added_py = [r for r in changed_py if r not in prior_hashes]
            deleted_py = [r for r in deleted_files if r.endswith(".py")]
            changed_poly = [
                r for r in changed_files
                if not r.endswith(".py") and Path(r).name.lower() not in _POLY_CONFIG_NAMES
            ]
            added_poly = [r for r in changed_poly if r not in prior_hashes]
            deleted_poly = [
                r for r in deleted_files
                if not r.endswith(".py") and Path(r).name.lower() not in _POLY_CONFIG_NAMES
            ]

            parsed: list[FileParseResult] = []
            py_prov: dict[str, tuple[dict[tuple[str, str, str], int], list[tuple[str, tuple[str, ...], int, int]]]] = {}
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
                py_prov[rel] = _extract_python_provenance(rel, text)

            new_nodes: list[CodeNode] = []
            for pf in parsed:
                new_nodes.extend(pf.nodes)

            reresolve_all_py = bool(added_py or deleted_py)
            import_edges: list[_BaseCodeEdge] = []
            extra_py_parsed: list[FileParseResult] = []
            if reresolve_all_py or parsed:
                pkg_prefix = _detect_package_prefix(root)
                src_roots = _detect_source_roots(root, all_rel_files)
                changed_py_set = set(changed_py)
                if reresolve_all_py:
                    # Re-resolve all current Python importers so newly added/deleted/renamed
                    # modules match a full rebuild exactly.
                    for rel in sorted(current_hashes):
                        if not rel.endswith(".py") or rel in changed_py_set:
                            continue
                        try:
                            data, text = read_file(root, rel)
                        except SkipFile:
                            continue
                        sha = current_hashes.get(rel) or hashlib.sha256(data).hexdigest()
                        res = parse_python_file(project_id, rel, text, sha)
                        if res is not None:
                            extra_py_parsed.append(res)
                            py_prov[rel] = _extract_python_provenance(rel, text)
                    import_edges = resolve_import_edges(
                        project_id,
                        [*parsed, *extra_py_parsed],
                        package_prefix=pkg_prefix,
                        source_roots=src_roots,
                    )
                else:
                    # Only existing Python files modified: build stub module map from existing DB nodes.
                    from memorymesh.codegraph.python_ast import relpath_to_module

                    with _connect(self.db_path) as conn:
                        existing_py_rows = conn.execute(
                            "SELECT path FROM ws_code_nodes "
                            "WHERE project_id=? AND kind='file' AND lang='python'",
                            (project_id,),
                        ).fetchall()
                    existing_stubs: list[FileParseResult] = []
                    for row in existing_py_rows:
                        epath = str(row["path"])
                        if epath in changed_py_set or epath in stale_paths:
                            continue
                        existing_stubs.append(
                            FileParseResult(
                                relpath=epath,
                                module_name=relpath_to_module(epath),
                                file_node_id=f"file:{epath}",
                                nodes=(),
                                local_edges=(),
                                raw_imports=(),
                            )
                        )
                    all_imp_edges = resolve_import_edges(
                        project_id,
                        [*parsed, *existing_stubs],
                        package_prefix=pkg_prefix,
                        source_roots=src_roots,
                    )
                    changed_nids = {f"file:{r}" for r in changed_py_set}
                    import_edges = [e for e in all_imp_edges if e.src in changed_nids]

            new_edges: list[CodeEdge] = _wrap_python_edges(parsed, import_edges, py_prov)

            _POLY_CONFIG_NAMES = {"tsconfig.json", "jsconfig.json", "go.mod"}
            poly_config_changed = any(
                Path(r).name.lower() in _POLY_CONFIG_NAMES
                for r in (*changed_files, *deleted_files)
            )
            reresolve_all_poly = bool(poly_config_changed or added_poly or deleted_poly)
            poly_targets: list[str]
            if reresolve_all_poly:
                poly_targets = [r for r in all_rel_files if not r.endswith(".py")]
            else:
                poly_targets = changed_poly

            if poly_targets:
                poly_nodes, poly_edges = _index_polyglot_files(
                    project_id,
                    root,
                    all_rel_files,
                    commit_sha=commit_sha,
                    target_relpaths=poly_targets,
                )
                if reresolve_all_poly:
                    changed_poly_set = set(changed_poly)
                    # Always insert nodes/edges for changed poly files; for unchanged poly files
                    # only refresh their import/test/reference edges.
                    new_nodes.extend(n for n in poly_nodes if n.path in changed_poly_set)
                    new_edges.extend(
                        e for e in poly_edges
                        if (e.source_file in changed_poly_set) or e.kind in {"imports", "tests", "references"}
                    )
                else:
                    new_nodes.extend(poly_nodes)
                    new_edges.extend(poly_edges)

            with _connect(self.db_path) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if reresolve_all_py:
                        conn.execute(
                            "DELETE FROM ws_code_edges WHERE project_id=? AND kind IN ('imports','tests') "
                            "AND source_file LIKE '%.py'",
                            (project_id,),
                        )
                    if reresolve_all_poly:
                        conn.execute(
                            "DELETE FROM ws_code_edges WHERE project_id=? AND kind IN ('imports','tests','references') "
                            "AND (source_file IS NULL OR source_file NOT LIKE '%.py')",
                            (project_id,),
                        )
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
                        "INSERT OR REPLACE INTO ws_code_edges("
                        "project_id,src,dst,kind,line_no,commit_sha,source_file"
                        ") VALUES(?,?,?,?,?,?,?)",
                        [
                            (
                                e.project_id,
                                e.src,
                                e.dst,
                                e.kind,
                                getattr(e, "line_no", None),
                                getattr(e, "commit_sha", None),
                                getattr(e, "source_file", None),
                            )
                            for e in new_edges
                        ],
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
        py_prov = {}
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
            py_prov[rel] = _extract_python_provenance(rel, text)

        all_nodes: list[CodeNode] = []
        for pf in parsed:
            all_nodes.extend(pf.nodes)
        pkg_prefix = _detect_package_prefix(root)
        src_roots = _detect_source_roots(root, all_rel_files)
        import_edges = resolve_import_edges(
            project_id, parsed, package_prefix=pkg_prefix, source_roots=src_roots
        )
        all_edges: list[CodeEdge] = _wrap_python_edges(parsed, import_edges, py_prov)
        poly_nodes, poly_edges = _index_polyglot_files(
            project_id, root, all_rel_files, commit_sha=commit_sha
        )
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
                    "INSERT OR REPLACE INTO ws_code_edges("
                    "project_id,src,dst,kind,line_no,commit_sha,source_file"
                    ") VALUES(?,?,?,?,?,?,?)",
                    [
                        (
                            e.project_id,
                            e.src,
                            e.dst,
                            e.kind,
                            getattr(e, "line_no", None),
                            getattr(e, "commit_sha", None),
                            getattr(e, "source_file", None),
                        )
                        for e in all_edges
                    ],
                )
                conn.executemany(
                    "INSERT OR REPLACE INTO ws_cg_file_hashes(project_id,relpath,sha256) VALUES(?,?,?)",
                    [(project_id, rel, sha) for rel, sha in current_hashes.items()],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        poly_files_parsed = sum(1 for n in poly_nodes if n.kind == "file")
        return {
            "files_parsed": len(parsed) + poly_files_parsed,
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
                "WHERE project_id=? AND kind IN ('file', 'module', 'class', 'struct', 'interface', 'trait', 'enum', 'table', 'function')",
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
            elif kind in {"class", "struct", "interface", "trait", "enum", "table"} and len(name_l) >= 4:
                class_index.setdefault(name_l, []).append(nid)
            elif kind == "function" and len(name_l) >= 5:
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

    def add_cross_repo_edge(
        self,
        src_project: str,
        src_node: str,
        dst_project: str,
        dst_node: str,
        kind: str,
        reason: str = "",
    ) -> None:
        """Directly register a cross-repository dependency edge."""
        with _connect(self.db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO ws_cross_repo_edges("
                "src_project, src_node, dst_project, dst_node, kind, reason"
                ") VALUES(?,?,?,?,?,?)",
                (src_project, src_node, dst_project, dst_node, kind, reason),
            )

    def build_cross_repo_edges(self, facts: list[dict] | None = None) -> int:
        """Clear and rebuild ws_cross_repo_edges from manifest/dependency and memory facts."""
        with _connect(self.db_path) as conn:
            has_projects = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ws_projects'"
            ).fetchone()
            if not has_projects:
                return 0
            proj_rows = conn.execute(
                "SELECT project_id, name, rel_path FROM ws_projects"
            ).fetchall()
            if not proj_rows:
                conn.execute("DELETE FROM ws_cross_repo_edges")
                return 0

        if facts is None:
            facts = []
            try:
                from memorymesh.core.engine import MemoryMesh

                mm = MemoryMesh(db_path=self.db_path)
                try:
                    facts = mm.store.list_facts(statuses=["ACTIVE"])
                finally:
                    mm.close()
            except Exception:
                facts = []

        project_ids: set[str] = set()
        alias_to_projects: dict[str, set[str]] = {}

        def _register_alias(raw: str | None, pid: str) -> None:
            if not raw:
                return
            cleaned = str(raw).strip().lower()
            if not cleaned or len(cleaned) < 2:
                return
            alias_to_projects.setdefault(cleaned, set()).add(pid)
            # Also support normalized hyphen/underscore variant
            if "-" in cleaned:
                alias_to_projects.setdefault(cleaned.replace("-", "_"), set()).add(pid)
            if "_" in cleaned:
                alias_to_projects.setdefault(cleaned.replace("_", "-"), set()).add(pid)

        for r in proj_rows:
            pid = str(r["project_id"])
            project_ids.add(pid)
            _register_alias(pid, pid)
            _register_alias(r["name"], pid)
            rel_p = str(r["rel_path"] or "").split("#", 1)[0]
            if rel_p:
                _register_alias(Path(rel_p).name, pid)

        def _scope_project(entity_id: str) -> str | None:
            if not entity_id.startswith("project:"):
                return None
            rest = entity_id[len("project:") :]
            pid = rest.split("/", 1)[0].strip()
            return pid if pid in project_ids else None

        active_facts: list[dict] = [
            f
            for f in facts
            if isinstance(f, dict) and str(f.get("status") or "ACTIVE").upper() == "ACTIVE"
        ]

        # Register package/project_name aliases from active facts
        for f in active_facts:
            ent = str(f.get("entity_id") or f.get("entity") or "").strip()
            pred = str(f.get("predicate") or "").strip()
            if pred.startswith("unmapped:"):
                pred = pred[len("unmapped:"):]
            if pred == "project_name":
                owner = _scope_project(ent)
                if owner:
                    _register_alias(str(f.get("value") or ""), owner)

        _DEP_PREDICATES = {"dependency_spec", "package_dependency"}
        _REL_PREDICATES = {"depends_on", "calls", "imports", "uses", "consumes", "integrates_with"}
        _PKG_TOKEN_RE = re.compile(r"[A-Za-z0-9_.-]+")

        def _match_targets_in_text(text: str, src_pid: str) -> set[str]:
            matched: set[str] = set()
            if not text:
                return matched
            low = text.strip().lower()
            # Direct project:<id> reference
            for m in re.finditer(r"project:([A-Za-z0-9_.-]+)", low):
                cand = m.group(1)
                for pid in alias_to_projects.get(cand, ()):
                    if pid != src_pid:
                        matched.add(pid)
            # Exact match of full stripped value
            for pid in alias_to_projects.get(low, ()):
                if pid != src_pid:
                    matched.add(pid)
            # Token match against registered aliases (handles version specs like "repo-auth>=1.0")
            for tok in _PKG_TOKEN_RE.findall(low):
                for pid in alias_to_projects.get(tok, ()):
                    if pid != src_pid:
                        matched.add(pid)
            return matched

        edges: dict[tuple[str, str, str, str, str], str] = {}

        for f in active_facts:
            ent = str(f.get("entity_id") or f.get("entity") or "").strip()
            pred = str(f.get("predicate") or "").strip()
            if pred.startswith("unmapped:"):
                pred = pred[len("unmapped:"):]
            val = str(f.get("value") or "").strip()
            fid = str(f.get("fact_id") or "").strip()
            src_pid = _scope_project(ent)
            if not src_pid:
                continue

            is_dep = ent.startswith(f"project:{src_pid}/dep.") or pred in _DEP_PREDICATES
            if is_dep:
                dep_name = ""
                if ent.startswith(f"project:{src_pid}/dep."):
                    dep_name = ent[len(f"project:{src_pid}/dep.") :].strip()
                targets = _match_targets_in_text(dep_name, src_pid) | _match_targets_in_text(val, src_pid)
                for dst_pid in targets:
                    key = (src_pid, ent, dst_pid, f"project:{dst_pid}", "depends_on")
                    edges.setdefault(key, f"manifest:{fid}")
            elif pred in _REL_PREDICATES:
                targets = _match_targets_in_text(val, src_pid)
                for dst_pid in targets:
                    key = (src_pid, ent, dst_pid, f"project:{dst_pid}", pred)
                    edges.setdefault(key, f"fact:{fid}")

        with _connect(self.db_path) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DELETE FROM ws_cross_repo_edges")
                if edges:
                    conn.executemany(
                        "INSERT OR REPLACE INTO ws_cross_repo_edges("
                        "src_project, src_node, dst_project, dst_node, kind, reason"
                        ") VALUES(?,?,?,?,?,?)",
                        [(*k, reason) for k, reason in sorted(edges.items())],
                    )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return len(edges)

    def impact(self, project_id: str, relpath: str, *, facts_by_id: dict[str, dict] | None = None) -> ImpactReport:
        """Compute direct & transitive importers, related tests, linked facts, provenance, and cross-repo dependents."""
        norm = relpath.replace("\\", "/").lstrip("./")
        target_nid = f"file:{norm}"

        with _connect(self.db_path) as conn:
            edges = conn.execute(
                "SELECT src, dst, kind, line_no, commit_sha, source_file FROM ws_code_edges WHERE project_id=?",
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
            xrepo_rows = conn.execute(
                "SELECT src_project, src_node, dst_node, kind, reason "
                "FROM ws_cross_repo_edges WHERE dst_project=? "
                "ORDER BY src_project, src_node, kind",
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

        touching_nodes = affected_files | target_nodes
        edge_provenance: list[dict] = [
            {
                "src": str(e["src"]),
                "dst": str(e["dst"]),
                "kind": str(e["kind"]),
                "source_file": e["source_file"],
                "line_no": e["line_no"],
                "commit_sha": e["commit_sha"],
            }
            for e in edges
            if e["src"] in touching_nodes or e["dst"] in touching_nodes
        ]
        _NON_CODE_XREPO_SUFFIXES = {".md", ".rst", ".txt", ".sql", ".pdf", ".png", ".jpg", ".svg", ".csv"}
        target_is_code = Path(norm).suffix.lower() not in _NON_CODE_XREPO_SUFFIXES
        project_node_id = f"project:{project_id}"
        cross_repo_dependents: list[dict] = [
            {
                "project_id": str(r["src_project"]),
                "source_node": str(r["src_node"]),
                "target_node": str(r["dst_node"]),
                "kind": str(r["kind"]),
                "reason": str(r["reason"]),
            }
            for r in xrepo_rows
            if (
                str(r["dst_node"]) == target_nid
                or str(r["dst_node"]) in target_nodes
                or (str(r["dst_node"]) == project_node_id and target_is_code)
            )
        ]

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
            edge_provenance=edge_provenance,
            cross_repo_dependents=cross_repo_dependents,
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
