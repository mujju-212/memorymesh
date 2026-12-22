"""Unit tests for P15 Harness, CLI, Config & Packaging fixes (W6)."""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from memorymesh.cli import build_parser, cmd_watch, main as cli_main
from memorymesh.cli_doctor import LOCAL_HARNESS_AGENTS, _check_hooks, _check_mcp_wiring, run_doctor
from memorymesh.cli_harness import cmd_setup
from memorymesh.cli_prune import run_prune
from memorymesh.core.engine import MemoryMesh
from memorymesh.harness import ops as harness_ops
from memorymesh.harness.setup import install_global_skill, setup_harness
from memorymesh.locate import NoWorkspace

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def test_agents_yaml_registers_missing_local_and_http_agents() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "agents.yaml").read_text(encoding="utf-8"))
    agents = data["agents"]
    for name in ("vscode@local", "opencode@local", "zed@local", "cline@local", "mcp-http@local"):
        assert name in agents
        assert agents[name]["max_trust"] == 0.80
        assert agents[name]["can_resolve"] is False
        assert "VERIFIED_TOOL" in agents[name]["allowed_source_classes"]


def test_aliases_yaml_removes_generic_api_and_gateway_aliases() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "aliases.yaml").read_text(encoding="utf-8"))
    gw = data["entities"]["api-gateway"]
    aliases = [a.lower() for a in (gw.get("aliases") or [])]
    assert "api" not in aliases
    assert "gateway" not in aliases


def test_pyproject_all_extra_includes_treesitter() -> None:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    all_deps = data["project"]["optional-dependencies"]["all"]
    assert any(d.startswith("tree-sitter>=") for d in all_deps)
    assert any(d.startswith("tree-sitter-language-pack>=") for d in all_deps)


def test_skill_md_documents_13_tools_and_retract_claim() -> None:
    text = (REPO_ROOT / "integrations" / "skill" / "SKILL.md").read_text(encoding="utf-8")
    assert "core` — 13 tools" in text
    assert "| `retract_claim` |" in text


def test_doctor_local_agents_and_new_harness_mcp_keys(tmp_path: Path) -> None:
    for agent in ("vscode@local", "opencode@local", "zed@local", "cline@local"):
        assert agent in LOCAL_HARNESS_AGENTS

    target = tmp_path / "proj"
    home = tmp_path / "home"
    (target / ".vscode").mkdir(parents=True)
    (target / ".vscode" / "mcp.json").write_text(
        json.dumps({"servers": {"memorymesh": {"command": sys.executable, "args": ["-m", "memorymesh.mcp_server.server"]}}}),
        encoding="utf-8",
    )
    (target / "opencode.json").write_text(
        json.dumps({"mcp": {"memorymesh": {"command": [sys.executable, "-m", "memorymesh.mcp_server.server"]}}}),
        encoding="utf-8",
    )
    (target / ".zed").mkdir(parents=True)
    (target / ".zed" / "settings.json").write_text(
        json.dumps({"context_servers": {"memorymesh": {"command": {"path": sys.executable, "args": ["-m", "memorymesh.mcp_server.server"]}}}}),
        encoding="utf-8",
    )
    (home / ".cline").mkdir(parents=True)
    (home / ".cline" / "mcp_settings.json").write_text(
        json.dumps({"mcpServers": {"memorymesh": {"command": sys.executable, "args": ["-m", "memorymesh.mcp_server.server"]}}}),
        encoding="utf-8",
    )

    res = _check_mcp_wiring(target, home)
    assert res.status == "ok"
    harnesses = {w["harness"] for w in res.details["wired"]}
    assert {"vscode", "opencode", "zed", "cline"}.issubset(harnesses)


def test_doctor_fails_on_nonexistent_mcp_command(tmp_path: Path) -> None:
    target = tmp_path / "proj"
    home = tmp_path / "home"
    target.mkdir()
    home.mkdir()
    (target / ".mcp.json").write_text(
        json.dumps({"mcpServers": {"memorymesh": {"command": "/nonexistent/python99", "args": []}}}),
        encoding="utf-8",
    )
    res = _check_mcp_wiring(target, home)
    assert res.status == "fail"
    assert len(res.details["broken_commands"]) == 1
    assert res.details["broken_commands"][0]["command"] == "/nonexistent/python99"


