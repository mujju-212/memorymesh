"""Zero-dependency codebase structural, config, and documentation extractors (+ optional graphify polyglot bridge)."""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import re
import tokenize
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from memorymesh.capture.scrub import scrub_secrets
from memorymesh.codebase.scanner import ScannedFile
from memorymesh.codegraph.polyglot import (
    _RUST_MOD_RE,
    _RUST_USE_CRATE_RE,
    _RUST_USE_SUPER_RE,
    extract_go_imports,
    extract_js_imports,
)
from memorymesh.core.events import ExtractionLabel, SourceClass

_BUILTIN_CALLS: frozenset[str] = frozenset(
    {
        "abs",
        "all",
        "any",
        "bool",
        "bytes",
        "callable",
        "chr",
        "classmethod",
        "dict",
        "dir",
        "divmod",
        "enumerate",
        "eval",
        "exec",
        "filter",
        "float",
        "format",
        "frozenset",
        "getattr",
        "globals",
        "hasattr",
        "hash",
        "hex",
        "id",
        "input",
        "int",
        "isinstance",
        "issubclass",
        "iter",
        "len",
        "list",
        "locals",
        "map",
        "max",
        "min",
        "next",
        "object",
        "oct",
        "open",
        "ord",
        "pow",
        "print",
        "property",
        "range",
        "repr",
        "reversed",
        "round",
        "set",
        "setattr",
        "slice",
        "sorted",
        "staticmethod",
        "str",
        "sum",
        "super",
        "tuple",
        "type",
        "vars",
        "zip",
        "Exception",
        "ValueError",
        "TypeError",
        "KeyError",
        "RuntimeError",
        "AttributeError",
        "FileNotFoundError",
        "PermissionError",
        "NotImplementedError",
        "OSError",
    }
)

_CONTAINER_METHODS: frozenset[str] = frozenset(
    {
        "add",
        "append",
        "clear",
        "copy",
        "count",
        "decode",
        "encode",
        "endswith",
        "extend",
        "find",
        "format",
        "get",
        "index",
        "insert",
        "isalnum",
        "isalpha",
        "isdigit",
        "items",
        "join",
        "keys",
        "lower",
        "lstrip",
        "pop",
        "remove",
        "replace",
        "reverse",
        "rfind",
        "rstrip",
        "setdefault",
        "sort",
        "split",
        "splitlines",
        "startswith",
        "strip",
        "title",
        "update",
        "upper",
        "values",
    }
)

_RATIONALE_RE = re.compile(r"^#\s*(NOTE|IMPORTANT|WHY|WARNING|INVARIANT|HACK|FIXME|TODO)\b[:\s-]*(.+)$", re.I)
_BACKTICK_REF_RE = re.compile(r"`([A-Za-z0-9_./:-]{3,120})`")
_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")

_SAFE_CONFIG_KEYS: dict[str, tuple[str, str]] = {
    "version": ("version", "single"),
    "owner": ("owner", "single"),
    "framework": ("framework", "single"),
    "host": ("host", "single"),
    "db_port": ("db_port", "single"),
    "default_env": ("default_env", "single"),
    "timeout_seconds": ("timeout_seconds", "single"),
    "deploy_target": ("deploy_target", "single"),
    "database": ("database", "single"),
    "python_version": ("python_version", "single"),
}


@dataclass(frozen=True)
class EntitySpec:
    canonical_id: str
    entity_type: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClaimSpec:
    subject: str
    predicate: str
    value: str
    quote: str
    extraction_label: ExtractionLabel = ExtractionLabel.EXTRACTED
    source_class: SourceClass = SourceClass.VERIFIED_TOOL
    source_id: str = "codebase-indexer"
    value_kind: Literal["single", "multi"] = "single"
    depends_on: tuple[dict[str, Any], ...] = ()
    context: dict[str, str] = field(default_factory=dict)


@dataclass
class ExtractedFile:
    rel_path: str
    category: str
    sha256: str
    entities: list[EntitySpec] = field(default_factory=list)
    claims: list[ClaimSpec] = field(default_factory=list)
    raw_excerpt_text: str = ""
    parse_error: str | None = None


def rel_path_to_module(rel_path: str) -> str:
    """Convert a POSIX relative Python path to a dotted module name."""
    posix = rel_path.replace("\\", "/")
    if posix.endswith("/__init__.py"):
        mod = posix[: -len("/__init__.py")]
    elif posix == "__init__.py":
        mod = "__init__"
    elif posix.endswith(".py"):
        mod = posix[: -len(".py")]
    else:
        mod = posix
    return mod.replace("/", ".").strip(".") or "module"


_SECRET_VAR_RE = re.compile(
    r"(SECRET|PASSWORD|PASSWD|TOKEN|API[_-]?KEY|PRIVATE[_-]?KEY|CREDENTIAL|AUTH[_-]?KEY|ACCESS[_-]?KEY|JWT|BEARER)",
    re.I,
)
_JS_CONFIG_KV_RE = re.compile(
    r"""\b(solidity|version|framework|compiler|port|host|chainId|network|target|runtime|basePath|output)\s*:\s*["']([^"'\n]{1,120})["']"""
)

_POLYGLOT_KEYWORDS: frozenset[str] = frozenset(
    {
        "if",
        "for",
        "while",
        "switch",
        "return",
        "catch",
        "else",
        "do",
        "case",
        "new",
        "typeof",
        "void",
        "delete",
        "default",
        "function",
        "class",
        "interface",
        "type",
        "const",
        "let",
        "var",
        "struct",
        "enum",
        "trait",
        "fn",
        "func",
        "async",
        "export",
        "pub",
    }
)
_POLYGLOT_TS_LANGS: frozenset[str] = frozenset({"ts", "tsx", "js", "jsx", "mjs", "cjs"})
_POLYGLOT_SUPPORTED_LANGS: frozenset[str] = _POLYGLOT_TS_LANGS | {"go", "rs"}

