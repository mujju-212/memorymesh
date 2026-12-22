"""P15 unit tests for CodeGraph incremental config tracking, Rust nested tests,
cross-repo impact scoping, regex symbol-kind parity, and verify-diff fixes."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

from memorymesh.cli_verify_diff import (
    _extract_forbidden_tokens,
    _is_comment_line,
    register_verify_diff_command,
    verify_diff,
)
from memorymesh.codegraph.polyglot import (
    extract_rust_targets,
    extract_rust_targets_with_lines,
)
from memorymesh.codegraph.store import CodeGraphStore, _index_polyglot_files
from memorymesh.core.engine import MemoryMesh


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _edge_snapshot(db_path: Path, project_id: str) -> tuple[int, str]:
    with sqlite3.connect(str(db_path)) as conn:
        rows = conn.execute(
            "SELECT src, dst, kind, COALESCE(source_file, '') "
            "FROM ws_code_edges WHERE project_id=? "
            "ORDER BY src, dst, kind, source_file",
            (project_id,),
        ).fetchall()
    payload = json.dumps(rows, separators=(",", ":"))
    return len(rows), hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 1. Incremental CodeGraph rebuild tracks tsconfig.json, jsconfig.json, go.mod
# ---------------------------------------------------------------------------

def test_incremental_rebuild_tracks_tsconfig_modify_and_delete(tmp_path: Path) -> None:
    repo = tmp_path / "ts-app"
    _write(
        repo / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@app/*": ["src/v1/*"]}}}),
    )
    _write(repo / "src" / "v1" / "util.ts", "export function helper() { return 1; }\n")
    _write(repo / "src" / "v2" / "util.ts", "export function helper() { return 2; }\n")
    _write(repo / "src" / "main.ts", "import { helper } from '@app/util';\nexport const x = helper();\n")

    db_inc = tmp_path / "inc.db"
    db_full = tmp_path / "full.db"
    cg_inc = CodeGraphStore(db_inc)
    cg_full = CodeGraphStore(db_full)

    cg_inc.build_project("ts-app", repo, full_rebuild=True)

    # Modify tsconfig.json to point @app/* to src/v2/*
    _write(
        repo / "tsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@app/*": ["src/v2/*"]}}}),
    )
    cg_inc.build_project("ts-app", repo, full_rebuild=False)
    cg_full.build_project("ts-app", repo, full_rebuild=True)

    inc_cnt, inc_hash = _edge_snapshot(db_inc, "ts-app")
    full_cnt, full_hash = _edge_snapshot(db_full, "ts-app")
    assert inc_cnt == full_cnt
    assert inc_hash == full_hash
    assert cg_inc.impact("ts-app", "src/v2/util.ts").direct_importers == ("src/main.ts",)
    assert cg_inc.impact("ts-app", "src/v1/util.ts").direct_importers == ()

    # Delete tsconfig.json and verify incremental rebuild drops alias import edge
    (repo / "tsconfig.json").unlink()
    cg_inc.build_project("ts-app", repo, full_rebuild=False)
    cg_full.build_project("ts-app", repo, full_rebuild=True)

    inc_cnt2, inc_hash2 = _edge_snapshot(db_inc, "ts-app")
    full_cnt2, full_hash2 = _edge_snapshot(db_full, "ts-app")
    assert inc_cnt2 == full_cnt2
    assert inc_hash2 == full_hash2
    assert cg_inc.impact("ts-app", "src/v2/util.ts").direct_importers == ()


def test_incremental_rebuild_tracks_jsconfig_and_go_mod(tmp_path: Path) -> None:
    # jsconfig.json
    js_repo = tmp_path / "js-app"
    _write(
        js_repo / "jsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@lib/*": ["lib/a/*"]}}}),
    )
    _write(js_repo / "lib" / "a" / "fmt.js", "export function f() { return 1; }\n")
    _write(js_repo / "lib" / "b" / "fmt.js", "export function f() { return 2; }\n")
    _write(js_repo / "index.js", "import { f } from '@lib/fmt';\nf();\n")

    cg_js = CodeGraphStore(tmp_path / "js.db")
    cg_js.build_project("js-app", js_repo, full_rebuild=True)
    assert cg_js.impact("js-app", "lib/a/fmt.js").direct_importers == ("index.js",)

    _write(
        js_repo / "jsconfig.json",
        json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@lib/*": ["lib/b/*"]}}}),
    )
    cg_js.build_project("js-app", js_repo, full_rebuild=False)
    assert cg_js.impact("js-app", "lib/b/fmt.js").direct_importers == ("index.js",)
    assert cg_js.impact("js-app", "lib/a/fmt.js").direct_importers == ()

    # go.mod
    go_repo = tmp_path / "go-app"
    _write(go_repo / "go.mod", "module example.com/old\n\ngo 1.22\n")
    _write(go_repo / "pkg" / "pkg.go", "package pkg\nfunc Ping() {}\n")
    _write(go_repo / "main.go", 'package main\nimport "example.com/new/pkg"\nfunc main() { pkg.Ping() }\n')

    cg_go = CodeGraphStore(tmp_path / "go.db")
    cg_go.build_project("go-app", go_repo, full_rebuild=True)
    assert cg_go.impact("go-app", "pkg/pkg.go").direct_importers == ()

    _write(go_repo / "go.mod", "module example.com/new\n\ngo 1.22\n")
    cg_go.build_project("go-app", go_repo, full_rebuild=False)
    assert cg_go.impact("go-app", "pkg/pkg.go").direct_importers == ("main.go",)


# ---------------------------------------------------------------------------
# 2. verify-diff: leading-slash routes, SQL/HTML comments, suppression, --json
# ---------------------------------------------------------------------------

def test_verify_diff_extracts_leading_slash_deprecated_route(tmp_path: Path) -> None:
    tokens = _extract_forbidden_tokens("Deprecated /api/v1/legacy endpoint must not be called")
    assert "/api/v1/legacy" in tokens

    mm = MemoryMesh(db_path=str(tmp_path / "mm.db"))
    try:
        mm.remember(
            subject="demo",
            predicate="constraint",
            value="Deprecated /api/v1/legacy endpoint must not be called",
            quote="API review: Deprecated /api/v1/legacy endpoint must not be called",
            source_id="api-review-1",
            agent_id="admin@local",
        )
        diff = (
            "diff --git a/src/client.py b/src/client.py\n"
            "+++ b/src/client.py\n"
            "@@ -1,1 +1,2 @@\n"
            " def fetch():\n"
            "+    return requests.get('/api/v1/legacy')\n"
        )
        res = verify_diff(tmp_path, mm, diff_text=diff, project_id="demo")
        assert not res["ok"]
        assert any(
            v["kind"] == "NEGATIVE_RULE_VIOLATION" and v["token"] == "/api/v1/legacy"
            for v in res["violations"]
        )
    finally:
        mm.close()


def test_is_comment_line_recognizes_sql_and_html_comments() -> None:
    assert _is_comment_line("-- SQL comment")
    assert _is_comment_line("   -- indented SQL comment")
    assert _is_comment_line("<!-- HTML comment -->")
    assert _is_comment_line("  <!-- indented HTML comment -->")
    assert not _is_comment_line("SELECT * FROM users;")


def test_verify_diff_suppresses_prohibited_rule_warning_in_comments_and_docs(tmp_path: Path) -> None:
    mm = MemoryMesh(db_path=str(tmp_path / "mm.db"))
    try:
        fake_draft = {
            "contradictions": [
                {
                    "kind": "DRAFT_PROHIBITED_RULE_VIOLATION",
                    "sentence": "-- do not use legacy_fn in sql",
                    "active_fact_id": "f1",
                },
                {
                    "kind": "DRAFT_NEGATION_CLASH",
                    "sentence": "<!-- avoid legacy_fn -->",
                    "active_fact_id": "f2",
                },
                {
                    "kind": "DRAFT_PROHIBITED_RULE_VIOLATION",
                    "sentence": "never use legacy_fn in docs",
                    "active_fact_id": "f3",
                },
                {
                    "kind": "DRAFT_PROHIBITED_RULE_VIOLATION",
                    "sentence": "call_legacy_fn()",
                    "active_fact_id": "f4",
                },
            ]
        }
        diff = (
            "diff --git a/db/schema.sql b/db/schema.sql\n"
            "+++ b/db/schema.sql\n"
            "@@ -1,0 +1,2 @@\n"
            "+-- do not use legacy_fn in sql\n"
            "+<!-- avoid legacy_fn -->\n"
            "diff --git a/README.md b/README.md\n"
            "+++ b/README.md\n"
            "@@ -1,0 +1,1 @@\n"
            "+never use legacy_fn in docs\n"
            "diff --git a/src/app.py b/src/app.py\n"
            "+++ b/src/app.py\n"
            "@@ -1,0 +1,1 @@\n"
            "+call_legacy_fn()\n"
        )
        with patch.object(mm, "verify_draft", return_value=fake_draft):
            res = verify_diff(tmp_path, mm, diff_text=diff, project_id="demo")
        assert [w["fact_id"] for w in res["warnings"]] == ["f4"]
    finally:
        mm.close()


def test_verify_diff_cli_supports_json_flag_alias() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")
    register_verify_diff_command(sub)

    args_default = parser.parse_args(["verify-diff"])
    assert args_default.format == "text"

    args_json = parser.parse_args(["verify-diff", "--json"])
    assert args_json.format == "json"

    args_fmt = parser.parse_args(["verify-diff", "--format", "markdown"])
    assert args_fmt.format == "markdown"


# ---------------------------------------------------------------------------
# 3. Rust nested integration tests, cross-repo scoping, regex kind parity
# ---------------------------------------------------------------------------

def test_rust_nested_integration_test_resolves_crate_src(tmp_path: Path) -> None:
    rel_set = {
        "services/engine_rs/Cargo.toml",
        "services/engine_rs/src/lib.rs",
        "services/engine_rs/src/router.rs",
        "services/engine_rs/tests/integration.rs",
    }
    test_src = "use crate::router::dispatch;\n#[test]\nfn runs() { dispatch(); }\n"
    assert extract_rust_targets("services/engine_rs/tests/integration.rs", test_src, rel_set) == [
        "services/engine_rs/src/router.rs"
    ]
    assert extract_rust_targets_with_lines("services/engine_rs/tests/integration.rs", test_src, rel_set) == [
        ("services/engine_rs/src/router.rs", 1)
    ]

    repo = tmp_path / "mono"
    _write(repo / "services" / "engine_rs" / "Cargo.toml", '[package]\nname = "engine_rs"\n')
    _write(repo / "services" / "engine_rs" / "src" / "lib.rs", "pub mod router;\n")
    _write(repo / "services" / "engine_rs" / "src" / "router.rs", "pub fn dispatch() {}\n")
    _write(repo / "services" / "engine_rs" / "tests" / "integration.rs", test_src)

    cg = CodeGraphStore(tmp_path / "rust.db")
    cg.build_project("mono", repo, full_rebuild=True)
    rep = cg.impact("mono", "services/engine_rs/src/router.rs")
    assert "services/engine_rs/tests/integration.rs" in rep.related_tests


def test_cross_repo_impact_excludes_unrelated_non_code_files(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo-a"
    repo_b = tmp_path / "repo-b"
    _write(repo_a / "src" / "auth.py", "def verify():\n    return True\n")
    _write(repo_a / "README.md", "# Auth\n")
    _write(repo_a / "db" / "schema.sql", "CREATE TABLE users (id INT);\n")
    _write(repo_b / "src" / "app.py", "def run():\n    return True\n")

    cg = CodeGraphStore(tmp_path / "xrepo.db")
    cg.build_project("repo-a", repo_a, full_rebuild=True)
    cg.build_project("repo-b", repo_b, full_rebuild=True)
    cg.add_cross_repo_edge("repo-b", "project:repo-b", "repo-a", "project:repo-a", "depends_on", "manifest")
    cg.add_cross_repo_edge("repo-b", "file:src/app.py", "repo-a", "file:db/schema.sql", "queries", "explicit")

    assert len(cg.impact("repo-a", "src/auth.py").cross_repo_dependents) == 1
    assert cg.impact("repo-a", "README.md").cross_repo_dependents == []
    schema_deps = cg.impact("repo-a", "db/schema.sql").cross_repo_dependents
    assert len(schema_deps) == 1
    assert schema_deps[0]["target_node"] == "file:db/schema.sql"


def test_regex_fallback_preserves_symbol_kinds(tmp_path: Path) -> None:
    _write(
        tmp_path / "svc.go",
        "package svc\ntype Server struct{}\ntype Handler interface{}\nfunc New() {}\nfunc (s *Server) Start() {}\n",
    )
    _write(
        tmp_path / "engine.rs",
        "pub struct Engine {}\npub enum Mode { Fast }\npub trait Runner {}\npub fn boot() {}\n",
    )
    _write(
        tmp_path / "types.ts",
        "export interface Config {}\nexport enum Role { Admin }\nexport class App {\n  start() {}\n}\n",
    )
    _write(
        tmp_path / "Api.java",
        "public interface Service {}\npublic enum Status { OK }\npublic class Api {\n  public void serve() {}\n}\n",
    )
    rels = ["svc.go", "engine.rs", "types.ts", "Api.java"]
    with patch("builtins.__import__", side_effect=lambda name, *a, **kw: (_ for _ in ()).throw(ImportError()) if name.endswith("treesitter_parser") else __import__(name, *a, **kw)):
        nodes, _ = _index_polyglot_files("p", tmp_path, rels)

    kinds = {(n.path, n.name): n.kind for n in nodes if n.kind != "file"}
    assert kinds[("svc.go", "Server")] == "struct"
    assert kinds[("svc.go", "Handler")] == "interface"
    assert kinds[("svc.go", "New")] == "function"
    assert kinds[("svc.go", "Start")] == "method"
    assert kinds[("engine.rs", "Engine")] == "struct"
    assert kinds[("engine.rs", "Mode")] == "enum"
    assert kinds[("engine.rs", "Runner")] == "trait"
    assert kinds[("engine.rs", "boot")] == "function"
    assert kinds[("types.ts", "Config")] == "interface"
    assert kinds[("types.ts", "Role")] == "enum"
    assert kinds[("types.ts", "App")] == "class"
    assert kinds[("types.ts", "start")] == "method"
    assert kinds[("Api.java", "Service")] == "interface"
    assert kinds[("Api.java", "Status")] == "enum"
    assert kinds[("Api.java", "Api")] == "class"
    assert kinds[("Api.java", "serve")] == "method"
