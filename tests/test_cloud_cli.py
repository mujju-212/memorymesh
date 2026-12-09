"""Tests for memorymesh.cli_cloud, solo-hub bearer mode, and two-clone dedup."""
from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from memorymesh import cli_cloud as cc
from memorymesh.cli import main as cli_main
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, SourceClass
from memorymesh.core.hashing import compute_event_id
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.sync.client import SyncClient
from memorymesh.sync.hub import create_hub_app


def test_config_roundtrip_and_url_validation(tmp_path: Path):
    cc.write_hub_url(tmp_path, "https://hub.example.com:8765")
    assert cc.read_hub_url(tmp_path) == "https://hub.example.com:8765"
    assert "token" in (tmp_path / "sync.toml").read_text(encoding="utf-8").lower()
    assert cc.validate_hub_url(" http://localhost:8765/ ") == "http://localhost:8765"
    for bad in ("ftp://x", "hub.example.com", "http://"):
        with pytest.raises(ValueError):
            cc.validate_hub_url(bad)
    assert cc.is_insecure_remote("http://10.0.0.5:1") and not cc.is_insecure_remote(
        "http://localhost:1"
    )


def test_flag_picking():
    help_text = "usage: memorymesh sync [--hub-url URL] [--token TOKEN] [--dry-run]"
    assert cc.pick_flag(help_text, cc.HUB_FLAGS) == "--hub-url"
    assert cc.build_sync_argv(help_text, "http://h", "t") == [
        "sync",
        "--hub-url",
        "http://h",
        "--token",
        "t",
    ]
    env_help = "usage: sync [--hub URL]\n  token from MEMORYMESH_HUB_TOKEN"
    assert cc.build_sync_argv(env_help, "http://h", "t") == ["sync", "--hub", "http://h"]
    with pytest.raises(cc.SyncMismatch):
        cc.build_sync_argv("usage: sync [--foo]", "http://h", "t")


def test_real_sync_help_flag_detection(tmp_path: Path, monkeypatch, capsys):
    proj = tmp_path / "p"
    proj.mkdir()
    (proj / "pyproject.toml").write_text('[project]\nname = "p"\n', encoding="utf-8")
    init_project(InitOptions(path=proj, project_id="p"))
    monkeypatch.chdir(proj)
    monkeypatch.setenv("MEMORYMESH_HUB_TOKEN", "super-secret-token")

    assert cli_main(["cloud", "set-hub", "http://127.0.0.1:8765"]) == 0
    capsys.readouterr()
    assert cli_main(["cloud", "sync", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would sync" in out and "http://127.0.0.1:8765" in out
    assert "super-secret-token" not in out


def test_fetch_policy_sends_bearer_token():
    seen = []

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            body = json.dumps({"policy_version": "abc"}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        code, body = cc.fetch_policy(f"http://127.0.0.1:{srv.server_port}", "tok")
    finally:
        srv.shutdown()
    assert code == 200 and body == {"policy_version": "abc"}
    assert seen == [("/v1/policy", "Bearer tok")]
    assert cc.fetch_policy("http://127.0.0.1:9", None, timeout=1)[0] == 0


def test_solo_hub_auth_and_two_clone_dedup_sync(tmp_path: Path):
    origin = tmp_path / "origin"
    origin.mkdir()
    subprocess.run(["git", "-C", str(origin), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(origin), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(origin), "config", "user.name", "Tester"], check=True)
    (origin / "pyproject.toml").write_text(
        '[project]\nname = "syncpkg"\nrequires-python = ">=3.11"\n', encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(origin), "add", "pyproject.toml"], check=True)
    subprocess.run(["git", "-C", str(origin), "commit", "-q", "-m", "init"], check=True)

    clone_a = tmp_path / "clone_a"
    clone_b = tmp_path / "clone_b"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone_a)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(clone_b)], check=True)

    rep_a = init_project(InitOptions(path=clone_a, project_id="syncpkg"))
    rep_b = init_project(InitOptions(path=clone_b, project_id="syncpkg"))
    assert rep_a.db_path and rep_b.db_path

    app, hub_mm = create_hub_app(":memory:", solo_token="solo-secret")
    tc = TestClient(app)
    try:
        # Unauthenticated / bad token rejected
        assert tc.get("/v1/policy").status_code == 401
        assert tc.get("/v1/policy", headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert tc.get("/v1/policy", headers={"Authorization": "Bearer solo-secret"}).status_code == 200

        # Non-admin claim cannot assert SYSTEM_OF_RECORD even in solo mode
        bad_ep = {
            "raw_text": "foo",
            "agent_id": "antigravity@laptop",
            "source_id": "cli",
            "source_class": SourceClass.SYSTEM_OF_RECORD.value,
            "role": "TOOL_OUTPUT",
            "occurred_at": "2026-06-01T00:00:00Z",
        }
        bad = tc.post(
            "/v1/push",
            json={
                "agent_id": "antigravity@laptop",
                "events": [
                    {
                        "event_id": compute_event_id(EventKind.EPISODE, bad_ep),
                        "kind": "EPISODE",
                        "payload": bad_ep,
                        "agent_id": "antigravity@laptop",
                        "recorded_at": "2026-06-01T00:00:00Z",
                    }
                ],
            },
            headers={"Authorization": "Bearer solo-secret"},
        )
        assert bad.status_code == 200
        assert bad.json()["rejected"][0]["reason"] == "source_class_not_allowed"

        # Two clones sync scanner@memorymesh events and dedup cleanly
        mm_a = MemoryMesh(rep_a.db_path)
        mm_b = MemoryMesh(rep_b.db_path)
        try:
            ca = SyncClient(mm_a, "http://testserver", "claude-code@laptop", token="solo-secret", client=tc)
            cb = SyncClient(mm_b, "http://testserver", "claude-code@laptop", token="solo-secret", client=tc)
            sa = ca.sync()
            assert len(sa["push"]["accepted_ids"]) > 0
            assert sa["push"]["rejected"] == []

            sb = cb.sync()
            assert len(sb["push"]["duplicate_ids"]) == len(sa["push"]["accepted_ids"])
            assert sb["push"]["accepted_ids"] == []
            ca.close()
            cb.close()
        finally:
            mm_a.close()
            mm_b.close()

        repo_root = Path(__file__).resolve().parents[1]
        script = repo_root / "memorymesh" / "scripts" / "compare_events.py"
        if not script.is_file():
            script = repo_root / "scripts" / "compare_events.py"
        cmp_res = subprocess.run(
            [sys.executable, str(script), rep_a.db_path, rep_b.db_path],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "only-A: 0  only-B: 0" in cmp_res.stdout
    finally:
        hub_mm.close()


def test_cloud_commands_work_from_multi_project_workspace_root(tmp_path: Path, monkeypatch, capsys):
    from memorymesh.workspace import init_workspace

    ws = init_workspace(tmp_path, "multi")
    for name in ("svc-a", "svc-b"):
        p = tmp_path / name
        p.mkdir()
        (p / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n', encoding="utf-8")
        init_project(InitOptions(path=p, project_id=name))

    monkeypatch.chdir(ws.root)
    monkeypatch.setenv("MEMORYMESH_HUB_TOKEN", "multi-secret")

    assert cli_main(["cloud", "set-hub", "http://127.0.0.1:8765"]) == 0
    capsys.readouterr()
    assert cli_main(["cloud", "sync", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would sync" in out and "http://127.0.0.1:8765" in out
    assert "multi-secret" not in out