_TS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:(async)\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*[<(]",
    re.M,
)
_TS_CLASS_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][A-Za-z0-9_$]*)\b",
    re.M,
)
_TS_INTERFACE_RE = re.compile(
    r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][A-Za-z0-9_$]*)\b",
    re.M,
)
_TS_TYPE_RE = re.compile(
    r"^\s*(?:export\s+)?type\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*=",
    re.M,
)
_TS_EXPORT_CONST_RE = re.compile(
    r"^\s*export\s+(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=]+)?=",
    re.M,
)
_GO_FUNC_RE = re.compile(
    r"^func\s+(\([^)]+\)\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(",
    re.M,
)
_GO_TYPE_RE = re.compile(
    r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(?:struct|interface)\b",
    re.M,
)
_RUST_FN_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(async)\s+)?fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*[<(]",
    re.M,
)
_RUST_TYPE_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)\b",
    re.M,
)


def _extract_polyglot_symbols(lang: str, text: str) -> list[tuple[str, str]]:
    """Extract top-level (name, kind) symbol pairs for TS/JS, Go, and Rust."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(name: str, kind: str) -> None:
        if name and name not in _POLYGLOT_KEYWORDS and name not in seen:
            seen.add(name)
            out.append((name, kind))

    if lang in _POLYGLOT_TS_LANGS:
        for m in _TS_FUNC_RE.finditer(text):
            _add(m.group(2), "async_function" if m.group(1) else "function")
        for m in _TS_CLASS_RE.finditer(text):
            _add(m.group(1), "class")
        for m in _TS_INTERFACE_RE.finditer(text):
            _add(m.group(1), "class")
        for m in _TS_TYPE_RE.finditer(text):
            _add(m.group(1), "constant")
        for m in _TS_EXPORT_CONST_RE.finditer(text):
            _add(m.group(1), "constant")
    elif lang == "go":
        for m in _GO_FUNC_RE.finditer(text):
            _add(m.group(2), "method" if m.group(1) else "function")
        for m in _GO_TYPE_RE.finditer(text):
            _add(m.group(1), "class")
    elif lang == "rs":
        for m in _RUST_FN_RE.finditer(text):
            _add(m.group(2), "async_function" if m.group(1) else "function")
        for m in _RUST_TYPE_RE.finditer(text):
            _add(m.group(1), "class")

    return out


def _extract_rust_imports_raw(text: str) -> list[str]:
    """Extract unique Rust mod/use-crate/use-super specifiers using codegraph.polyglot regexes."""
    specs: list[str] = []
    seen: set[str] = set()
    for pat, prefix in (
        (_RUST_MOD_RE, ""),
        (_RUST_USE_CRATE_RE, "crate::"),
        (_RUST_USE_SUPER_RE, "super::"),
    ):
        for m in pat.finditer(text):
            spec = f"{prefix}{m.group(1).strip()}"
            if spec and spec not in seen:
                seen.add(spec)
                specs.append(spec)
    return specs


def _extract_ast_scalar(node: ast.AST) -> str | None:
    """Extract a safe scalar literal or os.getenv/os.environ.get default literal."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (str, int, float, bool)):
        s = str(node.value).strip()
        return s if s and len(s) <= 160 else None
    if isinstance(node, ast.Call):
        fn = _dotted_expr(node.func) or ""
        # int(os.getenv("CHAIN_ID", "11155111")) -> unwrap cast
        if fn in {"int", "float", "str", "bool"} and len(node.args) == 1:
            return _extract_ast_scalar(node.args[0])
        if fn in {"os.getenv", "os.environ.get", "getenv"} and len(node.args) >= 2:
            return _extract_ast_scalar(node.args[1])
    return None


def _extract_python_constants(tree: ast.Module) -> list[tuple[str, str]]:
    """Extract safe module-level and Config-class UPPER_CASE constants and image/spec strings."""
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _record(name: str, val: str) -> None:
        if len(out) >= 40 or _SECRET_VAR_RE.search(name):
            return
        clean_v = _clean_line(val, max_len=160)
        if not clean_v or (name, clean_v) in seen:
            return
        seen.add((name, clean_v))
        out.append((name, clean_v))

    def _scan_assign(target_name: str, val_node: ast.AST | None, prefix: str = "") -> None:
        if val_node is None or not target_name or len(target_name) < 2:
            return
        if _SECRET_VAR_RE.search(target_name):
            return
        is_upper = target_name.isupper() and any(ch.isalpha() for ch in target_name)
        full_name = f"{prefix}{target_name}" if prefix else target_name
        scalar = _extract_ast_scalar(val_node)
        if scalar is not None and is_upper:
            _record(full_name, scalar)
            return
        # Scan shallow dicts / dataclass/Spec calls inside UPPER_CASE or *_SPECS / *_IMAGES constants
        if is_upper or target_name.lower().endswith(("specs", "spec", "images", "image", "config", "defaults")):
            if isinstance(val_node, ast.Dict):
                for k_node, v_node in zip(val_node.keys, val_node.values):
                    k_str = _extract_ast_scalar(k_node) if k_node is not None else None
                    if not k_str or _SECRET_VAR_RE.search(k_str):
                        continue
                    v_scalar = _extract_ast_scalar(v_node)
                    if v_scalar is not None:
                        _record(f"{full_name}.{k_str}", v_scalar)
                    elif isinstance(v_node, ast.Dict):
                        for sk, sv in zip(v_node.keys, v_node.values):
                            sk_s = _extract_ast_scalar(sk) if sk is not None else None
                            sv_s = _extract_ast_scalar(sv)
                            if sk_s and sv_s and not _SECRET_VAR_RE.search(sk_s) and sk_s.lower() in {
                                "image", "docker_image", "base_image", "version", "runtime", "port", "host", "database", "cmd", "command"
                            }:
                                _record(f"{full_name}.{k_str}.{sk_s}", sv_s)
                    elif isinstance(v_node, ast.Call):
                        for kw in v_node.keywords:
                            if kw.arg and kw.arg.lower() in {
                                "image", "docker_image", "base_image", "version", "runtime", "port", "host", "database"
                            }:
                                kw_s = _extract_ast_scalar(kw.value)
                                if kw_s:
                                    _record(f"{full_name}.{k_str}.{kw.arg}", kw_s)

    for top in tree.body:
        if isinstance(top, ast.Assign):
            for tgt in top.targets:
                if isinstance(tgt, ast.Name):
                    _scan_assign(tgt.id, top.value)
        elif isinstance(top, ast.AnnAssign) and isinstance(top.target, ast.Name):
            _scan_assign(top.target.id, top.value)
        elif isinstance(top, ast.ClassDef) and any(
            tok in top.name.lower() for tok in ("config", "settings", "spec", "const", "env")
        ):
            for child in top.body:
                if isinstance(child, ast.Assign):
                    for tgt in child.targets:
                        if isinstance(tgt, ast.Name):
                            _scan_assign(tgt.id, child.value, prefix=f"{top.name}.")
                elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                    _scan_assign(child.target.id, child.value, prefix=f"{top.name}.")
    return out


