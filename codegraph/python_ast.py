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


def _extract_calls(node: ast.AST) -> set[str]:
    called: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            fn = child.func
            if isinstance(fn, ast.Name):
                called.add(fn.id)
            elif isinstance(fn, ast.Attribute):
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

    for stmt in tree.body:
        if isinstance(stmt, ast.ClassDef):
            cls_nid = f"class:{relpath}:{stmt.name}"
            nodes.append(CodeNode(project_id, cls_nid, "class", relpath, stmt.name, sha, "python"))
            edges.append(CodeEdge(project_id, file_nid, cls_nid, "defines"))
            for item in stmt.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_nid = f"func:{relpath}:{stmt.name}.{item.name}"
                    nodes.append(
                        CodeNode(project_id, m_nid, "function", relpath, f"{stmt.name}.{item.name}", sha, "python")
                    )
                    edges.append(CodeEdge(project_id, cls_nid, m_nid, "defines"))
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            fn_nid = f"func:{relpath}:{stmt.name}"
            nodes.append(CodeNode(project_id, fn_nid, "function", relpath, stmt.name, sha, "python"))
            edges.append(CodeEdge(project_id, file_nid, fn_nid, "defines"))
            defined_funcs[stmt.name] = fn_nid

    # Intra-file call edges between top-level functions
    for stmt in tree.body:
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            src_nid = defined_funcs.get(stmt.name)
            if not src_nid:
                continue
            for callee in _extract_calls(stmt):
                dst_nid = defined_funcs.get(callee)
                if dst_nid and dst_nid != src_nid:
                    edges.append(CodeEdge(project_id, src_nid, dst_nid, "calls"))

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


def resolve_import_edges(
    project_id: str,
    parsed_files: Iterable[FileParseResult],
    *,
    package_prefix: str | None = None,
) -> list[CodeEdge]:
    """Second pass: resolve raw imports to internal project file nodes (imports + tests)."""
    parsed = list(parsed_files)
    mod_to_file: dict[str, str] = {}
    for pf in parsed:
        if pf.module_name:
            mod_to_file[pf.module_name] = pf.file_node_id
    # Support src/<pkg>/... layouts without shadowing explicit top-level modules
    for pf in parsed:
        if pf.module_name.startswith("src."):
            short = pf.module_name[4:]
            if short and short not in mod_to_file:
                mod_to_file[short] = pf.file_node_id
    # Support flat-package repos where project root itself is <package_prefix>/__init__.py
    if package_prefix:
        for pf in parsed:
            prefixed = f"{package_prefix}.{pf.module_name}" if pf.module_name else package_prefix
            if prefixed not in mod_to_file:
                mod_to_file[prefixed] = pf.file_node_id

    edges: list[CodeEdge] = []
    seen: set[tuple[str, str, str]] = set()

    def _add(src: str, dst: str, kind: str) -> None:
        if src == dst:
            return
        k = (src, dst, kind)
        if k not in seen:
            seen.add(k)
            edges.append(CodeEdge(project_id, src, dst, kind))  # type: ignore[arg-type]

    for pf in parsed:
        is_test = is_test_file(pf.relpath)
        for imp in pf.raw_imports:
            resolved_mod = (
                _resolve_relative(pf.module_name, pf.relpath, imp.module, imp.level)
                if imp.level > 0
                else imp.module
            )
            candidates: list[str] = []
            if resolved_mod:
                candidates.append(resolved_mod)
            for name in imp.names:
                if name != "*":
                    candidates.append(f"{resolved_mod}.{name}" if resolved_mod else name)

            matched_target: str | None = None
            for cand in candidates:
                if cand in mod_to_file:
                    matched_target = mod_to_file[cand]
                    break
            if matched_target is None and resolved_mod:
                parts = resolved_mod.split(".")
                for i in range(len(parts) - 1, 0, -1):
                    parent = ".".join(parts[:i])
                    if parent in mod_to_file:
                        matched_target = mod_to_file[parent]
                        break

            if matched_target is not None:
                _add(pf.file_node_id, matched_target, "imports")
                if is_test:
                    _add(pf.file_node_id, matched_target, "tests")

    return edges
