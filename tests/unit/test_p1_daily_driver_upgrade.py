"""End-to-end verification tests for MemoryMesh P1 daily-driver upgrades.

Covers:
1. Low-friction `remember_note` + simplified `remember` (optional quote, predicate normalization, secret scrubbing)
2. Polyglot `codegraph/` import & test-file impact analysis (TS/React, Go, Rust)
3. First-class `gemini-cli` local/global parity + canonical 12-tool `SKILL.md` signature validation
4. Fail-safe auto-sync (`sync/auto.py`) + git `post-commit` conditional sync hook
"""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.harness.setup import install_global_skill, setup_harness
from memorymesh.mcp_server.server import CORE_MCP_TOOLS, create_mcp_server
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.hooks import render_block
from memorymesh.sync.auto import auto_sync

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_MD = REPO_ROOT / "integrations" / "skill" / "SKILL.md"


def _list_tools_sync(server: Any) -> dict[str, Any]:
    if hasattr(server, "_tool_manager") and hasattr(server._tool_manager, "list_tools"):
        return {t.name: t for t in server._tool_manager.list_tools()}
    res = server.list_tools()
    if inspect.iscoroutine(res):
        res = asyncio.run(res)
    return {t.name: t for t in res}


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "pyproject.toml"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)


def _setup_codegraph_db(tmp_path: Path, project_id: str, project_dir: Path) -> CodeGraphStore:
    from memorymesh.workspace import Project

    db_path = tmp_path / "cg.db"
    reg = ProjectRegistry(db_path)
    reg.register(Project(project_id=project_id, name=project_dir.name, rel_path=project_dir.name))
    return CodeGraphStore(db_path)


# ---------------------------------------------------------------------------
# P1.1: Low-friction remember_note & simplified remember
# ---------------------------------------------------------------------------


class TestLowFrictionRemember:
    def test_core_profile_includes_remember_note_and_has_12_tools(self, tmp_path: Path) -> None:
        srv, mm = create_mcp_server(db_path=str(tmp_path / "m.db"), profile="core")
        try:
            names = set(_list_tools_sync(srv).keys())
            assert len(names) == 12
            assert names == CORE_MCP_TOOLS
            assert "remember_note" in names
        finally:
            mm.close()

    def test_remember_without_quote_synthesizes_quote_and_normalizes_predicate(
        self, tmp_path: Path
    ) -> None:
        srv, mm = create_mcp_server(
            db_path=str(tmp_path / "m.db"), agent_id="claude-code@local", profile="core"
        )
        try:
            remember_fn = _list_tools_sync(srv)["remember"].fn
            res = remember_fn(
                subject="api-service",
                predicate="Uses Database",
                value="Postgres 17",
            )
            assert "error" not in res
            facts = [f for f in mm.store.list_facts() if f.get("status") == "ACTIVE"]
            assert len(facts) == 1
            assert facts[0]["predicate"] == "database"
            assert facts[0]["value"] == "Postgres 17"
            exp = mm.explain(facts[0]["fact_id"])
            assert "Postgres 17" in (exp["episode"]["raw_text"] or "")
        finally:
            mm.close()

    def test_remember_note_scrubs_secrets_and_persists_with_local_agent(
        self, tmp_path: Path
    ) -> None:
        srv, mm = create_mcp_server(
            db_path=str(tmp_path / "m.db"), agent_id="gemini-cli@local", profile="core"
        )
        try:
            note_fn = _list_tools_sync(srv)["remember_note"].fn
            secret = "sk-live-1234567890abcdef1234"
            res = note_fn(
                note=f"Payment service uses Stripe v3 in prod with key {secret}",
                subject="payment-service",
            )
            assert "error" not in res
            assert res["saved"] >= 1
            assert secret not in res["scrubbed_note"]
            assert "[REDACTED_API_KEY]" in res["scrubbed_note"]

            facts = [f for f in mm.store.list_facts() if f.get("status") == "ACTIVE"]
            assert len(facts) >= 1
            serialized = json.dumps(facts)
            assert secret not in serialized
        finally:
            mm.close()


# ---------------------------------------------------------------------------
# P1.2: Polyglot codegraph (TS/React, Go, Rust)
# ---------------------------------------------------------------------------


