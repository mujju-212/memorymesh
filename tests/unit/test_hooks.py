"""Tests for the Claude Code hook wrappers (plan Phase 2).

Hooks must never block the harness: synthetic payloads on stdin, exit 0,
and capture actually lands in the DB (idempotently).
"""

import io
import json
import os
from contextlib import redirect_stdout
from unittest import mock

from memorymesh.capture.hooks import pre_compact, session_start
from memorymesh.core.store import MemoryStore


def test_session_start_prints_brief_and_exits_zero(tmp_path, monkeypatch, capsys):
    db = str(tmp_path / "h.db")
    monkeypatch.setenv("MEMORYMESH_DB", db)
    payload = io.StringIO(json.dumps({"session_id": "s1"}))
    with mock.patch("sys.stdin", payload):
        rc = session_start.main()
    assert rc == 0
    out = capsys.readouterr().out
    assert "RECALLED_CONTENT" in out


def test_session_start_survives_garbage_stdin(monkeypatch, capsys):
    monkeypatch.setenv("MEMORYMESH_DB", ":memory:")
    with mock.patch("sys.stdin", io.StringIO("not json{{{")):
        rc = session_start.main()
    assert rc == 0  # never blocks the harness


def test_pre_compact_captures_transcript(tmp_path, monkeypatch):
    db = str(tmp_path / "h.db")
    monkeypatch.setenv("MEMORYMESH_DB", db)
    transcript = tmp_path / "t.jsonl"
    transcript.write_text(
        '{"role":"user","text":"Server A migrated to Python 3.12 in prod.","source_id":"ci-bot","occurred_at":"2026-12-02T10:00:00Z"}\n',
        encoding="utf-8",
    )
    payload = io.StringIO(json.dumps({
        "session_id": "s9",
        "transcript_path": str(transcript),
    }))
    with mock.patch("sys.stdin", payload):
        rc = pre_compact.main()
    assert rc == 0
    store = MemoryStore(db)
    n = store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    store.close()
    assert n == 2  # 1 episode + 1 claim

    # second run: idempotent, still exit 0
    with mock.patch("sys.stdin", io.StringIO(json.dumps({"session_id": "s9", "transcript_path": str(transcript)}))):
        assert pre_compact.main() == 0
    store = MemoryStore(db)
    n2 = store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    store.close()
    assert n2 == n


def test_pre_compact_no_transcript_path_exits_zero(monkeypatch, capsys):
    monkeypatch.setenv("MEMORYMESH_DB", ":memory:")
    with mock.patch("sys.stdin", io.StringIO(json.dumps({"session_id": "s1"}))):
        rc = pre_compact.main()
    assert rc == 0
    assert "skipping" in capsys.readouterr().err
