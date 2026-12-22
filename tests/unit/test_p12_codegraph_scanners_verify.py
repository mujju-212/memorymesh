"""Unit tests for Track B (P12): CodeGraph, Tree-sitter bridge, scrubbing, PR ingest, verify-diff, and scanners."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from memorymesh.capture.pr_ingest import ingest_pr_records
from memorymesh.capture.scrub import scrub_secrets
from memorymesh.cli_verify_diff import _extract_forbidden_tokens, verify_diff
from memorymesh.codegraph.polyglot import parse_polyglot_file
from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import Role, SourceClass
from memorymesh.scan.model import ScanCtx
from memorymesh.scan.runner import _SECRET_RE
from memorymesh.scan.scanners import _is_pyproject
from memorymesh.scan.scanners.cargo_toml import is_cargo_toml
from memorymesh.scan.scanners.docker import is_compose, is_dockerfile, scan_dockerfile
from memorymesh.scan.scanners.env_example import is_env_example
from memorymesh.scan.scanners.go_mod import is_go_mod
from memorymesh.scan.scanners.package_json import is_package_json, scan_package_json


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. CodeGraph incremental rebuild, state_hash equivalence, files_parsed, TS bridge
# ---------------------------------------------------------------------------


def test_incremental_rebuild_preserves_python_and_polyglot_imports(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo / "pkg" / "__init__.py", "")
    _write(repo / "pkg" / "base.py", "def helper_fn():\n    return 1\n")
    _write(repo / "pkg" / "app.py", "from pkg.base import helper_fn\n\ndef run_app():\n    return helper_fn()\n")
    _write(repo / "tsconfig.json", json.dumps({"compilerOptions": {"baseUrl": ".", "paths": {"@/*": ["src/*"]}}}))
    _write(repo / "src" / "util.ts", "export const formatVal = (x: number): string => String(x);\n")
    _write(repo / "src" / "main.tsx", "import { formatVal } from '@/util';\nexport const Main = () => formatVal(42);\n")

    cg = CodeGraphStore(tmp_path / "mem.db")
    full_stats = cg.build_project("proj", repo, full_rebuild=True)
    # 3 python files + 2 ts/tsx files = 5
    assert full_stats["files_parsed"] == 5

    # Modify an importing Python file and TSX file (targets unchanged)
    _write(
        repo / "pkg" / "app.py",
        "from pkg.base import helper_fn\n\ndef run_app():\n    return helper_fn() + 1\n",
    )
    _write(
        repo / "src" / "main.tsx",
        "import { formatVal } from '@/util';\nexport const Main = () => formatVal(99);\n",
    )
    inc_stats = cg.build_project("proj", repo, full_rebuild=False)
    assert inc_stats["files_parsed"] == 2
    inc_hash = cg.state_hash("proj")

    assert "pkg/app.py" in cg.explain_module("proj", "pkg/base.py")["imported_by"]
    assert "src/main.tsx" in cg.explain_module("proj", "src/util.ts")["imported_by"]

    # Compare against full rebuild
    cg.build_project("proj", repo, full_rebuild=True)
    assert inc_hash == cg.state_hash("proj")


def test_incremental_rebuild_reresolves_on_add_and_rename(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo / "pkg" / "__init__.py", "")
    _write(repo / "pkg" / "consumer.py", "from pkg import late_mod\n")

    cg = CodeGraphStore(tmp_path / "mem.db")
    cg.build_project("proj", repo, full_rebuild=True)
    assert "pkg/late_mod.py" not in cg.explain_module("proj", "pkg/consumer.py")["imports"]

    # Add the previously missing module
    _write(repo / "pkg" / "late_mod.py", "VALUE = 7\n")
    cg.build_project("proj", repo, full_rebuild=False)
    inc_hash = cg.state_hash("proj")

    assert "pkg/late_mod.py" in cg.explain_module("proj", "pkg/consumer.py")["imports"]

    cg.build_project("proj", repo, full_rebuild=True)
    assert inc_hash == cg.state_hash("proj")


def test_treesitter_bridge_two_args_and_polyglot_edges(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo / "go.mod", "module example.com/demo\n\ngo 1.22\n")
    _write(repo / "pkg" / "svc.go", "package pkg\ntype Service[T any] struct{}\nfunc NewService[T any]() *Service[T] { return nil }\n")
    _write(repo / "pkg" / "svc_test.go", "package pkg\nfunc TestSvc() {}\n")
    _write(repo / "src" / "lib.rs", "mod helper;\npub struct Engine {}\n")
    _write(repo / "src" / "helper.rs", "pub fn compute_thing() {}\n")
    _write(repo / "web" / "App.tsx", "import './view';\nexport const App = () => null;\n")
    _write(repo / "web" / "view.jsx", "export const View = () => null;\n")

    calls: list[tuple[str, int]] = []

    def _fake_parse(relpath: str, content: str):
        calls.append((relpath, len(content)))
        if relpath.endswith(".rs") and "lib.rs" in relpath:
            return {"symbols": [{"kind": "struct", "name": "Engine", "line_no": 2}], "imports": []}
        if relpath.endswith("_test.go"):
            return {"symbols": [{"kind": "function", "name": "TestSvc", "line_no": 2}], "imports": []}
        if relpath.endswith(".tsx"):
            return {"symbols": [{"kind": "function", "name": "App", "line_no": 2}], "imports": ["./view"]}
        return None

    cg = CodeGraphStore(tmp_path / "mem.db")
    with patch("memorymesh.codegraph.treesitter_parser.parse_file_ast", side_effect=_fake_parse):
        cg.build_project("proj", repo, full_rebuild=True)

    assert any(r == "web/App.tsx" for r, _ in calls)
    # Rust mod helper; import edge ported into used_ts branch
    assert "src/helper.rs" in cg.explain_module("proj", "src/lib.rs")["imports"]
    # Go peer-package tests edge ported into used_ts branch
    assert "pkg/svc_test.go" in cg.explain_module("proj", "pkg/svc.go")["tested_by"]
    # .tsx -> .jsx preserved
    assert "web/view.jsx" in cg.explain_module("proj", "web/App.tsx")["imports"]
    assert cg.explain_module("proj", "web/App.tsx")["nodes"][0]["kind"] in {"file", "function"}


def test_polyglot_regex_fallbacks_ts_go_sql() -> None:
    ts_code = """
