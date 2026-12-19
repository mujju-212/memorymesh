"""End-to-end verification tests for MemoryMesh P0 harness, MCP, and packaging upgrades."""

from __future__ import annotations

import asyncio
import inspect
import json
import re
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from memorymesh.harness.setup import install_global_skill, setup_harness
from memorymesh.mcp_server.server import CORE_MCP_TOOLS, create_mcp_server

REPO_ROOT = Path(__file__).resolve().parents[2]
AGENTS_YAML = REPO_ROOT / "config" / "agents.yaml"
PYPROJECT_TOML = REPO_ROOT / "pyproject.toml"
SKILL_MD = REPO_ROOT / "integrations" / "skill" / "SKILL.md"

LOCAL_AGENTS = [
    "claude-code@local",
    "codex@local",
    "codex-cli@local",
    "cursor@local",
    "antigravity@local",
    "gemini-cli@local",
]

EXCLUDED_ADMIN_TOOLS = frozenset(
    {
        "resolve_dispute",
        "retract_episode",
        "forget_episode",
        "promote_predicate",
        "register_alias",
    }
)


def _list_tools_sync(server: Any) -> dict[str, Any]:
    if hasattr(server, "_tool_manager") and hasattr(server._tool_manager, "list_tools"):
        return {t.name: t for t in server._tool_manager.list_tools()}
    result = server.list_tools()
    if inspect.iscoroutine(result):
        result = asyncio.run(result)
    return {t.name: t for t in result}


def _schema_char_size(server: Any) -> int:
    tools = _list_tools_sync(server)
    payload = [
        {
            "name": name,
            "description": getattr(tools[name], "description", "") or "",
            "parameters": getattr(tools[name], "parameters", {}) or {},
        }
        for name in sorted(tools)
    ]
    return len(json.dumps(payload, sort_keys=True))


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "pyproject.toml"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)


class TestAgentRegistrationAndTrust:
    def test_all_local_agents_registered_in_agents_yaml(self) -> None:
        data = yaml.safe_load(AGENTS_YAML.read_text(encoding="utf-8"))
        registered = set((data.get("agents") or {}).keys())
        missing = set(LOCAL_AGENTS) - registered
        assert not missing, f"Missing @local agents in config/agents.yaml: {sorted(missing)}"

    @pytest.mark.parametrize("agent_id", LOCAL_AGENTS)
    def test_local_agent_remember_succeeds_and_defaults_source_id(
        self, tmp_path: Path, agent_id: str
    ) -> None:
        db_path = tmp_path / "memory.db"
        server, mm = create_mcp_server(db_path=str(db_path), agent_id=agent_id, profile="core")
        try:
            tools = _list_tools_sync(server)
            remember_fn = tools["remember"].fn
            res = remember_fn(
                subject="payment-service",
                predicate="database",
                value="PostgreSQL 17",
                quote="We run payment-service on PostgreSQL 17",
            )
            assert "error" not in res, f"Unexpected error for {agent_id}: {res}"
            facts = [f for f in mm.store.list_facts() if f.get("status") == "ACTIVE"]
            assert len(facts) == 1
            exp = mm.explain(facts[0]["fact_id"])
            assert exp["episode"]["source_id"] == agent_id
            assert exp["episode"]["source_id"] != "eng-alice"
        finally:
            mm.close()

    @pytest.mark.parametrize("agent_id", LOCAL_AGENTS)
    def test_system_of_record_spoofing_blocked_for_local_agents(
        self, tmp_path: Path, agent_id: str
    ) -> None:
        db_path = tmp_path / "memory.db"
        server, mm = create_mcp_server(db_path=str(db_path), agent_id=agent_id, profile="core")
        try:
            remember_fn = _list_tools_sync(server)["remember"].fn
            res = remember_fn(
                subject="payment-service",
                predicate="database",
                value="SQLite",
                quote="Spoofed SoR",
                source_class="SYSTEM_OF_RECORD",
            )
            assert res.get("error") == "source_class_not_allowed"
            assert mm.store.list_facts() == []
        finally:
            mm.close()


