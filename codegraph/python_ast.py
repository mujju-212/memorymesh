"""Stdlib AST parser for Python modules, imports, definitions, calls, and test links."""
from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Iterable

from memorymesh.codegraph.model import CodeEdge, CodeNode


@dataclass(frozen=True)
class RawImport:
    src_node_id: str
    module: str  # dotted module string (may be relative if level > 0)
    names: tuple[str, ...]
    level: int  # 0 = absolute, >=1 = relative dots


@dataclass(frozen=True)
class FileParseResult:
    relpath: str
    module_name: str
    file_node_id: str
    nodes: tuple[CodeNode, ...]
    local_edges: tuple[CodeEdge, ...]
    raw_imports: tuple[RawImport, ...]


def relpath_to_module(relpath: str) -> str:
    """Convert POSIX path like 'memorymesh/core/engine.py' -> 'memorymesh.core.engine'."""
    p = PurePosixPath(relpath)
    parts = list(p.parts)
    if not parts:
        return ""
    last = parts[-1]
    if last == "__init__.py":
        parts = parts[:-1]
    elif last.endswith(".py"):
        parts[-1] = last[:-3]
    return ".".join(parts)


def is_test_file(relpath: str) -> bool:
    p = PurePosixPath(relpath)
    name = p.name.lower()
    if name.startswith("test_") or name.endswith("_test.py"):
        return True
    return any(part.lower() in {"tests", "test"} for part in p.parts[:-1])


def _extract_calls(
    node: ast.AST,
    *,
    module_names: set[str] | None = None,
    include_self_cls: bool = False,
) -> set[str]:
    called: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            fn = child.func
            if isinstance(fn, ast.Name):
                called.add(fn.id)
            elif isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name):
                if include_self_cls and fn.value.id in {"self", "cls"}:
                    called.add(fn.attr)
                elif module_names and fn.value.id in module_names:
                    called.add(fn.attr)
    return called


def parse_python_file(project_id: str, relpath: str, text: str, sha: str) -> FileParseResult | None:
    """Parse one Python source file into nodes, intra-file edges, and unresolved imports."""
    try:
        tree = ast.parse(text, filename=relpath)
    except SyntaxError:
        return None

    mod_name = relpath_to_module(relpath)
    file_nid = f"file:{relpath}"
    nodes: list[CodeNode] = [
        CodeNode(project_id, file_nid, "file", relpath, PurePosixPath(relpath).name, sha, "python")
    ]
    edges: list[CodeEdge] = []
    raw_imports: list[RawImport] = []

    if mod_name:
        mod_nid = f"mod:{mod_name}"
        nodes.append(CodeNode(project_id, mod_nid, "module", relpath, mod_name, sha, "python"))
        edges.append(CodeEdge(project_id, file_nid, mod_nid, "defines"))

    defined_funcs: dict[str, str] = {}
    top_level_func_stmts: list[tuple[ast.AST, str]] = []
    seen_node_ids: set[str] = {n.node_id for n in nodes}
    seen_edges: set[tuple[str, str, str]] = {(e.src, e.dst, e.kind) for e in edges}

    def _add_node(node: CodeNode) -> None:
        if node.node_id not in seen_node_ids:
            seen_node_ids.add(node.node_id)
            nodes.append(node)

    def _add_edge(edge: CodeEdge) -> None:
        key = (edge.src, edge.dst, edge.kind)
        if key not in seen_edges:
            seen_edges.add(key)
            edges.append(edge)

    _try_types: tuple[type[ast.AST], ...] = (ast.Try,)
    if hasattr(ast, "TryStar"):
        _try_types = (ast.Try, ast.TryStar)

    def _walk_stmts(
        stmts: list[ast.stmt],
        parent_nid: str,
        qual_prefix: str,
        *,
        is_top_level: bool,
    ) -> None:
        for stmt in stmts:
            if isinstance(stmt, ast.ClassDef):
                qname = f"{qual_prefix}.{stmt.name}" if qual_prefix else stmt.name
                cls_nid = f"class:{relpath}:{qname}"
                _add_node(CodeNode(project_id, cls_nid, "class", relpath, qname, sha, "python"))
                _add_edge(CodeEdge(project_id, parent_nid, cls_nid, "defines"))
                _walk_stmts(stmt.body, cls_nid, qname, is_top_level=False)
            elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{qual_prefix}.{stmt.name}" if qual_prefix else stmt.name
                fn_nid = f"func:{relpath}:{qname}"
                _add_node(CodeNode(project_id, fn_nid, "function", relpath, qname, sha, "python"))
                _add_edge(CodeEdge(project_id, parent_nid, fn_nid, "defines"))
                if is_top_level:
                    defined_funcs[stmt.name] = fn_nid
                    top_level_func_stmts.append((stmt, fn_nid))
                _walk_stmts(stmt.body, fn_nid, qname, is_top_level=False)
            elif isinstance(stmt, (ast.If, ast.For, ast.AsyncFor, ast.While)):
                _walk_stmts(stmt.body, parent_nid, qual_prefix, is_top_level=is_top_level)
                _walk_stmts(stmt.orelse, parent_nid, qual_prefix, is_top_level=is_top_level)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                _walk_stmts(stmt.body, parent_nid, qual_prefix, is_top_level=is_top_level)
            elif isinstance(stmt, _try_types):
                _walk_stmts(stmt.body, parent_nid, qual_prefix, is_top_level=is_top_level)
                for handler in stmt.handlers:
                    _walk_stmts(handler.body, parent_nid, qual_prefix, is_top_level=is_top_level)
                _walk_stmts(stmt.orelse, parent_nid, qual_prefix, is_top_level=is_top_level)
                _walk_stmts(stmt.finalbody, parent_nid, qual_prefix, is_top_level=is_top_level)

    _walk_stmts(tree.body, file_nid, "", is_top_level=True)

    mod_short = mod_name.split(".")[-1] if mod_name else ""
    module_names = {mod_short} if mod_short else None

    # Intra-file call edges between top-level functions (excluding unrelated obj.method() calls)
    for stmt, src_nid in top_level_func_stmts:
        for callee in _extract_calls(stmt, module_names=module_names, include_self_cls=False):
            dst_nid = defined_funcs.get(callee)
            if dst_nid and dst_nid != src_nid:
                _add_edge(CodeEdge(project_id, src_nid, dst_nid, "calls"))

    # Collect all imports (including inside functions/guards)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                raw_imports.append(RawImport(file_nid, alias.name, (), 0))
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            names = tuple(a.name for a in node.names)
            raw_imports.append(RawImport(file_nid, mod, names, node.level or 0))

    return FileParseResult(
        relpath=relpath,
        module_name=mod_name,
        file_node_id=file_nid,
        nodes=tuple(nodes),
        local_edges=tuple(edges),
        raw_imports=tuple(raw_imports),
    )