export const arrowFn = async (x: number): Promise<string> => String(x);
export const genericArrow = <T,>(x: T): T => x;
class UserRepo {
  async fetchUser(id: string): Promise<string> {
    return id;
  }
}
"""
    ts_parsed = parse_polyglot_file("src/repo.ts", ts_code)
    ts_names = {s.name for s in ts_parsed.symbols}
    assert {"arrowFn", "genericArrow", "UserRepo", "fetchUser"}.issubset(ts_names)

    go_code = """
package svc
type Service[T any] struct {}
func NewService[T any]() *Service[T] { return nil }
"""
    go_parsed = parse_polyglot_file("svc/service.go", go_code)
    go_names = {s.name for s in go_parsed.symbols}
    assert {"Service", "NewService"}.issubset(go_names)

    sql_code = "CREATE MATERIALIZED VIEW active_users_mv AS SELECT id FROM users;"
    sql_parsed = parse_polyglot_file("db/views.sql", sql_code)
    assert any(s.kind == "table" and s.name == "active_users_mv" for s in sql_parsed.symbols)


def test_link_claims_expanded_kinds(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _write(repo / "db" / "schema.sql", "CREATE MATERIALIZED VIEW billing_ledger AS SELECT 1;\n")
    _write(repo / "svc" / "types.ts", "export interface PaymentGateway {}\nexport enum OrderStatus { OK }\n")
    _write(repo / "svc" / "engine.rs", "pub struct CoreRouter {}\npub trait AuthPolicy {}\n")
    _write(repo / "svc" / "util.py", "def compute_total():\n    return 1\ndef add():\n    return 2\n")

    cg = CodeGraphStore(tmp_path / "mem.db")
    cg.build_project("proj", repo, full_rebuild=True)

    facts = [
        {"fact_id": "f_sql", "entity_id": "project:proj", "value": "billing_ledger refreshes hourly", "quote": "billing_ledger"},
        {"fact_id": "f_ts", "entity_id": "project:proj", "value": "Use PaymentGateway and OrderStatus", "quote": ""},
        {"fact_id": "f_rs", "entity_id": "project:proj", "value": "CoreRouter enforces AuthPolicy", "quote": ""},
        {"fact_id": "f_fn_long", "entity_id": "project:proj", "value": "compute_total rounds cents", "quote": ""},
        {"fact_id": "f_fn_short", "entity_id": "project:proj", "value": "add helper", "quote": ""},
    ]
    count = cg.link_claims("proj", facts)
    assert count >= 6

    assert "f_sql" in cg.nearby_fact_ids("proj", ["db/schema.sql"])
    assert "f_ts" in cg.nearby_fact_ids("proj", ["svc/types.ts"])
    assert "f_rs" in cg.nearby_fact_ids("proj", ["svc/engine.rs"])
    assert "f_fn_long" in cg.nearby_fact_ids("proj", ["svc/util.py"])
    assert "f_fn_short" not in cg.nearby_fact_ids("proj", ["svc/util.py"])


# ---------------------------------------------------------------------------
# 2. Secret scrubbing
# ---------------------------------------------------------------------------


def test_secret_scrubbing_hardened_patterns() -> None:
    stripe_sk_live = "sk_live_51AbCdEfGhIjKlMnOpQr"
    stripe_sk_test = "sk_test_51AbCdEfGhIjKlMnOpQr"
    stripe_pk_test = "pk_test_51AbCdEfGhIjKlMnOpQr"
    redis_uri = "redis://:supersecretpass@cache.internal:6379"
    mongo_uri = "mongodb+srv://admin:p@ssword123@cluster0.mongodb.net/app"
    trunc_pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEpAIBAAKCAQEAz1234567890abcd\nMIIEpAIBAAKCAQEAz1234567890efgh"
    aiza_short = "AIza" + "A" * 33

    for raw in (stripe_sk_live, stripe_sk_test, stripe_pk_test, redis_uri, mongo_uri, trunc_pem, aiza_short):
        scrubbed = scrub_secrets(raw)
        assert scrubbed != raw, f"expected secret to be redacted: {raw}"

    assert "supersecretpass" not in scrub_secrets(redis_uri)
    assert "p@ssword123" not in scrub_secrets(mongo_uri)
    assert "MIIEpAIBAAKCAQEAz1234567890abcd" not in scrub_secrets(trunc_pem)

    # Passwordless SSH URLs remain untouched
    ssh_url = "ssh://git@github.com/org/repo.git"
    assert scrub_secrets(ssh_url) == ssh_url

    # Runner fallback regex synced
    for raw in (stripe_sk_live, stripe_sk_test, redis_uri, mongo_uri, aiza_short):
        assert _SECRET_RE.search(raw), f"scan/runner _SECRET_RE missed: {raw}"


# ---------------------------------------------------------------------------
# 3. PR ingest malformed timestamp resilience
# ---------------------------------------------------------------------------


def test_pr_ingest_malformed_timestamp_fallback(tmp_path: Path) -> None:
    mm = MemoryMesh(db_path=str(tmp_path / "pr.db"))
    try:
        res = ingest_pr_records(
            mm,
            [
                {
                    "number": 101,
                    "title": "Architectural decision: use postgres",
                    "body": "Architectural decision: use postgres for orders.",
                    "merged_at": "not-a-timestamp",
                    "updated_at": "2026-01-15T12:00:00Z",
                    "created_at": "also-bad",
                },
                {
                    "number": 102,
                    "title": "Rejected approach",
                    "body": "Rejected mongodb for billing ledger.",
                    "merged_at": "invalid",
                    "updated_at": "invalid",
                    "created_at": "invalid",
                },
            ],
            project_id="billing",
        )
        assert res["prs_processed"] == 2
        assert res["claims_ingested"] >= 1
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 4. verify-diff FP suppression & FN fixes + workflow annotation
# ---------------------------------------------------------------------------


def test_verify_diff_tokens_and_comment_doc_suppression(tmp_path: Path) -> None:
    assert "legacy-auth" in _extract_forbidden_tokens("Do not use legacy-auth")
    assert "@acme/old-sdk" in _extract_forbidden_tokens("Avoid using @acme/old-sdk")
    toks = _extract_forbidden_tokens("Never use requests or urllib3 in workers")
    assert "requests" in toks and "urllib3" in toks
    assert "yaml.load" in _extract_forbidden_tokens("Forbidden yaml.load")

    mm = MemoryMesh(db_path=str(tmp_path / "vd.db"))
    try:
        mm.remember(
            subject="project:demo",
            predicate="invariant",
            value="Never use legacy-auth or @acme/old-sdk or eval()",
            quote="Never use legacy-auth or @acme/old-sdk or eval()",
            source_id="s1",
            source_class=SourceClass.DOCUMENT,
            agent_id="a1",
            role=Role.DOCUMENT,
        )
        mm.remember(
            subject="project:demo",
            predicate="invariant",
            value="Do not use requests or urllib3 or yaml.load",
            quote="Do not use requests or urllib3 or yaml.load",
            source_id="s2",
            source_class=SourceClass.DOCUMENT,
            agent_id="a1",
            role=Role.DOCUMENT,
        )

        # Comment-only lines and doc files must not produce violations or DRAFT_NEGATION_CLASH
        clean_diff = """diff --git a/README.md b/README.md
