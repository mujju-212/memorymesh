"""Tests for memorymesh.scan.commits and memorymesh.scan.lock."""
from __future__ import annotations

import os
from pathlib import Path

from memorymesh.scan.commits import candidates, parse_log
from memorymesh.scan.lock import UpdateLock, run_locked

RAW = (
    "aaa111\x1f2025-01-02T00:00:00+00:00\x1fswitch to uv for installs\x1fbody\x1e\n"
    "bbb222\x1f2025-01-03T00:00:00+00:00\x1ffix typo\x1f\x1e\n"
    "ccc333\x1f2025-01-04T00:00:00+00:00\x1ffeat(api)!: drop v1\x1f\x1e"
)


def test_parse_and_filter():
    commits = parse_log(RAW)
    assert [c.sha for c in commits] == ["aaa111", "bbb222", "ccc333"]
    got = candidates(commits, lambda s: s)
    assert {c["sha"] for c in got} == {"aaa111", "ccc333"}
    assert {c["reason"] for c in got} == {"switch to", "breaking change"}


def test_secret_like_subjects_are_skipped():
    got = candidates(parse_log(RAW), lambda s: s.replace("uv", "XX"))
    assert got
    assert "aaa111" not in {c["sha"] for c in got}


def test_parse_empty():
    assert parse_log(None) == [] and parse_log("") == []


def test_second_acquire_fails_until_release(tmp_path: Path):
    a, b = UpdateLock(tmp_path / "l"), UpdateLock(tmp_path / "l")
    assert a.acquire() and not b.acquire()
    a.release()
    assert b.acquire()
    b.release()


def test_stale_lock_is_taken_over(tmp_path: Path):
    p = tmp_path / "l"
    p.write_text("1", encoding="utf-8")
    os.utime(p, (1, 1))
    lock = UpdateLock(p, stale_after=10)
    assert lock.acquire()
    lock.release()


def test_busy_lock_queues_a_rerun(tmp_path: Path):
    holder = UpdateLock(tmp_path / "l")
    holder.acquire()
    try:
        assert run_locked(UpdateLock(tmp_path / "l"), lambda: "x") is None
        assert holder.rerun_requested()
    finally:
        holder.release()


def test_run_locked_reruns_when_requested(tmp_path: Path):
    lock, calls = UpdateLock(tmp_path / "l"), []

    def fn():
        calls.append(1)
        if len(calls) == 1:
            lock.request_rerun()
        return len(calls)

    assert run_locked(lock, fn) == 2 and not lock.path.exists()