class TestMCPToolProfiles:
    def test_core_profile_registers_exact_11_tools_and_excludes_admin(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("MEMORYMESH_MCP_PROFILE", raising=False)
        server, mm = create_mcp_server(db_path=str(tmp_path / "core.db"), profile="core")
        try:
            names = set(_list_tools_sync(server).keys())
            assert len(names) == 11
            assert names == CORE_MCP_TOOLS
            assert names.isdisjoint(EXCLUDED_ADMIN_TOOLS)
        finally:
            mm.close()

    def test_full_profile_and_default_register_25_tools(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("MEMORYMESH_MCP_PROFILE", raising=False)
        full_srv, full_mm = create_mcp_server(db_path=str(tmp_path / "full.db"), profile="full")
        def_srv, def_mm = create_mcp_server(db_path=str(tmp_path / "def.db"))
        try:
            full_names = set(_list_tools_sync(full_srv).keys())
            def_names = set(_list_tools_sync(def_srv).keys())
            assert len(full_names) == 25
            assert def_names == full_names
            assert CORE_MCP_TOOLS.issubset(full_names)
            assert EXCLUDED_ADMIN_TOOLS.issubset(full_names)
        finally:
            full_mm.close()
            def_mm.close()

    def test_env_var_activates_core_profile(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MEMORYMESH_MCP_PROFILE", "core")
        server, mm = create_mcp_server(db_path=str(tmp_path / "env.db"))
        try:
            assert set(_list_tools_sync(server).keys()) == CORE_MCP_TOOLS
        finally:
            mm.close()

    def test_core_schema_size_significantly_smaller_than_full(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("MEMORYMESH_MCP_PROFILE", raising=False)
        core_srv, core_mm = create_mcp_server(db_path=str(tmp_path / "c.db"), profile="core")
        full_srv, full_mm = create_mcp_server(db_path=str(tmp_path / "f.db"), profile="full")
        try:
            core_chars = _schema_char_size(core_srv)
            full_chars = _schema_char_size(full_srv)
            ratio = core_chars / full_chars
            assert ratio < 0.65, f"Expected core schema < 65% of full, got {core_chars}/{full_chars} ({ratio:.1%})"
        finally:
            core_mm.close()
            full_mm.close()


class TestHarnessSetupAndAutoCaptureHooks:
    def test_claude_code_local_setup_wires_all_three_hooks_and_is_idempotent(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)

        rc, _ = setup_harness("claude-code", repo, portable=True, git_hooks=False)
        assert rc == 0

        settings_path = repo / ".claude" / "settings.local.json"
        mcp_path = repo / ".mcp.json"
        settings = json.loads(settings_path.read_text("utf-8"))
        hooks = settings["hooks"]
        assert {"SessionStart", "PreCompact", "Stop"}.issubset(hooks.keys())
        assert any("pre_compact" in h["command"] for g in hooks["PreCompact"] for h in g["hooks"])
        assert any("stop" in h["command"] for g in hooks["Stop"] for h in g["hooks"])

        mcp_cfg = json.loads(mcp_path.read_text("utf-8"))
        assert mcp_cfg["mcpServers"]["memorymesh"]["env"]["MEMORYMESH_MCP_PROFILE"] == "core"

        # Re-run must be idempotent
        snap_settings = json.loads(settings_path.read_text("utf-8"))
        snap_mcp = json.loads(mcp_path.read_text("utf-8"))
        rc2, _ = setup_harness("claude-code", repo, portable=True, git_hooks=False)
        assert rc2 == 0
        assert json.loads(settings_path.read_text("utf-8")) == snap_settings
        assert json.loads(mcp_path.read_text("utf-8")) == snap_mcp

    def test_claude_code_local_setup_capture_hooks_false(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)

        rc, _ = setup_harness("claude-code", repo, portable=True, git_hooks=False, capture_hooks=False)
        assert rc == 0
        settings = json.loads((repo / ".claude" / "settings.local.json").read_text("utf-8"))
        assert "SessionStart" in settings["hooks"]
        assert "PreCompact" not in settings["hooks"]
        assert "Stop" not in settings["hooks"]

    def test_install_global_skill_claude_code(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
        rc, _ = install_global_skill("claude-code", home_override=tmp_path)
        assert rc == 0

        assert (tmp_path / ".claude" / "skills" / "memorymesh" / "SKILL.md").is_file()
        assert (tmp_path / ".claude" / "CLAUDE.md").is_file()
        claude_json = json.loads((tmp_path / ".claude.json").read_text("utf-8"))
        env = claude_json["mcpServers"]["memorymesh"]["env"]
        assert env["MEMORYMESH_AGENT_ID"] == "claude-code@local"
        assert env["MEMORYMESH_MCP_PROFILE"] == "core"

        settings = json.loads((tmp_path / ".claude" / "settings.json").read_text("utf-8"))
        assert {"SessionStart", "PreCompact", "Stop"}.issubset(settings["hooks"].keys())

    def test_install_global_skill_codex_disable_native_memory_preserves_tables(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
        codex_dir = tmp_path / ".codex"
        codex_dir.mkdir(parents=True)
        config_toml = codex_dir / "config.toml"
        config_toml.write_text(
            '[existing_section]\nkeep_me = true\n\n[memories]\nexisting_flag = "preserve"\n',
            encoding="utf-8",
        )

        rc, _ = install_global_skill("codex", home_override=tmp_path, disable_native_memory=True)
        assert rc == 0

        parsed = tomllib.loads(config_toml.read_text("utf-8"))
        assert parsed["mcp_servers"]["memorymesh"]["env"]["MEMORYMESH_AGENT_ID"] == "codex@local"
        assert parsed["mcp_servers"]["memorymesh"]["env"]["MEMORYMESH_MCP_PROFILE"] == "core"
        assert parsed["memories"]["disable_on_external_context"] is True
        assert parsed["memories"]["existing_flag"] == "preserve"
        assert parsed["existing_section"]["keep_me"] is True

    def test_cursor_and_codex_local_setup(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        _init_git_repo(repo)

        rc_cur, _ = setup_harness("cursor", repo, portable=True, git_hooks=False)
        assert rc_cur == 0
        assert (repo / ".cursor" / "mcp.json").is_file()
        assert (repo / ".cursor" / "rules" / "memorymesh.mdc").is_file()

        rc_cdx, _ = setup_harness("codex", repo, portable=True, git_hooks=False)
        assert rc_cdx == 0
        parsed = tomllib.loads((repo / ".codex" / "config.toml").read_text("utf-8"))
        assert parsed["mcp_servers"]["memorymesh"]["env"]["MEMORYMESH_AGENT_ID"] == "codex@local"
        assert (repo / "AGENTS.md").is_file()


class TestPackagingAndSkillContract:
    def test_pyproject_bundles_skill_md(self) -> None:
        parsed = tomllib.loads(PYPROJECT_TOML.read_text("utf-8"))
        pkg_data = parsed["tool"]["setuptools"]["package-data"]["memorymesh"]
        assert any("integrations/skill" in pat for pat in pkg_data)

    def test_skill_md_matches_core_tool_signatures(self, tmp_path: Path) -> None:
        content = SKILL_MD.read_text("utf-8")
        core_srv, core_mm = create_mcp_server(db_path=str(tmp_path / "c.db"), profile="core")
        full_srv, full_mm = create_mcp_server(db_path=str(tmp_path / "f.db"), profile="full")
        try:
            core_tools = _list_tools_sync(core_srv)
            core_sigs = {name: inspect.signature(t.fn) for name, t in core_tools.items()}
            all_tool_names = set(_list_tools_sync(full_srv).keys())

            # No admin-only tool calls in SKILL.md
            for admin_tool in EXCLUDED_ADMIN_TOOLS:
                assert not re.search(rf"\b{re.escape(admin_tool)}\s*\(", content), (
                    f"SKILL.md must not tell agents to call {admin_tool}()"
                )

            # Verify impact(file_path=...) matches signature
            assert "file_path" in core_sigs["impact"].parameters
            assert re.search(r"\bimpact\s*\([^)]*file_path\s*=", content)

            # Verify every tool_name(kwarg=...) call matches core profile signatures
            call_re = re.compile(r"\b([a-z][a-z0-9_]*)\s*\(([^)]*)\)")
            kw_re = re.compile(r"([a-z][a-z0-9_]*)\s*=")
            for m in call_re.finditer(content):
                tname, args_str = m.group(1), m.group(2)
                if tname not in all_tool_names:
                    continue
                assert tname in core_sigs, f"SKILL.md calls non-core tool {tname}()"
                valid = set(core_sigs[tname].parameters.keys())
                for kw in kw_re.findall(args_str):
                    assert kw in valid, f"SKILL.md passes invalid kwarg {kw}= to {tname}()"
        finally:
            core_mm.close()
            full_mm.close()
