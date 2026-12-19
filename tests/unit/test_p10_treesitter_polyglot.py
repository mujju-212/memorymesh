"""P10 Track 2 unit tests: optional Tree-sitter AST parser and line-aware polyglot extraction."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from memorymesh.codegraph import polyglot, treesitter_parser as ts
from memorymesh.codegraph.treesitter_parser import (
    CallRef,
    ImportRef,
    ParsedFile,
    SymbolDef,
    detect_language,
    extract_from_tree,
    is_treesitter_available,
    parse_file_ast,
    supported_languages,
)


@dataclass
class _MockNode:
    """Minimal duck-typed Tree-sitter Node for unit testing extract_from_tree."""

    type: str
    start_point: tuple[int, int]
    start_byte: int
    end_byte: int
    children: list[_MockNode] = field(default_factory=list)
    fields: dict[str, _MockNode] = field(default_factory=dict)

    def child_by_field_name(self, name: str) -> _MockNode | None:
        return self.fields.get(name)


def _node_for(src: bytes, ntype: str, snippet: str, *, occurrence: int = 0, children=None, fields=None) -> _MockNode:
    """Build a _MockNode positioned at the exact byte offset and 0-based line of `snippet`."""
    idx = -1
    start = 0
    for _ in range(occurrence + 1):
        idx = src.find(snippet.encode("utf-8"), start)
        assert idx != -1, f"Snippet not found in source: {snippet!r}"
        start = idx + 1
    line = src.count(b"\n", 0, idx)
    col = idx - (src.rfind(b"\n", 0, idx) + 1)
    return _MockNode(
        type=ntype,
        start_point=(line, col),
        start_byte=idx,
        end_byte=idx + len(snippet.encode("utf-8")),
        children=list(children or ()),
        fields=dict(fields or {}),
    )


def test_supported_languages_covers_all_16_required() -> None:
    langs = set(supported_languages())
    expected = {
        "python",
        "typescript",
        "tsx",
        "javascript",
        "jsx",
        "go",
        "rust",
        "java",
        "c",
        "cpp",
        "c_sharp",
        "ruby",
        "php",
        "kotlin",
        "swift",
        "bash",
    }
    assert len(langs) >= 16
    assert expected.issubset(langs)


@pytest.mark.parametrize(
    ("path", "expected_lang"),
    [
        ("src/app.py", "python"),
        ("web/index.ts", "typescript"),
        ("web/view.tsx", "tsx"),
        ("web/main.js", "javascript"),
        ("web/mod.mjs", "javascript"),
        ("web/mod.cjs", "javascript"),
        ("web/comp.jsx", "jsx"),
        ("cmd/server.go", "go"),
        ("src/lib.rs", "rust"),
        ("src/Main.java", "java"),
        ("src/core.c", "c"),
        ("include/core.h", "c"),
        ("src/engine.cpp", "cpp"),
        ("src/engine.cc", "cpp"),
        ("src/engine.cxx", "cpp"),
        ("include/engine.hpp", "cpp"),
        ("src/Program.cs", "c_sharp"),
        ("app/server.rb", "ruby"),
        ("app/index.php", "php"),
        ("src/App.kt", "kotlin"),
        ("build.gradle.kts", "kotlin"),
        ("Sources/App.swift", "swift"),
        ("scripts/deploy.sh", "bash"),
        ("README.md", None),
        ("data/config.yaml", None),
    ],
)
def test_detect_language_mappings(path: str, expected_lang: str | None) -> None:
    assert detect_language(path) == expected_lang


def test_graceful_degradation_when_treesitter_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ts, "_try_import_backends", lambda: (None, None))
    assert is_treesitter_available() is False
    assert parse_file_ast("app.py", "def f(): pass\n") is None
    assert parse_file_ast("unknown.xyz", "hello") is None


def test_extract_from_tree_python() -> None:
    src = (
        "import os\n"
        "from pathlib import Path\n"
        "\n"
        "class Worker:\n"
        "    def run(self):\n"
        "        helper(1)\n"
        "        os.getpid()\n"
    ).encode("utf-8")

    os_node = _node_for(src, "dotted_name", "os")
    imp_os = _node_for(src, "import_statement", "import os", children=[os_node])

    mod_node = _node_for(src, "dotted_name", "pathlib")
    imp_from = _node_for(src, "import_from_statement", "from pathlib import Path", fields={"module_name": mod_node})

    callee_helper = _node_for(src, "identifier", "helper")
    call_helper = _node_for(src, "call", "helper(1)", fields={"function": callee_helper})

    callee_getpid = _node_for(src, "attribute", "os.getpid")
    call_getpid = _node_for(src, "call", "os.getpid()", fields={"function": callee_getpid})

    fn_name = _node_for(src, "identifier", "run")
    fn_def = _node_for(
        src,
        "function_definition",
        "def run(self):\n        helper(1)\n        os.getpid()",
        fields={"name": fn_name},
        children=[call_helper, call_getpid],
    )

    cls_name = _node_for(src, "identifier", "Worker")
    cls_def = _node_for(
        src,
        "class_definition",
        "class Worker:\n    def run(self):\n        helper(1)\n        os.getpid()",
        fields={"name": cls_name},
        children=[fn_def],
    )

    root = _MockNode("module", (0, 0), 0, len(src), children=[imp_os, imp_from, cls_def])
    parsed = extract_from_tree(root, "python", src, "worker.py")

    assert parsed.parser == "tree-sitter"
    assert parsed.language == "python"
    assert parsed.imports == [
        ImportRef(target="os", line_no=1),
        ImportRef(target="pathlib", line_no=2),
    ]
    assert parsed.symbols == [
        SymbolDef(name="Worker", kind="class", line_no=4),
        SymbolDef(name="run", kind="function", line_no=5),
    ]
    assert parsed.calls == [
        CallRef(caller="run", callee="helper", line_no=6),
        CallRef(caller="run", callee="os.getpid", line_no=7),
    ]


def test_extract_from_tree_typescript() -> None:
    src = (
        "import { api } from './api';\n"
        "export interface User { id: string; }\n"
        "export function loadUser(id: string) {\n"
        "  return api.fetch(id);\n"
        "}\n"
    ).encode("utf-8")

    imp_src = _node_for(src, "string", "'./api'")
    imp_node = _node_for(src, "import_statement", "import { api } from './api';", fields={"source": imp_src})

    iface_name = _node_for(src, "type_identifier", "User")
    iface_node = _node_for(src, "interface_declaration", "interface User { id: string; }", fields={"name": iface_name})

    call_fn = _node_for(src, "member_expression", "api.fetch")
    call_node = _node_for(src, "call_expression", "api.fetch(id)", fields={"function": call_fn})

    fn_name = _node_for(src, "identifier", "loadUser")
    fn_node = _node_for(
        src,
        "function_declaration",
        "function loadUser(id: string) {\n  return api.fetch(id);\n}",
        fields={"name": fn_name},
        children=[call_node],
    )

    root = _MockNode("program", (0, 0), 0, len(src), children=[imp_node, iface_node, fn_node])
    parsed = extract_from_tree(root, "typescript", src, "src/user.ts")

    assert parsed.imports == [ImportRef(target="./api", line_no=1)]
    assert parsed.symbols == [
        SymbolDef(name="User", kind="interface", line_no=2),
        SymbolDef(name="loadUser", kind="function", line_no=3),
    ]
    assert parsed.calls == [CallRef(caller="loadUser", callee="api.fetch", line_no=4)]


def test_extract_from_tree_go() -> None:
    src = (
        "package main\n"
        "\n"
        "import (\n"
        '  "fmt"\n'
        ")\n"
        "\n"
        "type Server struct{}\n"
        "func Start() {\n"
        '  fmt.Println("ok")\n'
        "}\n"
    ).encode("utf-8")

    imp_path = _node_for(src, "interpreted_string_literal", '"fmt"')
    imp_spec = _node_for(src, "import_spec", '"fmt"', fields={"path": imp_path})
    imp_decl = _node_for(src, "import_declaration", 'import (\n  "fmt"\n)', children=[imp_spec])

    struct_type = _node_for(src, "struct_type", "struct{}")
    type_name = _node_for(src, "type_identifier", "Server")
    type_spec = _node_for(
        src,
        "type_spec",
        "Server struct{}",
        fields={"name": type_name, "type": struct_type},
    )

    callee = _node_for(src, "selector_expression", "fmt.Println")
    call_node = _node_for(src, "call_expression", 'fmt.Println("ok")', fields={"function": callee})

    fn_name = _node_for(src, "identifier", "Start")
    fn_node = _node_for(
        src,
        "function_declaration",
        'func Start() {\n  fmt.Println("ok")\n}',
        fields={"name": fn_name},
        children=[call_node],
    )

    root = _MockNode("source_file", (0, 0), 0, len(src), children=[imp_decl, type_spec, fn_node])
    parsed = extract_from_tree(root, "go", src, "main.go")

    assert parsed.imports == [ImportRef(target="fmt", line_no=4)]
    assert parsed.symbols == [
        SymbolDef(name="Server", kind="struct", line_no=7),
        SymbolDef(name="Start", kind="function", line_no=8),
    ]
    assert parsed.calls == [CallRef(caller="Start", callee="fmt.Println", line_no=9)]


def test_extract_from_tree_rust() -> None:
    src = (
        "mod utils;\n"
        "use crate::config::Settings;\n"
        "\n"
        "pub struct Engine {}\n"
        "pub trait Runner {}\n"
        "pub fn execute() {\n"
        "    boot();\n"
        "}\n"
    ).encode("utf-8")

    mod_name = _node_for(src, "identifier", "utils")
    mod_node = _node_for(src, "mod_item", "mod utils;", fields={"name": mod_name})

    use_arg = _node_for(src, "scoped_identifier", "crate::config::Settings")
    use_node = _node_for(src, "use_declaration", "use crate::config::Settings;", fields={"argument": use_arg})

    st_name = _node_for(src, "type_identifier", "Engine")
    st_node = _node_for(src, "struct_item", "pub struct Engine {}", fields={"name": st_name})

    tr_name = _node_for(src, "type_identifier", "Runner")
    tr_node = _node_for(src, "trait_item", "pub trait Runner {}", fields={"name": tr_name})

    callee = _node_for(src, "identifier", "boot")
    call_node = _node_for(src, "call_expression", "boot()", fields={"function": callee})

    fn_name = _node_for(src, "identifier", "execute")
    fn_node = _node_for(
        src,
        "function_item",
        "pub fn execute() {\n    boot();\n}",
        fields={"name": fn_name},
        children=[call_node],
    )

    root = _MockNode("source_file", (0, 0), 0, len(src), children=[mod_node, use_node, st_node, tr_node, fn_node])
    parsed = extract_from_tree(root, "rust", src, "src/lib.rs")

    assert parsed.imports == [
        ImportRef(target="utils", line_no=1),
        ImportRef(target="crate::config::Settings", line_no=2),
    ]
    assert parsed.symbols == [
        SymbolDef(name="Engine", kind="struct", line_no=4),
        SymbolDef(name="Runner", kind="trait", line_no=5),
        SymbolDef(name="execute", kind="function", line_no=6),
    ]
    assert parsed.calls == [CallRef(caller="execute", callee="boot", line_no=7)]


def test_extract_from_tree_java() -> None:
    src = (
        "import java.util.List;\n"
        "\n"
        "public class Service {\n"
        "    public void process() {\n"
        "        repo.save();\n"
        "    }\n"
        "}\n"
    ).encode("utf-8")

    imp_node = _node_for(src, "import_declaration", "import java.util.List;")

    obj_node = _node_for(src, "identifier", "repo")
    mname_node = _node_for(src, "identifier", "save")
    call_node = _node_for(src, "method_invocation", "repo.save()", fields={"object": obj_node, "name": mname_node})

    meth_name = _node_for(src, "identifier", "process")
    meth_node = _node_for(
        src,
        "method_declaration",
        "public void process() {\n        repo.save();\n    }",
        fields={"name": meth_name},
        children=[call_node],
    )

    cls_name = _node_for(src, "identifier", "Service")
    cls_node = _node_for(
        src,
        "class_declaration",
        "public class Service {\n    public void process() {\n        repo.save();\n    }\n}",
        fields={"name": cls_name},
        children=[meth_node],
    )

    root = _MockNode("program", (0, 0), 0, len(src), children=[imp_node, cls_node])
    parsed = extract_from_tree(root, "java", src, "src/Service.java")

    assert parsed.imports == [ImportRef(target="java.util.List", line_no=1)]
    assert parsed.symbols == [
        SymbolDef(name="Service", kind="class", line_no=3),
        SymbolDef(name="process", kind="method", line_no=4),
    ]
    assert parsed.calls == [CallRef(caller="process", callee="repo.save", line_no=5)]


def test_extract_js_imports_with_lines() -> None:
    content = (
        "// comment\n"
        "import { foo } from './foo';\n"
        "const x = 1;\n"
        "export { bar } from './bar';\n"
        "const z = require('./baz');\n"
        "const dyn = import('./lazy');\n"
    )
    assert polyglot.extract_js_imports_with_lines(content) == [
        ("./foo", 2),
        ("./bar", 4),
        ("./baz", 5),
        ("./lazy", 6),
    ]


def test_extract_go_imports_with_lines() -> None:
    content = (
        "package main\n"
        "\n"
        'import "os"\n'
        "\n"
        "import (\n"
        '    "fmt"\n'
        '    // "ignored/comment"\n'
        '    db "example.com/pkg/db"\n'
        ")\n"
    )
    assert polyglot.extract_go_imports_with_lines(content) == [
        ("os", 3),
        ("fmt", 6),
        ("example.com/pkg/db", 8),
    ]


def test_extract_rust_targets_with_lines() -> None:
    rel_set = {
        "src/lib.rs",
        "src/utils.rs",
        "src/config.rs",
        "src/common/mod.rs",
    }
    content = (
        "// header\n"
        "mod utils;\n"
        "\n"
        "use crate::config::Settings;\n"
        "use crate::common::Logger;\n"
    )
    assert polyglot.extract_rust_targets_with_lines("src/lib.rs", content, rel_set) == [
        ("src/utils.rs", 2),
        ("src/config.rs", 4),
        ("src/common/mod.rs", 5),
    ]


def test_parse_polyglot_file_regex_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ts, "_try_import_backends", lambda: (None, None))

    # TypeScript
    ts_src = (
        "import { helper } from './helper';\n"
        "export interface Profile { id: string }\n"
        "export async function fetchProfile() {}\n"
    )
    ts_res = polyglot.parse_polyglot_file("src/profile.ts", ts_src)
    assert ts_res.parser == "regex"
    assert ts_res.language == "typescript"
    assert ImportRef("./helper", 1) in ts_res.imports
    assert SymbolDef("Profile", "interface", 2) in ts_res.symbols
    assert SymbolDef("fetchProfile", "function", 3) in ts_res.symbols

    # Go
    go_src = (
        "package server\n"
        "import (\n"
        '    "net/http"\n'
        ")\n"
        "type Server struct{}\n"
        "func (s *Server) Serve() {}\n"
    )
    go_res = polyglot.parse_polyglot_file("pkg/server.go", go_src)
    assert go_res.parser == "regex"
    assert ImportRef("net/http", 3) in go_res.imports
    assert SymbolDef("Server", "struct", 5) in go_res.symbols
    assert SymbolDef("Serve", "method", 6) in go_res.symbols

    # Rust
    rs_src = (
        "mod auth;\n"
        "use crate::db::Pool;\n"
        "pub struct App {}\n"
        "pub async fn start() {}\n"
    )
    rs_res = polyglot.parse_polyglot_file("src/main.rs", rs_src)
    assert rs_res.parser == "regex"
    assert ImportRef("auth", 1) in rs_res.imports
    assert ImportRef("crate::db::Pool", 2) in rs_res.imports
    assert SymbolDef("App", "struct", 3) in rs_res.symbols
    assert SymbolDef("start", "function", 4) in rs_res.symbols

    # Java
    java_src = (
        "import java.io.File;\n"
        "public class Reader {\n"
        "    public String read() { return \"\"; }\n"
        "}\n"
    )
    java_res = polyglot.parse_polyglot_file("src/Reader.java", java_src)
    assert java_res.parser == "regex"
    assert ImportRef("java.io.File", 1) in java_res.imports
    assert SymbolDef("Reader", "class", 2) in java_res.symbols
    assert SymbolDef("read", "method", 3) in java_res.symbols

    # C++
    cpp_src = (
        "#include <vector>\n"
        "class Matrix {\n"
        "};\n"
        "int compute(int x) {\n"
        "    return x;\n"
        "}\n"
    )
    cpp_res = polyglot.parse_polyglot_file("src/matrix.cpp", cpp_src)
    assert cpp_res.parser == "regex"
    assert ImportRef("vector", 1) in cpp_res.imports
    assert SymbolDef("Matrix", "class", 2) in cpp_res.symbols
    assert SymbolDef("compute", "function", 4) in cpp_res.symbols

    # Ruby
    rb_src = (
        "require 'json'\n"
        "class Parser\n"
        "  def parse(data)\n"
        "  end\n"
        "end\n"
    )
    rb_res = polyglot.parse_polyglot_file("lib/parser.rb", rb_src)
    assert rb_res.parser == "regex"
    assert ImportRef("json", 1) in rb_res.imports
    assert SymbolDef("Parser", "class", 2) in rb_res.symbols
    assert SymbolDef("parse", "method", 3) in rb_res.symbols


def test_parse_polyglot_file_prefers_treesitter_when_available(monkeypatch: pytest.MonkeyPatch) -> None:
    sentinel = ParsedFile(
        relpath="src/app.py",
        language="python",
        symbols=[SymbolDef("sentinel_fn", "function", 1)],
        imports=[],
        calls=[],
        parser="tree-sitter",
    )
    monkeypatch.setattr(ts, "parse_file_ast", lambda relpath, content: sentinel)
    assert polyglot.parse_polyglot_file("src/app.py", "def other(): pass") is sentinel
