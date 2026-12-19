"""Unit tests for P7 Track 3 fixes: Cursor .mdc frontmatter, Windsurf support,
non-Claude global rules & Gemini lifecycle hooks, agents.yaml, and doctor checks."""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
import yaml

from memorymesh.cli_doctor import LOCAL_HARNESS_AGENTS, _check_agent_trust, _check_mcp_wiring
from memorymesh.harness.setup import (
    HARNESSES,
    _upsert_claude_md,
    _upsert_memorymesh_note,
    install_global_skill,
    setup_harness,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_cursor_global_mdc_has_always_apply_frontmatter_and_no_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
    rc, _ = install_global_skill("cursor", home_override=tmp_path)
    assert rc == 0

    mdc_path = tmp_path / ".cursor" / "rules" / "memorymesh.mdc"
    assert mdc_path.is_file()
    text = mdc_path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "alwaysApply: true" in text
    assert "description: MemoryMesh conflict-aware project memory" in text
    # Ensure SKILL.md YAML frontmatter was stripped (no duplicate `name: memorymesh` frontmatter block)
    parts = text.split("---\n")
    assert len(parts) >= 3
    body = "---\n".join(parts[2:])
    assert not body.lstrip().startswith("---")
    assert "name: memorymesh" not in body


def test_windsurf_global_and_project_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "windsurf" in HARNESSES
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))

    # Pre-populate existing Windsurf global rules to verify preservation
    global_rules = tmp_path / ".codeium" / "windsurf" / "memories" / "global_rules.md"
    global_rules.parent.mkdir(parents=True)
    global_rules.write_text("# My existing Windsurf rules\nAlways use ruff.\n", encoding="utf-8")

    rc, _ = install_global_skill("windsurf", home_override=tmp_path)
    assert rc == 0

    rules_text = global_rules.read_text(encoding="utf-8")
    assert "Always use ruff." in rules_text
    assert "<!-- memorymesh:start -->" in rules_text
    assert "<!-- memorymesh:end -->" in rules_text

    mcp_path = tmp_path / ".codeium" / "windsurf" / "mcp_config.json"
    assert mcp_path.is_file()
    mcp_data = json.loads(mcp_path.read_text(encoding="utf-8"))
    assert "memorymesh" in mcp_data["mcpServers"]
    assert mcp_data["mcpServers"]["memorymesh"]["env"]["MEMORYMESH_AGENT_ID"] == "windsurf@local"

    # Doctor detects Windsurf global MCP config
    res = _check_mcp_wiring(tmp_path, tmp_path)
    assert res.status == "ok"
    assert any(w["harness"] == "windsurf" for w in res.details["wired"])

    # Project setup writes .windsurf/rules/memorymesh.md
    proj = tmp_path / "proj"
    proj.mkdir()
    fake_loc = mock.MagicMock()
    fake_loc.project_id = "demo-ws"
    fake_loc.project_dir = proj
    fake_loc.ws.workspace_id = "ws-demo"
    fake_loc.ws.mm_dir = proj / ".memorymesh"
    fake_loc.ws.mm_dir.mkdir()
    with mock.patch("memorymesh.harness.setup.locate", return_value=fake_loc):
        rc2, lines = setup_harness("windsurf", proj, git_hooks=False)
    assert rc2 == 0
    proj_rules = proj / ".windsurf" / "rules" / "memorymesh.md"
    assert proj_rules.is_file()
    assert "MemoryMesh (project memory)" in proj_rules.read_text(encoding="utf-8")
    assert any("~/.codeium/windsurf/mcp_config.json" in ln for ln in lines)


def test_gemini_cli_global_writes_gemini_md_and_merges_hooks_without_clobbering_mcp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))

    # Pre-populate settings.json with an existing user MCP server and custom hook
    settings_path = tmp_path / ".gemini" / "settings.json"
    settings_path.parent.mkdir(parents=True)
    settings_path.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "other-tool": {"command": "other", "args": ["serve"]}
                },
                "hooks": {
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": "echo hi"}]}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )

    rc, _ = install_global_skill("gemini-cli", home_override=tmp_path, capture_hooks=True)
    assert rc == 0

    gemini_md = tmp_path / ".gemini" / "GEMINI.md"
    assert gemini_md.is_file()
    gm_text = gemini_md.read_text(encoding="utf-8")
    assert "<!-- memorymesh:start -->" in gm_text
    assert "~/.gemini/skills/memorymesh/SKILL.md" in gm_text

    data = json.loads(settings_path.read_text(encoding="utf-8"))
    assert "other-tool" in data["mcpServers"]
    assert "memorymesh" in data["mcpServers"]
    assert "SessionStart" in data["hooks"]
    assert "PreCompress" in data["hooks"]
    assert "SessionEnd" in data["hooks"]
    # Existing user hook preserved
    ss_cmds = [h.get("command") for g in data["hooks"]["SessionStart"] for h in g.get("hooks", [])]
    assert "echo hi" in ss_cmds
    assert any("memorymesh.harness.claude_hook" in (c or "") for c in ss_cmds)


def test_codex_global_upserts_agents_md_without_clobbering_existing_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))

    agents_md = tmp_path / ".codex" / "AGENTS.md"
    agents_md.parent.mkdir(parents=True)
    agents_md.write_text("# Custom Codex Instructions\nPrefer pytest.\n", encoding="utf-8")

    rc, _ = install_global_skill("codex", home_override=tmp_path)
    assert rc == 0

    text = agents_md.read_text(encoding="utf-8")
    assert "Prefer pytest." in text
    assert "<!-- memorymesh:start -->" in text
    assert "~/.codex/skills/memorymesh/SKILL.md" in text
    assert "<!-- memorymesh:end -->" in text

    # Backward-compatible alias works
    claude_md = tmp_path / "CLAUDE.md"
    assert _upsert_claude_md(claude_md) == "added"
    assert _upsert_memorymesh_note(claude_md) == "unchanged"


def test_agents_yaml_and_doctor_include_windsurf_local() -> None:
    agents_yaml = yaml.safe_load((REPO_ROOT / "config" / "agents.yaml").read_text(encoding="utf-8"))
    agents = agents_yaml.get("agents") or {}
    assert "windsurf@local" in agents
    assert agents["windsurf@local"]["can_resolve"] is False
    assert "windsurf@local" in LOCAL_HARNESS_AGENTS

    res = _check_agent_trust("windsurf@local")
    assert res.status == "ok"
    assert res.details["registered"] is True
    assert res.details["can_resolve"] is False
