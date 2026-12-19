"""Unit tests for P5 Track 2 fixes: hooks, doctor, harness, workspace_tools, and predicates."""

from __future__ import annotations

import io
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
import yaml

from memorymesh.capture.hooks import brief, session_start
from memorymesh.cli_doctor import _check_hooks, _check_mcp_wiring, run_doctor
from memorymesh.core.engine import MemoryMesh
from memorymesh.harness.setup import _upsert_claude_md, install_global_skill, render_rules
from memorymesh.mcp_server.workspace_tools import _init_payload

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_session_start_honors_payload_cwd_and_passes_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo_a"
    mm_dir = repo / ".memorymesh"
    mm_dir.mkdir(parents=True)
    db_path = mm_dir / "memory.db"
    db_path.write_bytes(b"")
    (mm_dir / "workspace.toml").write_text(
        '[workspace]\nid = "ws-a"\n',
        encoding="utf-8",
    )

    monkeypatch.delenv("MEMORYMESH_DB", raising=False)
    monkeypatch.setenv("MEMORYMESH_AUTO_INDEX", "1")
    monkeypatch.delenv("MEMORYMESH_CODEBASE_ROOT", raising=False)

    captured: list[list[str]] = []

    def _fake_cli_main(argv: list[str]) -> int:
        captured.append(list(argv))
        return 0

    payload = io.StringIO(json.dumps({"session_id": "s-cwd", "cwd": str(repo)}))
    with (
        mock.patch("sys.stdin", payload),
        mock.patch("memorymesh.cli.main", side_effect=_fake_cli_main),
    ):
        rc = session_start.main()

    assert rc == 0
    assert len(captured) == 1
    argv = captured[0]
    assert argv[0] == "brief"
    assert "--db" in argv
    db_idx = argv.index("--db")
    assert Path(argv[db_idx + 1]).resolve() == db_path.resolve()
    assert "--refresh-codebase" in argv
    rc_idx = argv.index("--refresh-codebase")
    assert Path(argv[rc_idx + 1]).resolve() == repo.resolve()


def test_brief_selects_most_recent_active_entities(tmp_path: Path) -> None:
    db_path = str(tmp_path / "brief_recency.db")
    mm = MemoryMesh(db_path=db_path)
    base_dt = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    try:
        for i in range(15):
            ts = (base_dt + timedelta(days=i)).isoformat().replace("+00:00", "Z")
            mm.remember(
                subject=f"proj-entity-{i:02d}",
                predicate="description",
                value=f"desc-{i:02d}",
                source_class="AUTHORITATIVE_USER",
                source_id="eng-alice",
                occurred_at=ts,
                quote=f"proj-entity-{i:02d} description",
            )
    finally:
        mm.close()

    with mock.patch.object(MemoryMesh, "brief", return_value="OK") as mock_brief:
        out = brief.run_brief(db=db_path)

    assert out == "OK"
    subjects = mock_brief.call_args.kwargs["subjects"]
    assert len(subjects) == 12
    # Most recent 12 should be 14 down to 03 (not oldest 00..11)
    assert subjects[0] == "proj-entity-14"
    assert "proj-entity-00" not in subjects
    assert "proj-entity-01" not in subjects
    assert "proj-entity-02" not in subjects
    assert set(subjects) == {f"proj-entity-{i:02d}" for i in range(3, 15)}


def test_doctor_fails_on_corrupt_mcp_json_and_detects_antigravity(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    home = tmp_path / "home"
    proj.mkdir()
    home.mkdir()

    # Corrupt .mcp.json should fail (not be silently dropped)
    (proj / ".mcp.json").write_text("{corrupt json", encoding="utf-8")
    res_corrupt = _check_mcp_wiring(proj, home)
    assert res_corrupt.status == "fail"
    assert len(res_corrupt.details["errors"]) == 1
    assert res_corrupt.details["errors"][0]["error"] == "invalid_json"
    assert str(proj / ".mcp.json") in res_corrupt.details["errors"][0]["path"]

    # Clean up corrupt file and configure antigravity global mcp_config.json
    (proj / ".mcp.json").unlink()
    ag_cfg = home / ".gemini" / "config" / "mcp_config.json"
    ag_cfg.parent.mkdir(parents=True)
    ag_cfg.write_text(
        json.dumps(
            {
                "mcpServers": {
                    "memorymesh": {
                        "command": "python",
                        "args": ["-m", "memorymesh.mcp_server.server"],
                        "env": {"MEMORYMESH_MCP_PROFILE": "core"},
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    res_ag = _check_mcp_wiring(proj, home)
    assert res_ag.status == "ok"
    assert any(w["harness"] == "antigravity" for w in res_ag.details["wired"])

    # Non-Claude user with git post-merge hook should NOT get missing Claude hook warnings
    hooks_dir = proj / ".git" / "hooks"
    hooks_dir.mkdir(parents=True)
    (hooks_dir / "post-merge").write_text("#!/bin/sh\nmemorymesh update --quiet\n", encoding="utf-8")
    hk = _check_hooks(proj, home)
    assert hk.status == "ok"
    assert hk.details["git_post_merge"] is True
    assert hk.details["missing_claude_events"] == []


def test_predicates_yaml_has_zero_duplicate_aliases() -> None:
    data = yaml.safe_load((REPO_ROOT / "config" / "predicates.yaml").read_text(encoding="utf-8"))
    preds = data.get("predicates") or {}
    seen: dict[str, list[str]] = defaultdict(list)
    for pname, meta in preds.items():
        seen[pname].append(f"CANONICAL:{pname}")
        for alias in (meta.get("aliases") or []):
            seen[alias].append(f"ALIAS_OF:{pname}")

    collisions = {k: v for k, v in seen.items() if len(v) > 1}
    assert not collisions, f"Duplicate predicate names/aliases found: {collisions}"


def test_init_payload_does_not_reference_project_pending() -> None:
    loc = SimpleNamespace(
        project_id="demo",
        ws=SimpleNamespace(workspace_id="ws-demo"),
    )
    with mock.patch("memorymesh.mcp_server.workspace_tools._enrichment_text", return_value="brief"):
        out = _init_payload(loc, None, [])
    assert out["ok"] is True
    assert "project_pending" not in out["next_steps"]
    assert "get_context" in out["next_steps"]
    assert "remember_note" in out["next_steps"]


def test_harness_rules_and_global_mcp_env_omit_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rules = render_rules("/work/demo", "demo")
    assert "remember_note" in rules
    assert "trivial single-line" in rules

    claude_md = tmp_path / "CLAUDE.md"
    assert _upsert_claude_md(claude_md) == "added"
    assert "remember_note" in claude_md.read_text(encoding="utf-8")

    monkeypatch.setenv("MEMORYMESH_HOME", str(tmp_path / ".memorymesh"))
    rc, _ = install_global_skill("antigravity", home_override=tmp_path)
    assert rc == 0
    ag_cfg = json.loads(
        (tmp_path / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8")
    )
    env = ag_cfg["mcpServers"]["memorymesh"]["env"]
    assert "MEMORYMESH_DB" not in env
    assert env["MEMORYMESH_AGENT_ID"] == "antigravity@local"
