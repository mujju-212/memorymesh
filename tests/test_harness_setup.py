"""Tests for memorymesh.harness.setup."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from memorymesh.cli import main as cli_main
from memorymesh.harness import setup as hs


def test_mcp_merge_is_idempotent_and_preserves_others():
    entry = hs.mcp_entry("py", root="/p", agent_id="a@b")
    d1, s1 = hs.merge_mcp_json(
        {"mcpServers": {"other": {"command": "x"}}, "extra": 1}, entry
    )
    assert s1 == "added" and d1["mcpServers"]["other"] == {"command": "x"} and d1["extra"] == 1
    d2, s2 = hs.merge_mcp_json(d1, entry)
    assert s2 == "unchanged" and d2 == d1


def test_mcp_conflict_keeps_theirs_unless_forced():
    d, s = hs.merge_mcp_json(
        {"mcpServers": {"memorymesh": {"command": "old"}}}, hs.mcp_entry("new")
    )
    assert s == "conflict" and d["mcpServers"]["memorymesh"]["command"] == "old"
    d, s = hs.merge_mcp_json(d, hs.mcp_entry("new"), overwrite=True)
    assert s == "updated" and d["mcpServers"]["memorymesh"]["command"] == "new"


def test_settings_merge_preserves_existing_hooks_and_warns_on_duplicates():
    existing = {
        "hooks": {
            "SessionStart": [
                {
                    "hooks": [
                        {
                            "type": "command",
                            "command": "python -m memorymesh.capture.hooks.session_start",
                        }
                    ]
                }
            ],
            "Stop": [{"hooks": []}],
        }
    }
    d, s, warns = hs.merge_claude_settings(existing, "cmd " + hs.HOOK_MARK)
    assert s == "added" and len(d["hooks"]["SessionStart"]) == 2 and "Stop" in d["hooks"] and warns
    d2, s2, _ = hs.merge_claude_settings(d, "cmd " + hs.HOOK_MARK)
    assert s2 == "unchanged"


def test_rules_embed_path_and_ensure_gitignore(tmp_path: Path):
    text = hs.render_rules("/work/api", "api")
    assert '"/work/api"' in text and "get_context" in text and "remember" in text
    assert "<absolute path" in hs.render_rules(None)
    (tmp_path / ".gitignore").write_text("*.db\n", encoding="utf-8")
    assert hs.ensure_gitignore(tmp_path) is True and hs.ensure_gitignore(tmp_path) is False
    assert "hook.log" in (tmp_path / ".gitignore").read_text(encoding="utf-8")


def test_write_dry_run_touches_nothing(tmp_path: Path):
    out = []
    hs._write(tmp_path / "x" / "f.json", json.dumps({"a": 1}), True, out)
    assert not (tmp_path / "x").exists() and out[0].startswith("[plan]")


def test_command_line_quotes_spaces():
    assert "my python" in hs.command_line(["/opt/my python/bin/python", "-m", "x"])


def test_setup_claude_code_and_antigravity_end_to_end(tmp_path: Path):
    repo = tmp_path / "proj"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    (repo / "pyproject.toml").write_text('[project]\nname = "proj"\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "pyproject.toml"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)

    assert cli_main(["setup", "claude-code", "--root", str(repo), "--dry-run"]) == 0
    assert not (repo / ".mcp.json").exists()

    rc, _ = hs.setup_harness("claude-code", repo, portable=True)
    assert rc == 0
    assert (repo / ".mcp.json").is_file()
    assert (repo / ".claude" / "settings.local.json").is_file()
    assert (repo / ".git" / "hooks" / "post-commit").is_file()
    assert "hook.log" in (repo / ".memorymesh" / ".gitignore").read_text(encoding="utf-8")

    custom_rules = tmp_path / "custom-rules.md"
    assert (
        cli_main(
            [
                "setup",
                "antigravity",
                "--root",
                str(repo),
                "--portable",
                "--no-git-hooks",
                "--rules-path",
                str(custom_rules),
            ]
        )
        == 0
    )
    assert custom_rules.is_file()
    assert str(repo.resolve()) in custom_rules.read_text(encoding="utf-8")
