"""Unit tests for P11 Track 2: 4 new harnesses (+ aliases) and ecosystem-scoped manifest predicates."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest import mock

import pytest
import yaml

from memorymesh.cli import main as cli_main
from memorymesh.core.engine import MemoryMesh
from memorymesh.harness.setup import (
    HARNESSES,
    SUPPORTED_HARNESSES,
    install_global_skill,
    resolve_harness,
    setup_harness,
)
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.model import ScanCtx
from memorymesh.scan.scanners.package_json import scan_package_json
from memorymesh.scan.verify import verify_project

REPO_ROOT = Path(__file__).resolve().parents[2]


def _fake_loc(proj: Path):
    fake_loc = mock.MagicMock()
    fake_loc.project_id = "demo-proj"
    fake_loc.project_dir = proj
    fake_loc.ws.workspace_id = "ws-demo"
    fake_loc.ws.mm_dir = proj / ".memorymesh"
    fake_loc.ws.mm_dir.mkdir(parents=True, exist_ok=True)
    return fake_loc


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)


def test_harnesses_and_aliases_registered() -> None:
    for h in ("vscode", "opencode", "zed", "cline"):
        assert h in HARNESSES
        assert h in SUPPORTED_HARNESSES
    assert resolve_harness("copilot") == "vscode"
    assert resolve_harness("roo") == "cline"
    assert resolve_harness("vscode") == "vscode"


def test_vscode_and_copilot_alias_project_and_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
    home = tmp_path / "home"
    home.mkdir()

    # Pre-populate global MCP config with another server
    gmcp = home / ".config" / "Code" / "User" / "mcp.json"
    gmcp.parent.mkdir(parents=True)
    gmcp.write_text(
        json.dumps({"servers": {"other": {"type": "stdio", "command": "other-mcp"}}, "inputs": []}),
        encoding="utf-8",
    )
    ginstr = home / ".copilot" / "copilot-instructions.md"
    ginstr.parent.mkdir(parents=True)
    ginstr.write_text("# Existing instructions\nUse strict types.\n", encoding="utf-8")

    rc, _ = install_global_skill("copilot", home_override=home)
    assert rc == 0
    data = json.loads(gmcp.read_text(encoding="utf-8"))
    assert "other" in data["servers"]
    assert data["inputs"] == []
    entry = data["servers"]["memorymesh"]
    assert entry["type"] == "stdio"
    assert entry["env"]["MEMORYMESH_MCP_PROFILE"] == "core"
    assert entry["env"]["MEMORYMESH_AGENT_ID"] == "vscode@local"

    instr_text = ginstr.read_text(encoding="utf-8")
    assert "Use strict types." in instr_text
    assert "<!-- memorymesh:start -->" in instr_text

    # Idempotent second run
    rc2, lines2 = install_global_skill("vscode", home_override=home)
    assert rc2 == 0
    assert any("unchanged" in ln for ln in lines2)

    # Project-local setup
    proj = tmp_path / "proj-vscode"
    proj.mkdir()
    with mock.patch("memorymesh.harness.setup.locate", return_value=_fake_loc(proj)):
        rc3, _ = setup_harness("vscode", proj, git_hooks=False)
    assert rc3 == 0
    pmcp = json.loads((proj / ".vscode" / "mcp.json").read_text(encoding="utf-8"))
    assert pmcp["servers"]["memorymesh"]["type"] == "stdio"
    assert pmcp["servers"]["memorymesh"]["env"]["MEMORYMESH_MCP_PROFILE"] == "core"
    assert pmcp["servers"]["memorymesh"]["env"]["MEMORYMESH_AGENT_ID"] == "vscode@local"
    assert (proj / ".github" / "copilot-instructions.md").is_file()


def test_opencode_project_and_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
    home = tmp_path / "home"
    gcfg = home / ".config" / "opencode" / "opencode.json"
    gcfg.parent.mkdir(parents=True)
    gcfg.write_text(
        json.dumps({"theme": "dark", "mcp": {"existing": {"type": "local", "command": ["x"]}}}),
        encoding="utf-8",
    )

    rc, _ = install_global_skill("opencode", home_override=home)
    assert rc == 0
    data = json.loads(gcfg.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert "existing" in data["mcp"]
    entry = data["mcp"]["memorymesh"]
    assert entry["type"] == "local"
    assert isinstance(entry["command"], list) and "memorymesh.mcp_server.server" in entry["command"]
    assert entry["environment"]["MEMORYMESH_MCP_PROFILE"] == "core"
    assert entry["environment"]["MEMORYMESH_AGENT_ID"] == "opencode@local"
    assert (home / ".config" / "opencode" / "AGENTS.md").is_file()

    # Idempotent
    rc2, lines2 = install_global_skill("opencode", home_override=home)
    assert rc2 == 0
    assert any("unchanged" in ln for ln in lines2)

    # Project-local
    proj = tmp_path / "proj-opencode"
    proj.mkdir()
    with mock.patch("memorymesh.harness.setup.locate", return_value=_fake_loc(proj)):
        rc3, _ = setup_harness("opencode", proj, git_hooks=False)
    assert rc3 == 0
    pdata = json.loads((proj / "opencode.json").read_text(encoding="utf-8"))
    assert pdata["mcp"]["memorymesh"]["type"] == "local"
    assert pdata["mcp"]["memorymesh"]["environment"]["MEMORYMESH_AGENT_ID"] == "opencode@local"
    assert (proj / "AGENTS.md").is_file()


def test_zed_project_and_global_preserves_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
    home = tmp_path / "home"
    gsettings = home / ".config" / "zed" / "settings.json"
    gsettings.parent.mkdir(parents=True)
    gsettings.write_text(
        json.dumps(
            {
                "theme": "One Dark",
                "buffer_font_size": 14,
                "context_servers": {"other": {"command": {"path": "other", "args": []}}},
            }
        ),
        encoding="utf-8",
    )

    rc, _ = install_global_skill("zed", home_override=home)
    assert rc == 0
    data = json.loads(gsettings.read_text(encoding="utf-8"))
    assert data["theme"] == "One Dark"
    assert data["buffer_font_size"] == 14
    assert "other" in data["context_servers"]
    cmd = data["context_servers"]["memorymesh"]["command"]
    assert "path" in cmd and isinstance(cmd["args"], list)
    assert cmd["env"]["MEMORYMESH_MCP_PROFILE"] == "core"
    assert cmd["env"]["MEMORYMESH_AGENT_ID"] == "zed@local"

    # Idempotent
    rc2, lines2 = install_global_skill("zed", home_override=home)
    assert rc2 == 0
    assert any("unchanged" in ln for ln in lines2)

    # Project-local
    proj = tmp_path / "proj-zed"
    proj.mkdir()
    psettings = proj / ".zed" / "settings.json"
    psettings.parent.mkdir(parents=True)
    psettings.write_text(json.dumps({"tab_size": 2}), encoding="utf-8")
    with mock.patch("memorymesh.harness.setup.locate", return_value=_fake_loc(proj)):
        rc3, _ = setup_harness("zed", proj, git_hooks=False)
    assert rc3 == 0
    pdata = json.loads(psettings.read_text(encoding="utf-8"))
    assert pdata["tab_size"] == 2
    assert pdata["context_servers"]["memorymesh"]["command"]["env"]["MEMORYMESH_AGENT_ID"] == "zed@local"


def test_cline_and_roo_alias_project_and_global(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
    home = tmp_path / "home"
    gmcp = home / ".cline" / "mcp_settings.json"
    gmcp.parent.mkdir(parents=True)
    gmcp.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")

    rc, _ = install_global_skill("roo", home_override=home)
    assert rc == 0
    data = json.loads(gmcp.read_text(encoding="utf-8"))
    assert "other" in data["mcpServers"]
    entry = data["mcpServers"]["memorymesh"]
    assert entry["env"]["MEMORYMESH_MCP_PROFILE"] == "core"
    assert entry["env"]["MEMORYMESH_AGENT_ID"] == "cline@local"
    assert (home / ".cline" / "rules" / "memorymesh.md").is_file()

    # Idempotent
    rc2, lines2 = install_global_skill("cline", home_override=home)
    assert rc2 == 0
    assert any("unchanged" in ln for ln in lines2)

    # Project-local via CLI
    proj = tmp_path / "proj-cline"
    _init_git_repo(proj)
    (proj / "package.json").write_text('{"name": "cli-test", "version": "1.0.0"}\n', encoding="utf-8")
    subprocess.run(["git", "-C", str(proj), "add", "package.json"], check=True)
    subprocess.run(["git", "-C", str(proj), "commit", "-q", "-m", "init"], check=True)
    assert cli_main(["setup", "roo", "--root", str(proj), "--no-git-hooks"]) == 0
    pdata = json.loads((proj / ".roo" / "mcp.json").read_text(encoding="utf-8"))
    assert pdata["mcpServers"]["memorymesh"]["env"]["MEMORYMESH_AGENT_ID"] == "cline@local"
    assert (proj / ".clinerules" / "memorymesh.md").is_file()


def test_predicates_yaml_registers_manifest_predicates() -> None:
    cfg = yaml.safe_load((REPO_ROOT / "config" / "predicates.yaml").read_text(encoding="utf-8"))
    preds = cfg["predicates"]
    assert preds["manifest_name"] == {"cardinality": "single", "type": "string"}
    assert preds["manifest_version"] == {"cardinality": "single", "type": "string"}


def test_package_json_scanner_emits_manifest_name_and_version() -> None:
    text = '{\n  "name": "my-node-app",\n  "version": "2.3.4",\n  "dependencies": {"react": "^18.2.0"}\n}\n'
    findings = scan_package_json(text, ScanCtx("app", "package.json"))
    by_key = {(f.local, f.predicate): f.value for f in findings}
    assert by_key[("manifest.npm", "manifest_name")] == "my-node-app"
    assert by_key[("manifest.npm", "manifest_version")] == "2.3.4"
    assert by_key[("dep.npm:react", "dependency_spec")] == "^18.2.0"


def test_pure_nodejs_repo_records_manifest_and_verifies_ok(tmp_path: Path) -> None:
    repo = tmp_path / "nodeapp"
    repo.mkdir()
    (repo / "package.json").write_text(
        '{\n  "name": "pure-node-app",\n  "version": "1.2.3",\n  "dependencies": {"express": "^4.19.0"}\n}\n',
        encoding="utf-8",
    )

    init_project(
        InitOptions(
            path=str(repo),
            project_id="nodeapp",
            init_workspace_if_missing=True,
            include_codebase=False,
        )
    )

    mm = MemoryMesh(db_path=str(repo / ".memorymesh" / "memory.db"))
    try:
        facts = {(f["entity_id"], f["predicate"]): f["value"] for f in mm.store.list_facts() if f["status"] == "ACTIVE"}
        assert facts[("project:nodeapp/manifest.npm", "manifest_name")] == "pure-node-app"
        assert facts[("project:nodeapp/manifest.npm", "manifest_version")] == "1.2.3"

        report = verify_project(repo, "nodeapp", mm)
        assert report.open_disputes == 0
        assert report.drifts == []
        assert report.ok is True
    finally:
        mm.close()


def test_polyglot_repo_tracks_both_python_and_npm_names_with_zero_disputes(tmp_path: Path) -> None:
    repo = tmp_path / "poly"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "poly-backend"\nversion = "0.2.0"\n',
        encoding="utf-8",
    )
    (repo / "package.json").write_text(
        '{\n  "name": "poly-frontend",\n  "version": "3.1.0",\n  "dependencies": {"react": "^18.2.0"}\n}\n',
        encoding="utf-8",
    )

    init_project(
        InitOptions(
            path=str(repo),
            project_id="poly",
            init_workspace_if_missing=True,
            include_codebase=False,
        )
    )

    mm = MemoryMesh(db_path=str(repo / ".memorymesh" / "memory.db"))
    try:
        disputed = [f for f in mm.store.list_facts() if f["status"] == "DISPUTED"]
        assert disputed == []

        facts = {(f["entity_id"], f["predicate"]): f["value"] for f in mm.store.list_facts() if f["status"] == "ACTIVE"}
        assert facts[("project:poly", "project_name")] == "poly-backend"
        assert facts[("project:poly", "project_version")] == "0.2.0"
        assert facts[("project:poly/manifest.npm", "manifest_name")] == "poly-frontend"
        assert facts[("project:poly/manifest.npm", "manifest_version")] == "3.1.0"

        report = verify_project(repo, "poly", mm)
        assert report.open_disputes == 0
        assert report.drifts == []
        assert report.ok is True
    finally:
        mm.close()