def _resolve_relative(importer_mod: str, relpath: str, target_mod: str, level: int) -> str:
    parts = importer_mod.split(".") if importer_mod else []
    is_pkg = PurePosixPath(relpath).name == "__init__.py"
    base = parts if is_pkg else parts[:-1]
    up = level - 1
    if up > len(base):
        return target_mod
    prefix = base[: len(base) - up] if up > 0 else base
    if target_mod:
        return ".".join([*prefix, target_mod]) if prefix else target_mod
    return ".".join(prefix)


def _non_pkg_ancestors(relpath: str, pkg_dirs: set[str]) -> list[str]:
    """Return non-package ancestor directories for `relpath` from innermost to repo root."""
    ancestors: list[str] = []
    cur = PurePosixPath(relpath).parent
    while True:
        d = "" if str(cur) in {".", ""} else cur.as_posix()
        if d not in pkg_dirs:
            ancestors.append(d)
        if d == "":
            break
        cur = cur.parent
    return ancestors


def resolve_import_edges(
    project_id: str,
    parsed_files: Iterable[FileParseResult],
    *,
    package_prefix: str | None = None,
    source_roots: Iterable[str] | None = None,
) -> list[CodeEdge]:
    """Second pass: resolve raw imports to internal project file nodes (imports + tests).

    Supports:
      - Repo-root packages (`pkg/core.py` -> `pkg.core`)
      - `src/` and `<subproj>/src/` layouts (`src/svc/db.py` -> `svc.db`)
      - Monorepo subdirectory source roots (`backend/app/models/x.py` -> `app.models.x`)
      - Flat-package repos (`package_prefix`)
      - Multi-submodule imports (`from app.models import a, b`)
    """
    parsed = list(parsed_files)
    mod_to_file: dict[str, str] = {}
    pkg_dirs: set[str] = set()
    for pf in parsed:
        if pf.module_name:
            mod_to_file[pf.module_name] = pf.file_node_id
        p = PurePosixPath(pf.relpath)
        if p.name == "__init__.py":
            parent = p.parent.as_posix()
            pkg_dirs.add("" if parent == "." else parent)

    # Support flat-package repos where project root itself is <package_prefix>/__init__.py
    if package_prefix:
        for pf in parsed:
            prefixed = f"{package_prefix}.{pf.module_name}" if pf.module_name else package_prefix
            if prefixed not in mod_to_file:
                mod_to_file[prefixed] = pf.file_node_id

    # Collect candidate source roots (directories without __init__.py that host Python packages/code)
    detected_roots: set[str] = {""}
    for sr in source_roots or ():
        norm_sr = str(sr).replace("\\", "/").strip("/")
        if norm_sr not in pkg_dirs:
            detected_roots.add(norm_sr)
    for pd in pkg_dirs:
        if not pd:
            continue
        parent = PurePosixPath(pd).parent.as_posix()
        parent_norm = "" if parent == "." else parent
        if parent_norm not in pkg_dirs:
            detected_roots.add(parent_norm)
    for pf in parsed:
        parts = PurePosixPath(pf.relpath).parts
        for idx, part in enumerate(parts[:-1]):
            if part == "src":
                cand = "/".join(parts[: idx + 1])
                if cand not in pkg_dirs:
                    detected_roots.add(cand)

    global_roots = sorted(
        detected_roots,
        key=lambda d: (
            0 if d == "" else 1,
            0 if PurePosixPath(d).name == "src" else 1,
            len(PurePosixPath(d).parts) if d else 0,
            d,
        ),
    )

    edges: list[CodeEdge] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(src: str, dst: str, kind: str) -> None:
        if src == dst:
            return
        k = (src, dst, kind)
        if k not in seen:
            seen.add(k)
            edges.append(CodeEdge(project_id, src, dst, kind))  # type: ignore[arg-type]

    def _lookup_in_prefix(mod: str, sr_prefix: str) -> str | None:
        if not mod:
            return None
        full = f"{sr_prefix}.{mod}" if sr_prefix else mod
        return mod_to_file.get(full)

    def _resolve_mod_targets(
        resolved_mod: str,
        names: tuple[str, ...],
        prefixes: list[str],
    ) -> list[str]:
        targets: list[str] = []
        for sr_prefix in prefixes:
            matched_submodules: list[str] = []
            has_unmatched_name = False
            for name in names:
                if name == "*":
                    has_unmatched_name = True
                    continue
                sub_mod = f"{resolved_mod}.{name}" if resolved_mod else name
                hit = _lookup_in_prefix(sub_mod, sr_prefix)
                if hit is not None:
                    matched_submodules.append(hit)
                else:
                    has_unmatched_name = True
            if matched_submodules:
                targets.extend(matched_submodules)
                if has_unmatched_name and resolved_mod:
                    base_hit = _lookup_in_prefix(resolved_mod, sr_prefix)
                    if base_hit is not None:
                        targets.append(base_hit)
                return targets

            if resolved_mod:
                hit = _lookup_in_prefix(resolved_mod, sr_prefix)
                if hit is not None:
                    return [hit]
                parts = resolved_mod.split(".")
                for i in range(len(parts) - 1, 0, -1):
                    parent = ".".join(parts[:i])
                    parent_hit = _lookup_in_prefix(parent, sr_prefix)
                    if parent_hit is not None:
                        return [parent_hit]
        return targets

    for pf in parsed:
        is_test = is_test_file(pf.relpath)
        local_ancestors = _non_pkg_ancestors(pf.relpath, pkg_dirs)
        # Prioritize enclosing source roots (and their /src child) before global roots
        ordered_roots: list[str] = []
        seen_roots: set[str] = set()
        for anc in local_ancestors:
            if anc not in seen_roots:
                seen_roots.add(anc)
                ordered_roots.append(anc)
            src_child = f"{anc}/src" if anc else "src"
            if src_child in detected_roots and src_child not in seen_roots:
                seen_roots.add(src_child)
                ordered_roots.append(src_child)
        for gr in global_roots:
            if gr not in seen_roots:
                seen_roots.add(gr)
                ordered_roots.append(gr)
        abs_prefixes = [r.replace("/", ".") if r else "" for r in ordered_roots]

        for imp in pf.raw_imports:
            if imp.level > 0:
                resolved_mod = _resolve_relative(pf.module_name, pf.relpath, imp.module, imp.level)
                targets = _resolve_mod_targets(resolved_mod, imp.names, [""])
            else:
                targets = _resolve_mod_targets(imp.module, imp.names, abs_prefixes)

            for matched_target in targets:
                _add(pf.file_node_id, matched_target, "imports")
                if is_test:
                    _add(pf.file_node_id, matched_target, "tests")

    return edges