def _clean_line(text: str, max_len: int = 220) -> str:
    compact = " ".join(scrub_secrets(text).split())
    if len(compact) > max_len:
        return compact[: max_len - 3].rstrip() + "..."
    return compact


def _format_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    args = node.args
    parts: list[str] = []

    pos_all = list(args.posonlyargs) + list(args.args)
    n_pos_def = len(args.defaults)
    def_offset = len(pos_all) - n_pos_def

    for idx, arg in enumerate(pos_all):
        ann = f": {ast.unparse(arg.annotation)}" if arg.annotation is not None else ""
        default = "=..." if idx >= def_offset else ""
        parts.append(f"{arg.arg}{ann}{default}")
        if args.posonlyargs and idx == len(args.posonlyargs) - 1:
            parts.append("/")

    if args.vararg is not None:
        ann = f": {ast.unparse(args.vararg.annotation)}" if args.vararg.annotation is not None else ""
        parts.append(f"*{args.vararg.arg}{ann}")
    elif args.kwonlyargs:
        parts.append("*")

    for idx, kw in enumerate(args.kwonlyargs):
        ann = f": {ast.unparse(kw.annotation)}" if kw.annotation is not None else ""
        default = "=..." if args.kw_defaults[idx] is not None else ""
        parts.append(f"{kw.arg}{ann}{default}")

    if args.kwarg is not None:
        ann = f": {ast.unparse(args.kwarg.annotation)}" if args.kwarg.annotation is not None else ""
        parts.append(f"**{args.kwarg.arg}{ann}")

    ret = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    sig = f"({', '.join(parts)}){ret}"
    return _clean_line(sig, max_len=240)


