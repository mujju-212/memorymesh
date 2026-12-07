"""P0 regression tests: concurrent appends (unique seq, no IntegrityError) and
fixed-width UTC timestamps with correct boundary semantics in recall."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, ensure_utc, iso_utc


def test_concurrent_remember_on_file_db_unique_seq_no_integrity_error(tmp_path):
    db_path = tmp_path / "concurrent.db"
    mm = MemoryMesh(db_path=db_path)

    n_threads = 4
    per_thread = 5
    errors: list[BaseException] = []
    errors_lock = threading.Lock()

    def worker(t: int) -> None:
        try:
            for i in range(per_thread):
                mm.remember(
                    subject=f"Server T{t}-{i}",
                    predicate="owner",
                    value=f"team-{t}-{i}",
                    quote=f"server t{t}-{i} owned by team-{t}-{i}",
                    agent_id=f"agent-{t}",
                )
        except BaseException as exc:  # noqa: BLE001 - collected and re-raised below
            with errors_lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(n_threads)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()

    assert errors == [], f"concurrent remember() raised: {errors!r}"

    events = mm.store.get_events()
    seqs = [e.seq for e in events]
    assert len(seqs) == len(set(seqs)), f"duplicate seq values assigned: {sorted(seqs)}"
    assert sorted(seqs) == list(range(1, len(seqs) + 1))

    claim_events = [e for e in events if e.kind == EventKind.CLAIM]
    assert len(claim_events) == n_threads * per_thread
    assert len({e.event_id for e in events}) == len(events)

    mm.close()


def test_iso_utc_fixed_six_digit_microseconds():
    dt = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)
    assert iso_utc(dt) == "2026-01-01T10:00:00.000000Z"

    dt_us = datetime(2026, 1, 1, 10, 0, 0, 500000, tzinfo=timezone.utc)
    assert iso_utc(dt_us) == "2026-01-01T10:00:00.500000Z"

    # Lexicographic order must match chronological order (SQLite string comparison).
    assert "2026-01-01T10:00:00.500000Z" > "2026-01-01T10:00:00.000000Z"
    assert iso_utc(dt) < iso_utc(dt_us)

    # Round-trips through ensure_utc (all callers parse with ensure_utc).
    assert ensure_utc(iso_utc(dt)) == dt
    assert ensure_utc(iso_utc(dt_us)) == dt_us
    # String input also normalizes to the fixed-width form.
    assert iso_utc("2026-01-01T10:00:00Z") == "2026-01-01T10:00:00.000000Z"


def test_recall_known_at_exact_boundary():
    mm = MemoryMesh()  # :memory:
    boundary = datetime(2026, 1, 1, 10, 0, 0, tzinfo=timezone.utc)  # zero microseconds

    mm.remember(
        subject="db-1",
        predicate="db_port",
        value="5432",
        quote="db-1 port is 5432",
        valid_from="2026-01-01T00:00:00Z",
        recorded_at=boundary,
    )

    # Event recorded exactly at the boundary must be visible at known_at == boundary.
    r_at = mm.recall(
        subject="db-1",
        predicate="db_port",
        intent="as_of",
        as_of="2026-06-01T00:00:00Z",
        known_at=boundary,
        log_recall=False,
    )
    assert [b["value"] for b in r_at["primary_beliefs"]] == ["5432"]

    # One microsecond before the boundary, the event must not be visible yet.
    r_before = mm.recall(
        subject="db-1",
        predicate="db_port",
        intent="as_of",
        as_of="2026-06-01T00:00:00Z",
        known_at=boundary - timedelta(microseconds=1),
        log_recall=False,
    )
    assert r_before["primary_beliefs"] == []

    mm.close()


def test_shared_connection_4_writers_1_reader_stress(tmp_path):
    db_path = tmp_path / "stress.db"
    mm = MemoryMesh(db_path=db_path)

    n_writers = 4
    per_writer = 10
    errors: list[BaseException] = []
    errors_lock = threading.Lock()
    stop_reader = threading.Event()

    def writer(w: int) -> None:
        try:
            for i in range(per_writer):
                mm.remember(
                    subject=f"Node-{w}",
                    predicate="owner",
                    value=f"team-{w}-{i}",
                    quote=f"Node-{w} owner team-{w}-{i}",
                    agent_id=f"writer-{w}",
                    valid_from=f"2026-01-01T00:{i:02d}:00Z",
                )
        except BaseException as exc:  # noqa: BLE001
            with errors_lock:
                errors.append(exc)

    def reader() -> None:
        try:
            while not stop_reader.is_set():
                mm.store.list_facts()
                mm.store.get_events()
                mm.store.derived_state_hash()
                mm.recall(subject="Node-0", predicate="owner", log_recall=False)
        except BaseException as exc:  # noqa: BLE001
            with errors_lock:
                errors.append(exc)

    r_thread = threading.Thread(target=reader)
    w_threads = [threading.Thread(target=writer, args=(w,)) for w in range(n_writers)]
    r_thread.start()
    for th in w_threads:
        th.start()
    for th in w_threads:
        th.join()
    stop_reader.set()
    r_thread.join()

    assert errors == [], f"stress test raised: {errors!r}"
    events = mm.store.get_events()
    seqs = [e.seq for e in events]
    assert len(seqs) == len(set(seqs))
    assert sorted(seqs) == list(range(1, len(seqs) + 1))
    mm.close()


def test_events_immutability_triggers():
    import sqlite3

    mm = MemoryMesh(":memory:")
    try:
        res = mm.remember(
            subject="Server A",
            predicate="owner",
            value="Ops",
            quote="Server A owner is Ops",
            recorded_at="2026-01-02T00:00:00Z",
        )
        ep_id = res["episode_id"]

        # DELETE is blocked by events_no_delete
        try:
            mm.store.conn.execute("DELETE FROM events WHERE event_id = ?", (ep_id,))
            assert False, "Expected sqlite3.DatabaseError on DELETE"
        except sqlite3.DatabaseError:
            pass

        # UPDATE of immutable columns is blocked by events_immutable
        for col, val in (
            ("payload", "{}"),
            ("kind", "CLAIM"),
            ("agent_id", "evil"),
            ("seq", 999),
            ("origin", "tampered"),
            ("event_id", "fake"),
        ):
            try:
                mm.store.conn.execute(f"UPDATE events SET {col} = ? WHERE event_id = ?", (val, ep_id))
                assert False, f"Expected sqlite3.DatabaseError on UPDATE {col}"
            except sqlite3.DatabaseError:
                pass

        # UPDATE of recorded_at (min-dedup) is allowed
        mm.store.conn.execute(
            "UPDATE events SET recorded_at = ? WHERE event_id = ?",
            ("2026-01-01T00:00:00.000000Z", ep_id),
        )
        assert mm.store.get_event(ep_id).recorded_at == datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    finally:
        mm.close()