+++ b/README.md
@@ -1,0 +1,2 @@
+Never use eval() or legacy-auth.
+We avoid using @acme/old-sdk.
diff --git a/app.py b/app.py
+++ b/app.py
@@ -1,0 +1,3 @@
+# Note: we avoid eval() and legacy-auth
+// skip @acme/old-sdk
+x = 1
"""
        clean_res = verify_diff(tmp_path, mm, diff_text=clean_diff, project_id="demo")
        assert clean_res["ok"] is True
        assert clean_res["violations"] == []
        assert not any(w["kind"] == "DRAFT_NEGATION_CLASH" for w in clean_res["warnings"])

        # Real code lines must trigger violations
        bad_diff = """diff --git a/svc.py b/svc.py
+++ b/svc.py
@@ -1,0 +1,4 @@
+import urllib3
+from pkg import legacy-auth
+sdk = "@acme/old-sdk"
+data = yaml.load(raw)
"""
        bad_res = verify_diff(tmp_path, mm, diff_text=bad_diff, project_id="demo")
        assert bad_res["ok"] is False
        hit_tokens = {v["token"] for v in bad_res["violations"]}
        assert {"urllib3", "legacy-auth", "@acme/old-sdk", "yaml.load"}.issubset(hit_tokens)
    finally:
        mm.close()

    wf = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "memorymesh-verify-diff.yml"
    assert "::warning::" in wf.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 5. Monorepo scanner depth-4, npm packages, Dockerfile ARG default
# ---------------------------------------------------------------------------


def test_monorepo_scanners_depth_4_and_docker_arg() -> None:
    for fn, fname in (
        (_is_pyproject, "pyproject.toml"),
        (is_env_example, ".env.example"),
        (is_compose, "docker-compose.yml"),
        (is_package_json, "package.json"),
    ):
        assert fn(f"apps/web/svc/{fname}") is True, f"depth-4 should match for {fname}"
        assert fn(f"a/b/c/d/{fname}") is False, f"depth-5 should not match for {fname}"
        assert fn(f"fixtures/svc/{fname}") is False, f"fixtures should be excluded for {fname}"
        assert fn(f"tests/svc/{fname}") is False, f"tests should be excluded for {fname}"
        assert fn(f"docs/svc/{fname}") is False, f"docs should be excluded for {fname}"
        assert fn(f"examples/svc/{fname}") is False, f"examples should be excluded for {fname}"
        assert fn(f"node_modules/pkg/{fname}") is False, f"node_modules should be excluded for {fname}"

    for fn, fname in (
        (is_dockerfile, "Dockerfile"),
        (is_cargo_toml, "Cargo.toml"),
        (is_go_mod, "go.mod"),
    ):
        assert fn(f"services/api/{fname}") is True, f"depth-3 should match for {fname}"
        assert fn(f"a/b/c/{fname}") is False, f"depth-4 should not match for {fname}"
        assert fn(f"fixtures/svc/{fname}") is False, f"fixtures should be excluded for {fname}"
        assert fn(f"tests/svc/{fname}") is False, f"tests should be excluded for {fname}"
        assert fn(f"docs/svc/{fname}") is False, f"docs should be excluded for {fname}"
        assert fn(f"examples/svc/{fname}") is False, f"examples should be excluded for {fname}"
        assert fn(f"node_modules/pkg/{fname}") is False, f"node_modules should be excluded for {fname}"

    pkg_text = json.dumps(
        {
            "name": "svc",
            "version": "1.0.0",
            "dependencies": {
                "pg": "^8.11.0",
                "ioredis": "^5.3.0",
                "redis": "^4.6.0",
                "stripe": "^14.0.0",
                "bullmq": "^5.0.0",
            },
        }
    )
    findings = scan_package_json(pkg_text, ScanCtx("proj", "apps/api/package.json"))
    dep_subjects = {f.local for f in findings if f.predicate == "dependency_spec"}
    for pkg in ("pg", "ioredis", "redis", "stripe", "bullmq"):
        assert any(s.endswith(f":{pkg}") for s in dep_subjects), f"missing {pkg}"

    df_text = "ARG PY_VERSION=3.12-slim\nFROM python:${PY_VERSION}\nEXPOSE 8000\n"
    df_findings = scan_dockerfile(df_text, ScanCtx("proj", "apps/api/Dockerfile"))
    base_imgs = [f.value for f in df_findings if f.predicate == "docker_base_image"]
    assert base_imgs == ["python:3.12-slim"]