def _dotted_expr(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _dotted_expr(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return None


def _resolve_relative_module(current_mod: str, is_pkg_init: bool, level: int, target: str | None) -> str:
    if level == 0:
        return target or ""
    parts = current_mod.split(".")
    anchor = parts if is_pkg_init else parts[:-1]
    keep = max(0, len(anchor) - (level - 1))
    prefix = ".".join(anchor[:keep])
    if target and prefix:
        return f"{prefix}.{target}"
    return target or prefix


@dataclass
class _ParsedPythonInfo:
    file: ScannedFile
    text: str
    line_count: int
    module_name: str
    is_pkg_init: bool
    tree: ast.Module | None
    parse_error: str | None
    imports: list[str]
    import_map: dict[str, str]
    symbols: list[dict[str, Any]]
    rationale_notes: list[tuple[int, str]]


class CodebaseExtractor:
    """Extracts structured, secret-scrubbed facts from source code, configs, and docs."""

    def __init__(self, *, use_graphify_polyglot: bool = True) -> None:
        self.use_graphify_polyglot = use_graphify_polyglot

    def extract_batch(
        self,
        files: list[ScannedFile],
        known_symbol_index: dict[str, str] | None = None,
    ) -> list[ExtractedFile]:
        """Extract all scanned files with two-pass cross-file symbol resolution."""
        py_files = [f for f in files if f.category == "python"]
        other_files = [f for f in files if f.category != "python"]

        parsed_py = [self._parse_python_stage1(f) for f in py_files]

        # Build lookup from alias / dotted suffix -> canonical symbol ID across batch + known DB symbols
        sym_lookup: dict[str, str] = dict(known_symbol_index or {})
        module_sym_sets: dict[str, set[str]] = {}
        pkg_dirs: set[str] = set()
        for info in parsed_py:
            if info.is_pkg_init and "/" in info.file.rel_path:
                pkg_dirs.add(info.file.rel_path.rsplit("/", 1)[0])
        source_prefixes: set[str] = set()
        for pd in pkg_dirs:
            parent_dir = pd.rsplit("/", 1)[0] if "/" in pd else ""
            if parent_dir and parent_dir not in pkg_dirs:
                source_prefixes.add(parent_dir.replace("/", "."))
        for info in parsed_py:
            parts = info.file.rel_path.split("/")
            for idx, part in enumerate(parts[:-1]):
                if part == "src":
                    cand = "/".join(parts[: idx + 1])
                    if cand not in pkg_dirs:
                        source_prefixes.add(cand.replace("/", "."))

        for info in parsed_py:
            mod_id = f"code:module:{info.module_name}"
            sym_lookup[info.module_name] = mod_id
            for sp in source_prefixes:
                if info.module_name.startswith(sp + "."):
                    short_mod = info.module_name[len(sp) + 1 :]
                    sym_lookup.setdefault(short_mod, mod_id)
            s_names: set[str] = set()
            for sym in info.symbols:
                qual = sym["qualname"]
                cid = f"code:symbol:{info.module_name}.{qual}"
                s_names.add(qual)
                sym_lookup[f"{info.module_name}.{qual}"] = cid
                for sp in source_prefixes:
                    if info.module_name.startswith(sp + "."):
                        short_mod = info.module_name[len(sp) + 1 :]
                        sym_lookup.setdefault(f"{short_mod}.{qual}", cid)
                if qual not in sym_lookup:
                    sym_lookup[qual] = cid
            module_sym_sets[info.module_name] = s_names

        out: list[ExtractedFile] = []
        for info in parsed_py:
            # Build per-file scoped lookup prioritizing enclosing source root over global fallback
            local_lookup = sym_lookup
            rel_dir = info.file.rel_path.rsplit("/", 1)[0] if "/" in info.file.rel_path else ""
            matching_sps = [sp for sp in sorted(source_prefixes, key=len, reverse=True) if rel_dir.replace("/", ".").startswith(sp)]
            if matching_sps:
                local_lookup = dict(sym_lookup)
                for sp in matching_sps:
                    prefix_dot = sp + "."
                    for k, v in sym_lookup.items():
                        if k.startswith(prefix_dot):
                            local_lookup[k[len(prefix_dot) :]] = v
            out.append(self._finalize_python(info, local_lookup, module_sym_sets))

        # Populate file path aliases for doc cross-referencing
        doc_ref_targets: dict[str, str] = dict(sym_lookup)
        for f in files:
            if f.category == "python":
                mod_name = rel_path_to_module(f.rel_path)
                doc_ref_targets[f.rel_path] = f"code:module:{mod_name}"
            elif f.category == "config":
                doc_ref_targets[f.rel_path] = f"config:{f.rel_path}"

        for f in other_files:
            if f.category == "config":
                out.append(self._extract_config(f))
            elif f.category == "markdown":
                out.append(self._extract_markdown(f, doc_ref_targets))
            elif f.category == "polyglot":
                out.append(self._extract_polyglot(f))

        out.sort(key=lambda e: e.rel_path)
        return out

    def _parse_python_stage1(self, sf: ScannedFile) -> _ParsedPythonInfo:
        text = sf.raw_bytes.decode("utf-8", errors="replace")
        line_count = len(text.splitlines())
        module_name = rel_path_to_module(sf.rel_path)
        is_pkg_init = sf.rel_path.endswith("/__init__.py") or sf.rel_path == "__init__.py"

        rationale_notes: list[tuple[int, str]] = []
        try:
            for tok in tokenize.generate_tokens(io.StringIO(text).readline):
                if tok.type == tokenize.COMMENT:
                    m = _RATIONALE_RE.match(tok.string.strip())
                    if m:
                        rationale_notes.append((tok.start[0], _clean_line(f"{m.group(1).upper()}: {m.group(2)}")))
        except tokenize.TokenError:
            pass

        try:
            tree = ast.parse(text, filename=sf.rel_path)
            parse_error = None
        except SyntaxError as exc:
            tree = None
            parse_error = f"SyntaxError at line {exc.lineno}: {exc.msg}"

        imports: list[str] = []
        import_map: dict[str, str] = {}
        symbols: list[dict[str, Any]] = []

        if tree is not None:
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        imports.append(alias.name)
                        local = alias.asname or alias.name.split(".")[0]
                        import_map[local] = alias.name
                elif isinstance(node, ast.ImportFrom):
                    resolved_mod = _resolve_relative_module(module_name, is_pkg_init, node.level, node.module)
                    if resolved_mod:
                        imports.append(resolved_mod)
                    for alias in node.names:
                        if alias.name == "*":
                            continue
                        local = alias.asname or alias.name
                        import_map[local] = f"{resolved_mod}.{alias.name}" if resolved_mod else alias.name

            for top in tree.body:
                if isinstance(top, ast.ClassDef):
                    bases = [b for b in (_dotted_expr(base) for base in top.bases) if b]
                    symbols.append(
                        {
                            "kind": "class",
                            "qualname": top.name,
                            "class_name": None,
                            "node": top,
                            "bases": bases,
                            "signature": f"class {top.name}({', '.join(bases)})" if bases else f"class {top.name}",
                            "lineno": top.lineno,
                            "end_lineno": getattr(top, "end_lineno", top.lineno),
                            "doc": ast.get_docstring(top),
                        }
                    )
                    for child in top.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                            kind = "async_function" if isinstance(child, ast.AsyncFunctionDef) else "method"
                            symbols.append(
                                {
                                    "kind": kind,
                                    "qualname": f"{top.name}.{child.name}",
                                    "class_name": top.name,
                                    "node": child,
                                    "bases": [],
                                    "signature": _format_signature(child),
                                    "lineno": child.lineno,
                                    "end_lineno": getattr(child, "end_lineno", child.lineno),
                                    "doc": ast.get_docstring(child),
                                }
                            )
                elif isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    kind = "async_function" if isinstance(top, ast.AsyncFunctionDef) else "function"
                    symbols.append(
                        {
                            "kind": kind,
                            "qualname": top.name,
                            "class_name": None,
                            "node": top,
                            "bases": [],
                            "signature": _format_signature(top),
                            "lineno": top.lineno,
                            "end_lineno": getattr(top, "end_lineno", top.lineno),
                            "doc": ast.get_docstring(top),
                        }
                    )

        # Deduplicate preserving order
        seen_imp: set[str] = set()
        uniq_imports: list[str] = []
        for imp in imports:
            if imp and imp not in seen_imp:
                seen_imp.add(imp)
                uniq_imports.append(imp)

        return _ParsedPythonInfo(
            file=sf,
            text=text,
            line_count=line_count,
            module_name=module_name,
            is_pkg_init=is_pkg_init,
            tree=tree,
            parse_error=parse_error,
            imports=uniq_imports,
            import_map=import_map,
            symbols=symbols,
            rationale_notes=rationale_notes,
        )

    def _resolve_call_target(
        self,
        raw_call: str,
        info: _ParsedPythonInfo,
        class_name: str | None,
        sym_lookup: dict[str, str],
        module_sym_sets: dict[str, set[str]],
    ) -> tuple[str, ExtractionLabel] | None:
        base_head = raw_call.split(".")[0]
        if raw_call in _BUILTIN_CALLS or (base_head == raw_call and raw_call in _BUILTIN_CALLS):
            return None
        parts = raw_call.split(".")
        if len(parts) > 1 and parts[-1] in _CONTAINER_METHODS and base_head not in info.import_map:
            is_own_method = (
                parts[0] in {"self", "cls"}
                and class_name
                and len(parts) == 2
                and f"{class_name}.{parts[1]}" in module_sym_sets.get(info.module_name, set())
            )
            if not is_own_method:
                return None

        # self.method(...) inside class
        if parts[0] in {"self", "cls"} and class_name and len(parts) == 2:
            local_qual = f"{class_name}.{parts[1]}"
            if local_qual in module_sym_sets.get(info.module_name, set()):
                return f"code:symbol:{info.module_name}.{local_qual}", ExtractionLabel.EXTRACTED
            return f"{info.module_name}.{class_name}.{parts[1]}", ExtractionLabel.INFERRED_WEAK

        # Local symbol in same module
        if parts[0] in module_sym_sets.get(info.module_name, set()):
            candidate_dotted = f"{info.module_name}.{raw_call}"
            return (
                sym_lookup.get(candidate_dotted, f"code:symbol:{candidate_dotted}" if len(parts) <= 2 else candidate_dotted),
                ExtractionLabel.EXTRACTED,
            )

        # Imported module/class alias resolution
        if parts[0] in info.import_map:
            mapped_head = info.import_map[parts[0]]
            full_target = f"{mapped_head}.{'.'.join(parts[1:])}" if len(parts) > 1 else mapped_head
            if full_target in sym_lookup:
                return sym_lookup[full_target], ExtractionLabel.EXTRACTED
            # Prefix up to exported symbol (e.g. module.Class.method -> code:symbol:... if known)
            return full_target, ExtractionLabel.EXTRACTED

        # Unresolved call (external dependency or attribute call on dynamic object)
        return raw_call, ExtractionLabel.INFERRED_WEAK

    def _finalize_python(
        self,
        info: _ParsedPythonInfo,
        sym_lookup: dict[str, str],
        module_sym_sets: dict[str, set[str]],
    ) -> ExtractedFile:
        mod_id = f"code:module:{info.module_name}"
        entities: list[EntitySpec] = [
            EntitySpec(
                canonical_id=mod_id,
                entity_type="CodeModule",
                aliases=(info.file.rel_path, info.module_name),
            )
        ]
        claims: list[ClaimSpec] = []
        excerpt_lines: list[str] = [
            f"[CODEBASE_FILE] path={info.file.rel_path} module={info.module_name} sha256={info.file.sha256}"
        ]

        def _add_claim(
            subj: str,
            pred: str,
            val: str,
            line_text: str,
            *,
            label: ExtractionLabel = ExtractionLabel.EXTRACTED,
            kind: Literal["single", "multi"] = "single",
        ) -> None:
            safe_line = scrub_secrets(line_text)
            safe_val = scrub_secrets(str(val))
            excerpt_lines.append(safe_line)
            claims.append(
                ClaimSpec(
                    subject=subj,
                    predicate=pred,
                    value=safe_val,
                    quote=safe_line,
                    extraction_label=label,
                    source_class=SourceClass.VERIFIED_TOOL,
                    source_id="codebase-indexer",
                    value_kind=kind,
                )
            )

        _add_claim(mod_id, "file_sha256", info.file.sha256, f"{mod_id} file_sha256 = {info.file.sha256}", kind="single")
        _add_claim(mod_id, "file_status", "active", f"{mod_id} file_status = active", kind="single")
        _add_claim(mod_id, "file_language", "python", f"{mod_id} file_language = python", kind="single")
        _add_claim(mod_id, "file_line_count", str(info.line_count), f"{mod_id} file_line_count = {info.line_count}", kind="single")

        if info.tree is not None:
            mod_doc = ast.get_docstring(info.tree)
            if mod_doc:
                first_line = _clean_line(next((ln for ln in mod_doc.splitlines() if ln.strip()), ""))
                if first_line:
                    _add_claim(mod_id, "doc_summary", first_line, f"{mod_id} doc_summary = {first_line}", kind="single")
            for cname, cval in _extract_python_constants(info.tree):
                _add_claim(
                    mod_id,
                    "config_constant",
                    f"{cname}={cval}",
                    f"{mod_id} {cname} = {cval}",
                    kind="multi",
                )

        for lineno, note_text in info.rationale_notes[:25]:
            _add_claim(
                mod_id,
                "rationale_note",
                note_text,
                f"{mod_id} L{lineno} rationale_note = {note_text}",
                kind="multi",
            )

        for imp in info.imports:
            target = sym_lookup.get(imp, imp)
            _add_claim(mod_id, "imports_module", target, f"{mod_id} imports_module {target}", kind="multi")

        for sym in info.symbols:
            qual = sym["qualname"]
            sym_id = f"code:symbol:{info.module_name}.{qual}"
            entities.append(
                EntitySpec(
                    canonical_id=sym_id,
                    entity_type="CodeSymbol",
                    aliases=(f"{info.module_name}.{qual}", f"{info.file.rel_path}::{qual}", qual),
                )
            )
            _add_claim(mod_id, "defines_symbol", sym_id, f"{mod_id} defines_symbol {sym_id}", kind="multi")
            _add_claim(sym_id, "file_status", "active", f"{sym_id} file_status = active", kind="single")
            _add_claim(sym_id, "symbol_kind", sym["kind"], f"{sym_id} symbol_kind = {sym['kind']}", kind="single")
            _add_claim(
                sym_id,
                "symbol_signature",
                sym["signature"],
                f"{sym_id} symbol_signature = {sym['signature']}",
                kind="single",
            )
            loc = f"{info.file.rel_path}:L{sym['lineno']}-L{sym['end_lineno']}"
            _add_claim(sym_id, "symbol_location", loc, f"{sym_id} symbol_location = {loc}", kind="single")

            if sym["doc"]:
                first_doc = _clean_line(next((ln for ln in sym["doc"].splitlines() if ln.strip()), ""))
                if first_doc:
                    _add_claim(sym_id, "doc_summary", first_doc, f"{sym_id} doc_summary = {first_doc}", kind="single")

            for base in sym["bases"]:
                mapped_base = info.import_map.get(base.split(".")[0])
                resolved_base = (
                    f"{mapped_base}.{'.'.join(base.split('.')[1:])}" if mapped_base and "." in base else (mapped_base or base)
                )
                resolved_base = sym_lookup.get(resolved_base, resolved_base)
                _add_claim(sym_id, "inherits_from", resolved_base, f"{sym_id} inherits_from {resolved_base}", kind="multi")

            if sym["kind"] != "class":
                seen_calls: set[tuple[str, ExtractionLabel]] = set()
                for subnode in ast.walk(sym["node"]):
                    if isinstance(subnode, ast.Call):
                        callee_raw = _dotted_expr(subnode.func)
                        if not callee_raw:
                            continue
                        resolved = self._resolve_call_target(callee_raw, info, sym["class_name"], sym_lookup, module_sym_sets)
                        if resolved is None:
                            continue
                        target_name, lbl = resolved
                        if target_name == sym_id:
                            continue
                        if (target_name, lbl) in seen_calls:
                            continue
                        seen_calls.add((target_name, lbl))
                        _add_claim(
                            sym_id,
                            "calls_symbol",
                            target_name,
                            f"{sym_id} calls_symbol ({lbl.value}) {target_name}",
                            label=lbl,
                            kind="multi",
                        )

        return ExtractedFile(
            rel_path=info.file.rel_path,
            category=info.file.category,
            sha256=info.file.sha256,
            entities=entities,
            claims=claims,
            raw_excerpt_text="\n".join(excerpt_lines),
            parse_error=info.parse_error,
        )

    def _extract_config(self, sf: ScannedFile) -> ExtractedFile:
        text = sf.raw_bytes.decode("utf-8", errors="replace")
        line_count = len(text.splitlines())
        ent_id = f"config:{sf.rel_path}"
        aliases = [sf.rel_path]
        if sf.rel_path == "pyproject.toml":
            aliases.append("pyproject.toml")

        claims: list[ClaimSpec] = []
        excerpt_lines: list[str] = [f"[CODEBASE_CONFIG] path={sf.rel_path} sha256={sf.sha256}"]

        def _add_claim(pred: str, val: str, line_text: str, *, kind: Literal["single", "multi"] = "single") -> None:
            safe_line = scrub_secrets(line_text)
            safe_val = scrub_secrets(str(val))
            excerpt_lines.append(safe_line)
            claims.append(
                ClaimSpec(
                    subject=ent_id,
                    predicate=pred,
                    value=safe_val,
                    quote=safe_line,
                    extraction_label=ExtractionLabel.EXTRACTED,
                    source_class=SourceClass.VERIFIED_TOOL,
                    source_id="codebase-indexer",
                    value_kind=kind,
                )
            )

        name_low = sf.abs_path.name.lower()
        suffix_low = sf.abs_path.suffix.lower()
        if suffix_low == ".toml":
            lang = "toml"
        elif name_low == "package.json":
            lang = "json"
        elif name_low.startswith("requirements") and suffix_low == ".txt":
            lang = "requirements"
        elif name_low == "dockerfile" or name_low.startswith("dockerfile.") or suffix_low == ".dockerfile":
            lang = "dockerfile"
        else:
            lang = "yaml"

        if name_low in {"package.json", "requirements.txt", "docker-compose.yml", "docker-compose.yaml", "dockerfile"}:
            if name_low not in aliases:
                aliases.append(name_low)

        _add_claim("file_sha256", sf.sha256, f"{ent_id} file_sha256 = {sf.sha256}", kind="single")
        _add_claim("file_status", "active", f"{ent_id} file_status = active", kind="single")
        _add_claim("file_language", lang, f"{ent_id} file_language = {lang}", kind="single")
        _add_claim("file_line_count", str(line_count), f"{ent_id} file_line_count = {line_count}", kind="single")

        parse_error: str | None = None
        if lang == "toml":
            try:
                data = tomllib.loads(text)
            except tomllib.TOMLDecodeError as exc:
                data = {}
                parse_error = str(exc)
            proj = data.get("project") if isinstance(data, dict) else None
            if isinstance(proj, dict):
                if isinstance(proj.get("version"), str) and proj["version"].strip():
                    _add_claim("version", proj["version"].strip(), f"{ent_id} version = {proj['version'].strip()}")
                if isinstance(proj.get("requires-python"), str) and proj["requires-python"].strip():
                    rp = proj["requires-python"].strip()
                    _add_claim("requires_python", rp, f"{ent_id} requires_python = {rp}")
                deps: list[str] = list(proj.get("dependencies") or [])
                opt = proj.get("optional-dependencies") or {}
                if isinstance(opt, dict):
                    for vals in opt.values():
                        if isinstance(vals, list):
                            deps.extend(str(v) for v in vals)
                seen_dep: set[str] = set()
                for raw_dep in deps:
                    m = _DEP_NAME_RE.match(str(raw_dep))
                    if not m:
                        continue
                    pkg = m.group(1).lower()
                    if pkg not in seen_dep:
                        seen_dep.add(pkg)
                        _add_claim("package_dependency", pkg, f"{ent_id} package_dependency = {str(raw_dep).strip()}", kind="multi")
        elif lang == "json":
            try:
                data = json.loads(text)
            except json.JSONDecodeError as exc:
                data = None
                parse_error = str(exc)
            if isinstance(data, dict):
                if isinstance(data.get("version"), str) and data["version"].strip():
                    _add_claim("version", data["version"].strip(), f"{ent_id} version = {data['version'].strip()}")
                seen_dep: set[str] = set()
                for dep_section in ("dependencies", "devDependencies", "peerDependencies"):
                    sec = data.get(dep_section)
                    if not isinstance(sec, dict):
                        continue
                    for pkg_raw, ver_raw in sec.items():
                        pkg = str(pkg_raw).strip()
                        ver = str(ver_raw).strip()
                        if not pkg or pkg in seen_dep:
                            continue
                        seen_dep.add(pkg)
                        dep_val = f"{pkg}@{ver}" if ver else pkg
                        _add_claim("package_dependency", dep_val, f"{ent_id} {dep_section} {pkg}: {ver}", kind="multi")
        elif lang == "requirements":
            seen_dep = set()
            for raw_line in text.splitlines():
                line = raw_line.split("#", 1)[0].strip()
                if not line or line.startswith(("-", "--")):
                    continue
                m = _DEP_NAME_RE.match(line)
                if not m:
                    continue
                pkg = m.group(1).lower()
                if pkg not in seen_dep:
                    seen_dep.add(pkg)
                    _add_claim("package_dependency", line, f"{ent_id} package_dependency = {line}", kind="multi")
        elif lang == "dockerfile":
            seen_img: set[str] = set()
            for raw_line in text.splitlines():
                stripped = raw_line.strip()
                if stripped.upper().startswith("FROM "):
                    parts = stripped.split()
                    img = parts[1] if len(parts) >= 2 else ""
                    if img and img not in seen_img:
                        seen_img.add(img)
                        _add_claim("base_image", img, f"{ent_id} FROM {img}", kind="multi")
        else:
            try:
                data = yaml.safe_load(text)
            except yaml.YAMLError as exc:
                data = None
                parse_error = str(exc)
            if isinstance(data, dict):
                for key, (pred, kind) in _SAFE_CONFIG_KEYS.items():
                    if key in data and isinstance(data[key], (str, int, float)):
                        val = str(data[key]).strip()
                        if val:
                            _add_claim(pred, val, f"{ent_id} {pred} = {val}", kind=kind)  # type: ignore[arg-type]
                services = data.get("services")
                if isinstance(services, dict):
                    for svc_name, svc_cfg in services.items():
                        if not isinstance(svc_cfg, dict):
                            continue
                        img = svc_cfg.get("image")
                        if isinstance(img, str) and img.strip():
                            img_s = img.strip()
                            _add_claim("service_image", f"{svc_name}={img_s}", f"{ent_id} service {svc_name} image = {img_s}", kind="multi")

        return ExtractedFile(
            rel_path=sf.rel_path,
            category=sf.category,
            sha256=sf.sha256,
            entities=[EntitySpec(canonical_id=ent_id, entity_type="Config", aliases=tuple(aliases))],
            claims=claims,
            raw_excerpt_text="\n".join(excerpt_lines),
            parse_error=parse_error,
        )

    def _extract_markdown(self, sf: ScannedFile, doc_ref_targets: dict[str, str]) -> ExtractedFile:
        text = sf.raw_bytes.decode("utf-8", errors="replace")
        lines = text.splitlines()
        line_count = len(lines)
        ent_id = f"doc:{sf.rel_path}"

        claims: list[ClaimSpec] = []
        excerpt_lines: list[str] = [f"[CODEBASE_DOC] path={sf.rel_path} sha256={sf.sha256}"]

        def _add_claim(
            pred: str,
            val: str,
            line_text: str,
            *,
            kind: Literal["single", "multi"] = "single",
            source_class: SourceClass = SourceClass.DOCUMENT,
            source_id: str = "codebase-doc-parser",
            depends_on: tuple[dict[str, Any], ...] = (),
        ) -> None:
            safe_line = scrub_secrets(line_text)
            safe_val = scrub_secrets(str(val))
            excerpt_lines.append(safe_line)
            claims.append(
                ClaimSpec(
                    subject=ent_id,
                    predicate=pred,
                    value=safe_val,
                    quote=safe_line,
                    extraction_label=ExtractionLabel.EXTRACTED,
                    source_class=source_class,
                    source_id=source_id,
                    value_kind=kind,
                    depends_on=depends_on,
                )
            )

        _add_claim("file_sha256", sf.sha256, f"{ent_id} file_sha256 = {sf.sha256}", source_class=SourceClass.VERIFIED_TOOL, source_id="codebase-indexer")
        _add_claim("file_status", "active", f"{ent_id} file_status = active", source_class=SourceClass.VERIFIED_TOOL, source_id="codebase-indexer")
        _add_claim("file_language", "markdown", f"{ent_id} file_language = markdown", source_class=SourceClass.VERIFIED_TOOL, source_id="codebase-indexer")
        _add_claim("file_line_count", str(line_count), f"{ent_id} file_line_count = {line_count}", source_class=SourceClass.VERIFIED_TOOL, source_id="codebase-indexer")

        # Extract H1 title + top headings & first descriptive paragraph
        headings: list[str] = []
        first_para = ""
        in_code = False
        for raw_line in lines:
            stripped = raw_line.strip()
            if stripped.startswith("```"):
                in_code = not in_code
                continue
            if in_code:
                continue
            if stripped.startswith("#"):
                h_txt = stripped.lstrip("#").strip()
                if h_txt:
                    headings.append(h_txt)
            elif stripped and not first_para and not stripped.startswith(("---", "===", "|", ">", "!")):
                first_para = stripped

        summary_src = f"{headings[0]}: {first_para}" if headings and first_para else (headings[0] if headings else first_para)
        if summary_src:
            summary = _clean_line(summary_src, max_len=240)
            _add_claim("doc_summary", summary, f"{ent_id} doc_summary = {summary}")

        for h in headings[:8]:
            clean_h = _clean_line(h, max_len=160)
            if clean_h:
                _add_claim("rationale_note", f"Section: {clean_h}", f"{ent_id} section = {clean_h}", kind="multi")

        # Link backtick references to known code/config entities so docs & code connect structurally
        seen_refs: set[str] = set()
        for m in _BACKTICK_REF_RE.finditer(text):
            token = m.group(1).strip()
            target = doc_ref_targets.get(token)
            if target and target not in seen_refs and target != ent_id:
                seen_refs.add(target)
                _add_claim(
                    "imports_module",
                    target,
                    f"{ent_id} references {target} (via {token})",
                    kind="multi",
                    depends_on=({"entity": target, "predicate": "file_status", "op": "==", "value": "active"},),
                )

        return ExtractedFile(
            rel_path=sf.rel_path,
            category=sf.category,
            sha256=sf.sha256,
            entities=[EntitySpec(canonical_id=ent_id, entity_type="Document", aliases=(sf.rel_path,))],
            claims=claims,
            raw_excerpt_text="\n".join(excerpt_lines),
        )

    def _extract_polyglot(self, sf: ScannedFile) -> ExtractedFile:
        """Use graphify.extract if installed for non-Python languages; otherwise minimal file metadata."""
        text = sf.raw_bytes.decode("utf-8", errors="replace")
        line_count = len(text.splitlines())
        ent_id = f"code:file:{sf.rel_path}"
        claims: list[ClaimSpec] = []
        excerpt_lines: list[str] = [f"[CODEBASE_FILE] path={sf.rel_path} sha256={sf.sha256}"]

        def _add_claim(
            subj: str,
            pred: str,
            val: str,
            line_text: str,
            *,
            label: ExtractionLabel = ExtractionLabel.EXTRACTED,
            kind: Literal["single", "multi"] = "single",
        ) -> None:
            safe_line = scrub_secrets(line_text)
            safe_val = scrub_secrets(str(val))
            excerpt_lines.append(safe_line)
            claims.append(
                ClaimSpec(
                    subject=subj,
                    predicate=pred,
                    value=safe_val,
                    quote=safe_line,
                    extraction_label=label,
                    source_class=SourceClass.VERIFIED_TOOL,
                    source_id="codebase-indexer",
                    value_kind=kind,
                )
            )

        lang = sf.abs_path.suffix.lstrip(".").lower() or "text"
        _add_claim(ent_id, "file_sha256", sf.sha256, f"{ent_id} file_sha256 = {sf.sha256}")
        _add_claim(ent_id, "file_status", "active", f"{ent_id} file_status = active")
        _add_claim(ent_id, "file_language", lang, f"{ent_id} file_language = {lang}")
        _add_claim(ent_id, "file_line_count", str(line_count), f"{ent_id} file_line_count = {line_count}")

        entities: list[EntitySpec] = [EntitySpec(canonical_id=ent_id, entity_type="CodeModule", aliases=(sf.rel_path,))]

        graphify_symbols = 0
        graphify_imports = 0
        if self.use_graphify_polyglot and importlib.util.find_spec("graphify") is not None:
            try:
                from graphify.extract import extract as graphify_extract  # type: ignore

                result = graphify_extract([sf.abs_path])
                nodes_by_id: dict[str, dict[str, Any]] = {}
                for n in result.get("nodes", []) or []:
                    nid = str(n.get("id", ""))
                    if nid:
                        nodes_by_id[nid] = n
                        label = str(n.get("label") or nid)
                        sym_id = f"code:symbol:{sf.rel_path}::{label}"
                        entities.append(EntitySpec(canonical_id=sym_id, entity_type="CodeSymbol", aliases=(f"{sf.rel_path}::{label}",)))
                        _add_claim(ent_id, "defines_symbol", sym_id, f"{ent_id} defines_symbol {sym_id}", kind="multi")
                        kind_str = str(n.get("kind") or "function")
                        if kind_str not in {"module", "class", "function", "method", "async_function", "constant"}:
                            kind_str = "function"
                        _add_claim(sym_id, "symbol_kind", kind_str, f"{sym_id} symbol_kind = {kind_str}")
                        _add_claim(sym_id, "file_status", "active", f"{sym_id} file_status = active")
                        graphify_symbols += 1

                for e in result.get("edges", []) or []:
                    src_n = nodes_by_id.get(str(e.get("source", "")))
                    tgt_raw = str(e.get("target", ""))
                    tgt_n = nodes_by_id.get(tgt_raw)
                    tgt = f"code:symbol:{sf.rel_path}::{tgt_n.get('label', tgt_raw)}" if tgt_n else tgt_raw
                    rel_raw = str(e.get("relation", "")).lower()
                    conf_raw = str(e.get("confidence", "INFERRED")).upper()
                    lbl = ExtractionLabel.EXTRACTED if conf_raw == "EXTRACTED" else ExtractionLabel.INFERRED_WEAK
                    subj = f"code:symbol:{sf.rel_path}::{src_n.get('label', e['source'])}" if src_n else ent_id
                    if "import" in rel_raw:
                        _add_claim(ent_id, "imports_module", tgt, f"{ent_id} imports_module {tgt}", label=lbl, kind="multi")
                        graphify_imports += 1
                    elif "inherit" in rel_raw or "extend" in rel_raw:
                        _add_claim(subj, "inherits_from", tgt, f"{subj} inherits_from {tgt}", label=lbl, kind="multi")
                    elif "call" in rel_raw:
                        _add_claim(subj, "calls_symbol", tgt, f"{subj} calls_symbol {tgt}", label=lbl, kind="multi")
            except Exception:
                pass

        if graphify_symbols == 0 and graphify_imports == 0 and lang in _POLYGLOT_SUPPORTED_LANGS:
            if lang in _POLYGLOT_TS_LANGS:
                poly_imports = extract_js_imports(text)
            elif lang == "go":
                poly_imports = extract_go_imports(text)
            else:
                poly_imports = _extract_rust_imports_raw(text)

            for spec in poly_imports:
                _add_claim(ent_id, "imports_module", spec, f"{ent_id} imports_module {spec}", kind="multi")

            for name, kind_str in _extract_polyglot_symbols(lang, text):
                sym_id = f"code:symbol:{sf.rel_path}::{name}"
                entities.append(EntitySpec(canonical_id=sym_id, entity_type="CodeSymbol", aliases=(f"{sf.rel_path}::{name}",)))
                _add_claim(ent_id, "defines_symbol", sym_id, f"{ent_id} defines_symbol {sym_id}", kind="multi")
                _add_claim(sym_id, "symbol_kind", kind_str, f"{sym_id} symbol_kind = {kind_str}")
                _add_claim(sym_id, "file_status", "active", f"{sym_id} file_status = active")

        if "config" in sf.abs_path.name.lower() and lang in {"js", "ts", "mjs", "cjs"}:
            seen_kv: set[tuple[str, str]] = set()
            for m in _JS_CONFIG_KV_RE.finditer(text):
                k, v = m.group(1), m.group(2).strip()
                if not v or _SECRET_VAR_RE.search(k) or (k, v) in seen_kv:
                    continue
                seen_kv.add((k, v))
                _add_claim(ent_id, "config_setting", f"{k}={v}", f"{ent_id} {k} = {v}", kind="multi")

        return ExtractedFile(
            rel_path=sf.rel_path,
            category=sf.category,
            sha256=sf.sha256,
            entities=entities,
            claims=claims,
            raw_excerpt_text="\n".join(excerpt_lines),
        )
