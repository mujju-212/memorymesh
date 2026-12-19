"""Optional Tree-sitter multi-language AST parser with graceful degradation.

When ``tree_sitter`` and either ``tree_sitter_language_pack`` or
``tree_sitter_languages`` are installed, this module parses source files into
language-agnostic symbol, import, and call records with exact 1-based line
numbers. When those optional dependencies are absent, every public function
degrades gracefully without raising on import.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Canonical Tree-sitter language name mapping by lowercase file extension.
EXTENSION_TO_LANGUAGE: dict[str, str] = {
    ".py": "python",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "tsx",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "jsx",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".cc": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".cs": "c_sharp",
    ".rb": "ruby",
    ".php": "php",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".swift": "swift",
    ".sh": "bash",
}

_SUPPORTED_LANGUAGES: tuple[str, ...] = tuple(sorted(set(EXTENSION_TO_LANGUAGE.values())))

_FUNCTION_NODE_TYPES: dict[str, str] = {
    "function_definition": "function",
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "function_item": "function",
    "method_definition": "method",
    "method_declaration": "method",
    "singleton_method": "method",
    "method": "method",
    "constructor_declaration": "constructor",
}

_TYPE_NODE_TYPES: dict[str, str] = {
    "class_definition": "class",
    "class_declaration": "class",
    "class_specifier": "class",
    "class": "class",
    "struct_item": "struct",
    "struct_specifier": "struct",
    "struct_declaration": "struct",
    "interface_declaration": "interface",
    "trait_item": "trait",
    "trait_declaration": "trait",
    "enum_item": "enum",
    "enum_declaration": "enum",
    "type_alias_declaration": "type",
    "mod_item": "module",
    "module": "module",
}

_CALL_NODE_TYPES = frozenset(
    {
        "call",
        "call_expression",
        "method_invocation",
        "invocation_expression",
        "function_call_expression",
        "member_call_expression",
        "new_expression",
    }
)


@dataclass(frozen=True)
class SymbolDef:
    """A symbol definition extracted from a source file."""

    name: str
    kind: str
    line_no: int


@dataclass(frozen=True)
class ImportRef:
    """An import, use, include, or require reference."""

    target: str
    line_no: int


@dataclass(frozen=True)
class CallRef:
    """A call expression reference."""

    caller: str | None
    callee: str
    line_no: int


@dataclass
class ParsedFile:
    """Structured parse output for a single source file."""

    relpath: str
    language: str
    symbols: list[SymbolDef] = field(default_factory=list)
    imports: list[ImportRef] = field(default_factory=list)
    calls: list[CallRef] = field(default_factory=list)
    parser: str = "tree-sitter"


def _try_import_backends() -> tuple[Any | None, Any | None]:
    """Lazily import optional Tree-sitter bindings without failing."""
    ts_mod: Any | None = None
    pack_mod: Any | None = None
    try:
        import tree_sitter as _ts  # type: ignore[import-not-found]

        ts_mod = _ts
    except Exception:
        return None, None

    for mod_name in ("tree_sitter_language_pack", "tree_sitter_languages"):
        try:
            pack_mod = __import__(mod_name)
            break
        except Exception:
            continue

    return ts_mod, pack_mod


def is_treesitter_available() -> bool:
    """Return True if ``tree_sitter`` and a language pack are importable."""
    ts_mod, pack_mod = _try_import_backends()
    return ts_mod is not None and pack_mod is not None


def supported_languages() -> list[str]:
    """Return sorted canonical Tree-sitter language names supported."""
    return list(_SUPPORTED_LANGUAGES)


def detect_language(relpath: str) -> str | None:
    """Map a file path extension to its canonical Tree-sitter language name."""
    suffix = Path(relpath).suffix.lower()
    return EXTENSION_TO_LANGUAGE.get(suffix)


def _node_line(node: Any) -> int:
    start_point = getattr(node, "start_point", None)
    if start_point is None:
        return 1
    try:
        return int(start_point[0]) + 1
    except Exception:
        return 1


def _node_text(node: Any, source_bytes: bytes) -> str:
    if node is None:
        return ""
    try:
        start = int(node.start_byte)
        end = int(node.end_byte)
        return source_bytes[start:end].decode("utf-8", errors="replace").strip()
    except Exception:
        return ""


def _child_field(node: Any, field_name: str) -> Any:
    fn = getattr(node, "child_by_field_name", None)
    if callable(fn):
        try:
            return fn(field_name)
        except Exception:
            return None
    return None


def _children(node: Any) -> list[Any]:
    raw = getattr(node, "children", None)
    if not raw:
        return []
    return list(raw)


def _strip_quotes(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and (
        (text[0] == '"' and text[-1] == '"')
        or (text[0] == "'" and text[-1] == "'")
        or (text[0] == "`" and text[-1] == "`")
        or (text[0] == "<" and text[-1] == ">")
    ):
        return text[1:-1].strip()
    return text


def _extract_c_declarator_name(node: Any, source_bytes: bytes) -> str:
    """Unwrap C/C++ function/pointer declarators to find the identifier name."""
    cur = node
    seen: set[int] = set()
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        ntype = getattr(cur, "type", "")
        if ntype in {"identifier", "field_identifier", "type_identifier", "qualified_identifier"}:
            return _node_text(cur, source_bytes)
        nested = _child_field(cur, "declarator")
        if nested is not None:
            cur = nested
            continue
        name_node = _child_field(cur, "name")
        if name_node is not None:
            cur = name_node
            continue
        found = None
        for ch in _children(cur):
            if getattr(ch, "type", "") in {
                "identifier",
                "field_identifier",
                "type_identifier",
                "qualified_identifier",
            }:
                found = ch
                break
        if found is not None:
            return _node_text(found, source_bytes)
        break
    return ""


def _extract_symbol_name(node: Any, language: str, source_bytes: bytes) -> str:
    name_node = _child_field(node, "name")
    if name_node is not None:
        return _node_text(name_node, source_bytes)

    if language in {"c", "cpp"}:
        declarator = _child_field(node, "declarator")
        if declarator is not None:
            name = _extract_c_declarator_name(declarator, source_bytes)
            if name:
                return name

    for ch in _children(node):
        ctype = getattr(ch, "type", "")
        if ctype in {"identifier", "type_identifier", "field_identifier", "constant", "word"}:
            txt = _node_text(ch, source_bytes)
            if txt:
                return txt
    return ""


def _extract_import_targets(node: Any, language: str, source_bytes: bytes) -> list[str]:
    ntype = getattr(node, "type", "")
    targets: list[str] = []

    if ntype == "import_from_statement":
        mod = _child_field(node, "module_name")
        if mod is not None:
            t = _node_text(mod, source_bytes)
            if t:
                targets.append(t)
        else:
            raw = _node_text(node, source_bytes)
            if raw.startswith("from "):
                part = raw[5:].split(" import ", 1)[0].strip()
                if part:
                    targets.append(part)
        return targets

    if ntype == "import_statement":
        if language in {"typescript", "tsx", "javascript", "jsx"}:
            src = _child_field(node, "source")
            if src is not None:
                t = _strip_quotes(_node_text(src, source_bytes))
                if t:
                    targets.append(t)
                return targets
            for ch in _children(node):
                if getattr(ch, "type", "") in {"string", "string_fragment"}:
                    t = _strip_quotes(_node_text(ch, source_bytes))
                    if t:
                        targets.append(t)
                    return targets
        # Python import statement: `import a, b as c`
        found_children = False
        for ch in _children(node):
            ctype = getattr(ch, "type", "")
            if ctype == "dotted_name":
                t = _node_text(ch, source_bytes)
                if t:
                    targets.append(t)
                    found_children = True
            elif ctype == "aliased_import":
                name_node = _child_field(ch, "name")
                t = _node_text(name_node, source_bytes) if name_node is not None else _node_text(ch, source_bytes)
                t = t.split(" as ", 1)[0].strip()
                if t:
                    targets.append(t)
                    found_children = True
        if not found_children:
            raw = _node_text(node, source_bytes)
            if raw.startswith("import "):
                rest = raw[7:].strip()
                for part in rest.split(","):
                    cleaned = part.strip().split(" as ", 1)[0].strip()
                    if cleaned:
                        targets.append(cleaned)
        return targets

    if ntype == "export_statement":
        src = _child_field(node, "source")
        if src is not None:
            t = _strip_quotes(_node_text(src, source_bytes))
            if t:
                targets.append(t)
        return targets

    if ntype == "import_spec":
        path_node = _child_field(node, "path")
        if path_node is not None:
            t = _strip_quotes(_node_text(path_node, source_bytes))
            if t:
                targets.append(t)
            return targets
        for ch in _children(node):
            if getattr(ch, "type", "") in {"interpreted_string_literal", "raw_string_literal", "string"}:
                t = _strip_quotes(_node_text(ch, source_bytes))
                if t:
                    targets.append(t)
                return targets
        return targets

    if ntype == "use_declaration":
        arg = _child_field(node, "argument")
        if arg is not None:
            t = _node_text(arg, source_bytes).rstrip(";").strip()
            if t:
                targets.append(t)
            return targets
        raw = _node_text(node, source_bytes).rstrip(";").strip()
        for prefix in ("pub use ", "use "):
            if raw.startswith(prefix):
                raw = raw[len(prefix) :].strip()
                break
        if raw:
            targets.append(raw)
        return targets

    if ntype in {"import_declaration", "import_header"}:
        # In Go, import_declaration wraps import_spec children which are handled directly.
        if language == "go" and _children(node):
            return []
        raw = _node_text(node, source_bytes).rstrip(";").strip()
        if raw.startswith("import "):
            raw = raw[7:].strip()
        if raw.startswith("static "):
            raw = raw[7:].strip()
        raw = _strip_quotes(raw)
        if raw:
            targets.append(raw)
        return targets

    if ntype == "preproc_include":
        path_node = _child_field(node, "path")
        if path_node is not None:
            t = _strip_quotes(_node_text(path_node, source_bytes))
            if t:
                targets.append(t)
            return targets
        for ch in _children(node):
            if getattr(ch, "type", "") in {"string_literal", "system_lib_string"}:
                t = _strip_quotes(_node_text(ch, source_bytes))
                if t:
                    targets.append(t)
                return targets
        return targets

    if ntype == "using_directive":
        raw = _node_text(node, source_bytes).rstrip(";").strip()
        for prefix in ("global using ", "using static ", "using "):
            if raw.startswith(prefix):
                raw = raw[len(prefix) :].strip()
                break
        if raw:
            targets.append(raw)
        return targets

    return targets


def _extract_callee_name(node: Any, source_bytes: bytes) -> str:
    ntype = getattr(node, "type", "")

    if ntype == "method_invocation":
        name_node = _child_field(node, "name")
        obj_node = _child_field(node, "object")
        name_txt = _node_text(name_node, source_bytes)
        obj_txt = _node_text(obj_node, source_bytes)
        if obj_txt and name_txt:
            return f"{obj_txt}.{name_txt}"
        if name_txt:
            return name_txt

    if ntype == "new_expression":
        ctor = _child_field(node, "constructor")
        if ctor is not None:
            return _node_text(ctor, source_bytes)

    for field_name in ("function", "method", "name"):
        fn_node = _child_field(node, field_name)
        if fn_node is not None:
            txt = _node_text(fn_node, source_bytes)
            if txt:
                return txt

    children = _children(node)
    if children:
        first_txt = _node_text(children[0], source_bytes)
        if first_txt and first_txt not in {"(", ")", ".", ","}:
            return first_txt
    return ""


def extract_from_tree(
    root_node: Any,
    language: str,
    source_bytes: bytes,
    relpath: str,
) -> ParsedFile:
    """Walk a Tree-sitter CST/AST root node and extract symbols, imports, and calls.

    Works on real ``tree_sitter.Node`` objects as well as duck-typed mocks
    exposing ``.type``, ``.start_point``, ``.start_byte``, ``.end_byte``,
    ``.children``, and ``.child_by_field_name(name)``.
    """
    symbols: list[SymbolDef] = []
    imports: list[ImportRef] = []
    calls: list[CallRef] = []

    def _walk(node: Any, current_caller: str | None) -> None:
        if node is None:
            return
        ntype = getattr(node, "type", "")
        line_no = _node_line(node)
        next_caller = current_caller

        # 1. Function / method / constructor definitions
        if ntype in _FUNCTION_NODE_TYPES:
            name = _extract_symbol_name(node, language, source_bytes)
            kind = _FUNCTION_NODE_TYPES[ntype]
            if name:
                symbols.append(SymbolDef(name=name, kind=kind, line_no=line_no))
                next_caller = name

        # 2. Go type_spec: `type Foo struct{}` / `type Bar interface{}`
        elif ntype == "type_spec" and language == "go":
            name = _extract_symbol_name(node, language, source_bytes)
            if name:
                type_node = _child_field(node, "type")
                ttype = getattr(type_node, "type", "") if type_node is not None else ""
                if ttype == "struct_type":
                    kind = "struct"
                elif ttype == "interface_type":
                    kind = "interface"
                else:
                    kind = "type"
                symbols.append(SymbolDef(name=name, kind=kind, line_no=line_no))

        # 3. Class / struct / interface / trait / enum / module definitions
        elif ntype in _TYPE_NODE_TYPES:
            # Rust `mod foo;` (no declaration_list body) is an import reference, not a module def
            if ntype == "mod_item" and language == "rust" and _child_field(node, "body") is None:
                name = _extract_symbol_name(node, language, source_bytes)
                if name:
                    imports.append(ImportRef(target=name, line_no=line_no))
            else:
                name = _extract_symbol_name(node, language, source_bytes)
                if name:
                    symbols.append(SymbolDef(name=name, kind=_TYPE_NODE_TYPES[ntype], line_no=line_no))

        # 4. Import / use / include / using statements
        elif ntype in {
            "import_statement",
            "import_from_statement",
            "export_statement",
            "import_spec",
            "import_declaration",
            "import_header",
            "use_declaration",
            "preproc_include",
            "using_directive",
        }:
            for target in _extract_import_targets(node, language, source_bytes):
                imports.append(ImportRef(target=target, line_no=line_no))

        # 5. Call expressions
        if ntype in _CALL_NODE_TYPES:
            callee = _extract_callee_name(node, source_bytes)
            if callee:
                calls.append(CallRef(caller=current_caller, callee=callee, line_no=line_no))
                # Ruby `require 'foo'` / `require_relative 'bar'`
                if language == "ruby" and callee in {"require", "require_relative"}:
                    args = _child_field(node, "arguments")
                    for arg_child in _children(args):
                        if getattr(arg_child, "type", "") in {"string", "string_content"}:
                            target = _strip_quotes(_node_text(arg_child, source_bytes))
                            if target:
                                imports.append(ImportRef(target=target, line_no=line_no))
                                break

        for child in _children(node):
            _walk(child, next_caller)

    _walk(root_node, None)
    return ParsedFile(
        relpath=relpath,
        language=language,
        symbols=symbols,
        imports=imports,
        calls=calls,
        parser="tree-sitter",
    )


def parse_file_ast(relpath: str, content: str) -> ParsedFile | None:
    """Parse ``content`` using Tree-sitter if available, else return ``None``."""
    language = detect_language(relpath)
    if language is None:
        return None
    ts_mod, pack_mod = _try_import_backends()
    if ts_mod is None or pack_mod is None:
        return None
    try:
        get_parser = getattr(pack_mod, "get_parser", None)
        if not callable(get_parser):
            return None
        parser = get_parser(language)
        if parser is None:
            return None
        source_bytes = content.encode("utf-8", errors="replace")
        tree = parser.parse(source_bytes)
        if tree is None or getattr(tree, "root_node", None) is None:
            return None
        return extract_from_tree(tree.root_node, language, source_bytes, relpath)
    except Exception:
        return None