class TestPolyglotCodeGraph:
    def test_typescript_react_barrel_tsconfig_alias_and_tests(self, tmp_path: Path) -> None:
        repo = tmp_path / "ts_app"
        _write(
            repo / "tsconfig.json",
            '{\n  // path alias config\n  "compilerOptions": {\n    "baseUrl": ".",\n    "paths": { "@/*": ["src/*"] },\n  }\n}\n',
        )
        _write(repo / "src/utils.ts", "export const formatPrice = (n: number) => `$${n.toFixed(2)}`;\n")
        _write(repo / "src/index.ts", "export * from './utils';\n")
        _write(repo / "src/components/Price.tsx", "import { formatPrice } from '../utils';\nexport const Price = () => formatPrice(1);\n")
        _write(repo / "src/pages/Checkout.tsx", "import { formatPrice } from '@/index';\nexport const Checkout = () => formatPrice(2);\n")
        _write(repo / "src/utils.test.ts", "import { formatPrice } from './utils';\nconsole.assert(formatPrice(1) === '$1.00');\n")

        cg = _setup_codegraph_db(tmp_path, "ts_app", repo)
        cg.build_project("ts_app", repo)
        rep = cg.impact("ts_app", "src/utils.ts")

        assert "src/index.ts" in rep.direct_importers
        assert "src/components/Price.tsx" in rep.direct_importers
        assert "src/pages/Checkout.tsx" in rep.transitive_importers
        assert "src/utils.test.ts" in rep.related_tests

    def test_go_module_imports_and_tests(self, tmp_path: Path) -> None:
        repo = tmp_path / "go_app"
        _write(repo / "go.mod", "module example.com/app\n\ngo 1.22\n")
        _write(repo / "pkg/db/db.go", "package db\n\nfunc Connect() {}\n")
        _write(
            repo / "cmd/server/main.go",
            'package main\n\nimport (\n\t"fmt"\n\t"example.com/app/pkg/db"\n)\n\nfunc main() { fmt.Println(); db.Connect() }\n',
        )
        _write(repo / "pkg/db/db_test.go", 'package db\n\nimport "testing"\n\nfunc TestConnect(t *testing.T) { Connect() }\n')

        cg = _setup_codegraph_db(tmp_path, "go_app", repo)
        cg.build_project("go_app", repo)
        rep = cg.impact("go_app", "pkg/db/db.go")

        assert "cmd/server/main.go" in rep.direct_importers
        assert "pkg/db/db_test.go" in rep.related_tests

    def test_rust_mod_use_crate_and_tests(self, tmp_path: Path) -> None:
        repo = tmp_path / "rs_app"
        _write(repo / "Cargo.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
        _write(repo / "src/lib.rs", "pub mod auth;\npub mod api;\n")
        _write(repo / "src/auth.rs", "pub fn verify() -> bool { true }\n")
        _write(repo / "src/api.rs", "use crate::auth;\npub fn handle() -> bool { auth::verify() }\n")
        _write(repo / "tests/auth_test.rs", "use crate::auth;\n#[test]\nfn t() { assert!(auth::verify()); }\n")

        cg = _setup_codegraph_db(tmp_path, "rs_app", repo)
        cg.build_project("rs_app", repo)
        rep = cg.impact("rs_app", "src/auth.rs")

        assert "src/lib.rs" in rep.direct_importers
        assert "src/api.rs" in rep.direct_importers
        assert "tests/auth_test.rs" in rep.related_tests


# ---------------------------------------------------------------------------
# P1.3: gemini-cli parity & SKILL.md 12-tool contract
# ---------------------------------------------------------------------------


class TestGeminiCliParityAndSkill:
    def test_gemini_cli_local_and_global_setup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)

        rc, _ = setup_harness("gemini-cli", repo, portable=True, git_hooks=False)
        assert rc == 0
        settings = json.loads((repo / ".gemini" / "settings.json").read_text("utf-8"))
        env = settings["mcpServers"]["memorymesh"]["env"]
        assert env["MEMORYMESH_AGENT_ID"] == "gemini-cli@local"
        assert env["MEMORYMESH_MCP_PROFILE"] == "core"
        first_md = (repo / "GEMINI.md").read_text("utf-8")
        assert "memorymesh:start" in first_md

        # Idempotent on re-run
        rc2, _ = setup_harness("gemini-cli", repo, portable=True, git_hooks=False)
        assert rc2 == 0
        assert (repo / "GEMINI.md").read_text("utf-8") == first_md

        # Global setup
        home = tmp_path / "home"
        monkeypatch.setenv("MEMORYMESH_HOME", str(home / ".memorymesh"))
        rc_g, _ = install_global_skill("gemini-cli", home_override=home)
        assert rc_g == 0
        assert (home / ".gemini" / "skills" / "memorymesh" / "SKILL.md").is_file()
        g_settings = json.loads((home / ".gemini" / "settings.json").read_text("utf-8"))
        assert g_settings["mcpServers"]["memorymesh"]["env"]["MEMORYMESH_AGENT_ID"] == "gemini-cli@local"

    def test_skill_md_documents_remember_note_and_matches_12_core_tools(self, tmp_path: Path) -> None:
        text = SKILL_MD.read_text("utf-8")
        assert "remember_note" in text

        srv, mm = create_mcp_server(db_path=str(tmp_path / "s.db"), profile="core")
        try:
            tools = _list_tools_sync(srv)
            assert len(tools) == 12
            sigs = {n: set(inspect.signature(t.fn).parameters.keys()) for n, t in tools.items()}
            for m in re.finditer(r"\b([a-z][a-z0-9_]*)\s*\(([^)]*)\)", text):
                tname, args_blob = m.group(1), m.group(2)
                if tname not in sigs:
                    continue
                for kw in re.findall(r"([a-z][a-z0-9_]*)\s*=", args_blob):
                    assert kw in sigs[tname], f"SKILL.md passes unknown {kw}= to {tname}()"
        finally:
            mm.close()