def test_doctor_checks_gemini_hooks_and_missing_target(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist"
    rep = run_doctor(missing, home_override=tmp_path / "home")
    assert rep["ok"] is False
    assert rep["status"] == "fail"
    assert rep["checks"][0]["name"] == "target"

    target = tmp_path / "proj"
    home = tmp_path / "home"
    (target / ".gemini").mkdir(parents=True)
    (home / ".gemini").mkdir(parents=True)
    (target / ".gemini" / "settings.json").write_text(
        json.dumps(
            {
                "mcpServers": {"memorymesh": {"command": sys.executable}},
                "hooks": {
                    "SessionStart": [{"hooks": [{"command": "python -m memorymesh.capture.hooks.hook_cli"}]}],
                    "PreCompress": [{"hooks": [{"command": "python -m memorymesh.capture.hooks.pre_compact"}]}],
                },
            }
        ),
        encoding="utf-8",
    )
    (home / ".gemini" / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "SessionEnd": [{"hooks": [{"command": "python -m memorymesh.capture.hooks.stop"}]}],
                }
            }
        ),
        encoding="utf-8",
    )
    res = _check_hooks(target, home)
    assert res.status == "ok"
    assert res.details["gemini_local"] == ["SessionStart", "PreCompress"]
    assert res.details["gemini_global"] == ["SessionEnd"]
    assert res.details["missing_gemini_events"] == []


def test_prune_evaluates_context_ttl_days(tmp_path: Path) -> None:
    db = tmp_path / "mem.db"
    mm = MemoryMesh(db_path=str(db))
    try:
        mm.remember(
            subject="proj",
            predicate="temp_flag",
            value="on",
            quote="temp_flag is on for 2 days",
            valid_from="2026-01-01T00:00:00Z",
            context={"ttl_days": 2},
        )
        mm.remember(
            subject="proj",
            predicate="long_flag",
            value="on",
            quote="long_flag is on for 30 days",
            valid_from="2026-01-01T00:00:00Z",
            context={"ttl_days": 30},
        )
    finally:
        mm.close()

    from datetime import datetime, timezone

    cutoff = datetime(2026, 1, 10, 0, 0, 0, tzinfo=timezone.utc)
    res = run_prune(db_path=str(db), now=cutoff)
    assert res["expired_count"] == 1
    assert res["pruned_count"] == 1
    assert res["expired"][0]["predicate"].endswith("temp_flag")
    assert res["expired"][0]["expires_at"] == "2026-01-03T00:00:00Z"


def test_ops_bootstrap_honors_memorymesh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mm_home = tmp_path / "unified_home"
    repo = mm_home / "repo"
    repo.mkdir(parents=True)
    monkeypatch.setenv("MEMORYMESH_HOME", str(mm_home))

    calls: list[tuple[list[str], Path]] = []

    def fake_run_cli(args, cwd, timeout=30, env_extra=None):
        calls.append((list(args), Path(cwd)))
        return SimpleNamespace(ok=True, code=0, out="", err="", data=None, tail=lambda: "")

    sentinel = object()
    with (
        patch.object(harness_ops, "run_cli", side_effect=fake_run_cli),
        patch.object(harness_ops, "locate", return_value=sentinel),
    ):
        ready = harness_ops.Ready(None)
        loc = harness_ops._bootstrap(repo, NoWorkspace("no ws"), ready)

    assert loc is sentinel
    assert calls[0][0] == ["workspace", "init"]
    assert calls[0][1] == mm_home.resolve()
    assert calls[1][0] == ["project", "add", str(repo.resolve())]


def test_gemini_local_setup_wires_lifecycle_hooks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.delenv("MEMORYMESH_HOME", raising=False)
    code, lines = setup_harness("gemini-cli", proj, git_hooks=False, capture_hooks=True)
    assert code == 0
    settings = json.loads((proj / ".gemini" / "settings.json").read_text(encoding="utf-8"))
    hooks = settings["hooks"]
    assert "SessionStart" in hooks
    assert "PreCompress" in hooks
    assert "SessionEnd" in hooks


