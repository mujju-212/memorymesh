"""Tests for the packaged `memorymesh` CLI entry point (plan Phase 0)."""

import json
import subprocess
import sys

import pytest

from memorymesh.cli import build_parser, main


def test_parser_has_all_subcommands():
    parser = build_parser()
    help_text = parser.format_help()
    for cmd in ["brief", "capture", "ingest", "hub", "sync", "demo-seed", "ui",
                "recall", "remember", "history", "explain", "list-disputes"]:
        assert cmd in help_text


@pytest.mark.parametrize("cmd", ["brief", "capture", "ingest", "hub", "sync", "demo-seed", "ui",
                                 "recall", "remember", "history", "explain", "list-disputes"])
def test_subcommand_help_exits_zero(cmd):
    with pytest.raises(SystemExit) as exc:
        main([cmd, "--help"])
    assert exc.value.code == 0


def test_brief_output_has_recall_tag(tmp_path):
    db = str(tmp_path / "b.db")
    rc = main(["remember", "--db", db, "--subject", "Server A",
               "--predicate", "python_version", "--value", "3.12",
               "--quote", "Server A migrated to Python 3.12 in prod."])
    assert rc == 0
    from memorymesh.capture.hooks.brief import run_brief
    out = run_brief(db=db, subjects=["Server A"], env=None, max_tokens=800)
    assert "RECALLED_CONTENT" in out
    assert "Server A.python_version = 3.12" in out


def test_capture_is_idempotent(tmp_path, capsys):
    db = str(tmp_path / "c.db")
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        '{"role":"user","text":"Server A migrated to Python 3.12 in prod.","source_id":"ci-bot","occurred_at":"2026-12-02T10:00:00Z"}\n'
        '{"role":"assistant","text":"Noted."}\n',
        encoding="utf-8",
    )
    rc1 = main(["capture", "--db", db, "--session", "s1", "--transcript", str(transcript)])
    rc2 = main(["capture", "--db", db, "--session", "s1", "--transcript", str(transcript)])
    assert rc1 == 0 and rc2 == 0

    from memorymesh.core.store import MemoryStore
    store = MemoryStore(db)
    n = store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    store.close()
    # run1 and run2 must produce identical event sets (content-addressed dedup)
    assert n == 2  # 1 episode + 1 claim; assistant turn skipped; second run deduped


def test_module_invocation_help():
    proc = subprocess.run(
        [sys.executable, "-m", "memorymesh.cli", "--help"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0
    assert "memorymesh" in proc.stdout


def test_brief_respects_workspace_project_scope(tmp_path, monkeypatch, capsys):
    from memorymesh.scan.init import InitOptions, init_project
    from memorymesh.workspace import init_workspace

    ws = init_workspace(tmp_path, "ws")
    pa = tmp_path / "svc-a"
    pb = tmp_path / "svc-b"
    pa.mkdir()
    pb.mkdir()
    (pa / "pyproject.toml").write_text('[project]\nname = "svc-a"\nrequires-python = ">=3.11"\n', encoding="utf-8")
    (pb / "pyproject.toml").write_text('[project]\nname = "svc-b"\nrequires-python = ">=3.12"\n', encoding="utf-8")
    init_project(InitOptions(path=pa, project_id="svc-a"))
    init_project(InitOptions(path=pb, project_id="svc-b"))

    monkeypatch.chdir(ws.root)
    assert main(["brief", "--project", "svc-a", "--scope", "project", "--subjects", "project:svc-a", "project:svc-b"]) == 0
    out = capsys.readouterr().out
    assert "3.11" in out
    assert "3.12" not in out