# ---------------------------------------------------------------------------
# P1.4: Fail-safe auto-sync & git post-commit hook
# ---------------------------------------------------------------------------


class TestAutoSyncAndGitHook:
    def test_auto_sync_disabled_when_no_hub_or_env_zero(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("MEMORYMESH_HUB_URL", raising=False)
        monkeypatch.delenv("MEMORYMESH_AUTO_SYNC", raising=False)
        db = tmp_path / "s.db"
        assert auto_sync(db, direction="pull")["status"] == "disabled"

        monkeypatch.setenv("MEMORYMESH_HUB_URL", "http://127.0.0.1:9999")
        monkeypatch.setenv("MEMORYMESH_AUTO_SYNC", "0")
        assert auto_sync(db, direction="pull")["status"] == "disabled"

    def test_auto_sync_unreachable_hub_never_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MEMORYMESH_HUB_URL", "http://127.0.0.1:1")
        monkeypatch.setenv("MEMORYMESH_AUTO_SYNC", "1")
        res = auto_sync(tmp_path / "s.db", direction="pull", timeout=0.5)
        assert res["status"] == "error"

    @pytest.mark.parametrize("direction,method", [("pull", "pull"), ("push", "push")])
    def test_auto_sync_dispatches_to_sync_client(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        direction: str,
        method: str,
    ) -> None:
        monkeypatch.setenv("MEMORYMESH_HUB_URL", "https://hub.example.test")
        monkeypatch.setenv("MEMORYMESH_AUTO_SYNC", "1")
        mock_client = MagicMock()
        mock_client.pull.return_value = {"pulled": 2}
        mock_client.push.return_value = {"pushed": 1}

        with patch("memorymesh.sync.auto.SyncClient", return_value=mock_client):
            res = auto_sync(tmp_path / "s.db", direction=direction)
        assert res["status"] == "ok"
        getattr(mock_client, method).assert_called_once()

    def test_git_post_commit_hook_includes_conditional_background_sync(self, tmp_path: Path) -> None:
        block = render_block("post-commit", "demo", tmp_path, "memorymesh")
        assert "sync" in block
        assert "MEMORYMESH_HUB_URL" in block
        assert "MEMORYMESH_AUTO_SYNC" in block
        assert ") &" in block