def test_install_global_skill_portable_and_cli_forwarding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    mm_home = tmp_path / "mm_home"
    monkeypatch.setenv("MEMORYMESH_HOME", str(mm_home))
    code, _ = install_global_skill("claude-code", home_override=home, portable=True)
    assert code == 0
    cfg = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    assert cfg["mcpServers"]["memorymesh"]["command"] == "python"

    captured: dict[str, object] = {}

    def fake_install(harness, **kwargs):
        captured["harness"] = harness
        captured.update(kwargs)
        return 0, ["ok"]

    ns = SimpleNamespace(
        harness="claude-code",
        global_skill=True,
        portable=True,
        dry_run=True,
        force_config=False,
        no_capture_hooks=False,
        full_tools=False,
        disable_native_memory=False,
    )
    with patch("memorymesh.cli_harness.install_global_skill", side_effect=fake_install):
        assert cmd_setup(ns) == 0
    assert captured["portable"] is True


def test_cli_ux_aliases_json_flag_impact_mcp_and_errors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = str(tmp_path / "cli.db")
    assert cli_main(["disputes", "--db", db]) == 0
    assert cli_main(["recall", "--db", db, "--json"]) == 0
    assert cli_main(["ask", "--db", db, "--json", "what is the db port?"]) == 0

    # Top-level impact delegates cleanly
    with patch("memorymesh.cli_phase5.cmd_graph_impact", return_value=0) as mock_imp:
        assert cli_main(["impact", "pkg/mod.py", "--db", db]) == 0
        assert mock_imp.call_count == 1

    # Top-level mcp delegates cleanly and propagates --profile / --db
    with patch("memorymesh.mcp_server.server.main", return_value=None) as mock_mcp:
        assert cli_main(["mcp", "--profile", "full", "--db", db]) == 0
        assert mock_mcp.call_count == 1

    # resolve / retract / retract-claim return exit 2 with stderr message on ValueError
    for argv in (
        ["resolve", "--db", db, "--agent-id", "admin@local", "--winner", "c1", "--losers", "c2", "--reason", "r"],
        ["retract", "--db", db, "--agent-id", "admin@local", "--episode-id", "missing-ep", "--reason", "r"],
        ["retract-claim", "--db", db, "--agent-id", "admin@local", "--claim-id", "missing-c", "--reason", "r"],
    ):
        rc = cli_main(argv)
        err = capsys.readouterr().err
        assert rc == 2
        assert "error:" in err


def test_cmd_watch_counts_unique_changed_paths(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    f = proj / "a.py"
    f.write_text("x = 1\n", encoding="utf-8")

    fake_loc = SimpleNamespace(project_id="proj", project_dir=proj, db_path=str(tmp_path / "w.db"))
    snaps = iter([["a.py"], ["a.py"]])
    mtimes = iter([100.0, 200.0])

    orig_stat = Path.stat

    def fake_stat(self, *args, **kwargs):
        if self == f:
            return SimpleNamespace(st_mtime=next(mtimes))
        return orig_stat(self, *args, **kwargs)

    fake_cg = SimpleNamespace(build_project=lambda pid, pdir: {"nodes": 1, "edges": 0})
    args = SimpleNamespace(path=str(proj), project="proj", interval=0.0, once=True, max_cycles=1)
    with (
        patch("memorymesh.locate.locate", return_value=fake_loc),
        patch("memorymesh.scan.walker.list_project_files", side_effect=lambda *a, **k: next(snaps)),
        patch.object(Path, "stat", fake_stat),
        patch("memorymesh.scan.update.update_project", return_value=None),
        patch("memorymesh.codegraph.store.CodeGraphStore", return_value=fake_cg),
        patch("time.sleep", return_value=None),
    ):
        assert cmd_watch(args) == 0

    out = capsys.readouterr().out
    assert "Detected 1 file change(s)" in out
