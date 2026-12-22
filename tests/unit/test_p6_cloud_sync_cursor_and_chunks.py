"""Unit tests for P6 Track 2: incremental pull cursor, chunked push, paginated tombstones, and targeted event_id lookup."""
from __future__ import annotations

import json
import sqlite3
from typing import Any

import httpx
from fastapi.testclient import TestClient

import memorymesh.api.index as cloud_api
from memorymesh.core.engine import MemoryMesh, SourceClass
from memorymesh.core.events import EventKind
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.sync.client import SyncClient
from memorymesh.sync.supabase_store import SupabaseCloudStore


class _FakeCloudStore:
    """Minimal cloud store double tracking fetch_events vs fetch_existing_event_ids calls."""

    def __init__(self, *, with_existing_lookup: bool = True) -> None:
        self.configured = True
        self.url = "https://mock.supabase.co"
        self.anon_key = "mock_anon"
        self.events: dict[tuple[str, str], dict[str, Any]] = {}
        self.fetch_events_calls: list[dict[str, Any]] = []
        self.fetch_existing_calls: list[tuple[str, list[str]]] = []
        self._with_existing_lookup = with_existing_lookup

    def verify_jwt(self, jwt_token: str) -> dict[str, Any] | None:
        if jwt_token == "valid_jwt":
            return {"id": "user-1", "email": "dev@example.com"}
        return None

    def fetch_events(self, user_id: str, since_iso: str | None = None) -> list[dict[str, Any]]:
        self.fetch_events_calls.append({"user_id": user_id, "since_iso": since_iso})
        out = [ev for (uid, _), ev in self.events.items() if uid == user_id]
        if since_iso:
            out = [ev for ev in out if str(ev.get("recorded_at", "")) >= since_iso]
        out.sort(key=lambda e: (str(e.get("recorded_at", "")), str(e.get("event_id", ""))))
        return out

    def fetch_tombstoned_episodes(self, user_id: str) -> set[str]:
        out: set[str] = set()
        for (uid, _), ev in self.events.items():
            if uid == user_id and ev.get("kind") == EventKind.TOMBSTONE.value:
                ep = (ev.get("payload") or {}).get("episode_id")
                if ep:
                    out.add(str(ep))
        return out

    def upsert_events(self, user_id: str, events: list[dict[str, Any]]) -> int:
        added = 0
        for ev in events:
            key = (user_id, str(ev["event_id"]))
            if key not in self.events:
                self.events[key] = ev
                added += 1
        return added


class _FakeCloudStoreWithLookup(_FakeCloudStore):
    def fetch_existing_event_ids(self, user_id: str, event_ids: list[str]) -> set[str]:
        self.fetch_existing_calls.append((user_id, list(event_ids)))
        return {eid for eid in event_ids if (user_id, eid) in self.events}


def _make_episode_event(text: str, source_id: str, recorded_at: str) -> dict[str, Any]:
    sc = list(SourceClass)[0].value
    payload = {
        "source_id": source_id,
        "source_class": sc,
        "content_sha256": sha256_text(text),
        "occurred_at": recorded_at,
        "raw_text": text,
        "agent_id": "agent-a",
    }
    return {
        "event_id": compute_event_id(EventKind.EPISODE, payload),
        "kind": EventKind.EPISODE.value,
        "payload": payload,
        "agent_id": "agent-a",
        "recorded_at": recorded_at,
    }


def test_sync_client_pull_advances_cursor_and_sends_iso_cursor(tmp_path) -> None:
    store = _FakeCloudStoreWithLookup()
    ev1 = _make_episode_event("first episode", "s1", "2026-05-01T10:00:00Z")
    ev2 = _make_episode_event("second episode", "s2", "2026-05-01T11:30:00Z")
    store.upsert_events("user-1", [ev1, ev2])

    cloud_api._cloud = store
    api_client = TestClient(cloud_api.app)

    seen_since_params: list[str | None] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_since_params.append(request.url.params.get("since"))
        r = api_client.get(
            request.url.path + (f"?{request.url.query.decode()}" if request.url.query else ""),
            headers={"Authorization": request.headers.get("Authorization", "")},
        )
        return httpx.Response(r.status_code, json=r.json())

    # Simulate pre-existing DB without last_pulled_cursor column to verify safe ALTER TABLE migration.
    db_path = tmp_path / "legacy.db"
    mm = MemoryMesh(db_path=str(db_path))
    mm.store.conn.execute(
        """
        CREATE TABLE sync_state (
          hub_url TEXT PRIMARY KEY,
          last_pulled_seq INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    mm.store.conn.commit()

    transport = httpx.MockTransport(_handler)
    with httpx.Client(transport=transport, base_url="https://cloud.test") as hx:
        sc = SyncClient(mm, "https://cloud.test", "laptop-a", token="valid_jwt", client=hx)
        assert sc._last_pulled_cursor() is None

        # First pull sends since=0 and persists composite next_cursor = <recorded_at>|<event_id>
        res1 = sc.pull()
        assert res1["new_events"] == 2
        assert seen_since_params[0] == "0"
        c1 = f"2026-05-01T11:30:00Z|{ev2['event_id']}"
        assert sc._last_pulled_cursor() == c1.replace('Z|', '.000000Z|')

        # Add a newer event and verify second pull sends the composite cursor, not since=0
        ev3 = _make_episode_event("third episode", "s3", "2026-05-01T12:45:00Z")
        store.upsert_events("user-1", [ev3])

        res2 = sc.pull()
        assert seen_since_params[1] == c1.replace('Z|', '.000000Z|')
        assert res2["new_events"] == 1
        c2 = f"2026-05-01T12:45:00Z|{ev3['event_id']}"
        assert sc._last_pulled_cursor() == c2.replace('Z|', '.000000Z|')

        # Third pull with no new events keeps composite cursor
        res3 = sc.pull()
        assert seen_since_params[2] == c2.replace('Z|', '.000000Z|')
        assert res3["new_events"] == 0
        assert sc._last_pulled_cursor() == c2.replace('Z|', '.000000Z|')
    mm.close()


def test_sync_client_push_chunks_by_event_count_and_bytes(tmp_path) -> None:
    mm = MemoryMesh(db_path=str(tmp_path / "chunk.db"))
    sc_val = list(SourceClass)[0].value
    for i in range(105):
        mm.add_episode(
            source_id=f"src-{i}",
            source_class=sc_val,
            raw_text=f"episode number {i}",
            occurred_at=f"2026-06-01T00:00:{i % 60:02d}Z",
            agent_id="laptop-a",
        )

    posted_chunk_sizes: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        evs = body["events"]
        posted_chunk_sizes.append(len(evs))
        ids = [e["event_id"] for e in evs]
        # Treat the very first event of chunk 2 as a duplicate to verify aggregation
        if len(posted_chunk_sizes) == 2:
            return httpx.Response(
                200,
                json={"accepted_ids": ids[1:], "duplicate_ids": ids[:1], "rejected": []},
            )
        return httpx.Response(200, json={"accepted_ids": ids, "duplicate_ids": [], "rejected": []})

    with httpx.Client(transport=httpx.MockTransport(_handler), base_url="https://cloud.test") as hx:
        client = SyncClient(mm, "https://cloud.test", "laptop-a", token="tok", client=hx)
        res = client.push()
        assert posted_chunk_sizes == [100, 5]
        assert res["chunks_sent"] == 2
        assert len(res["accepted_ids"]) == 104
        assert len(res["duplicate_ids"]) == 1
        assert res["rejected"] == []

        # Re-push must be a no-op with chunks_sent=0
        res2 = client.push()
        assert res2["chunks_sent"] == 0
        assert res2["accepted_ids"] == []
    mm.close()


def test_sync_client_push_chunks_by_byte_limit_including_oversized_single_item(tmp_path) -> None:
    mm = MemoryMesh(db_path=str(tmp_path / "big.db"))
    sc_val = list(SourceClass)[0].value
    mm.add_episode(
        source_id="s-1",
        source_class=sc_val,
        raw_text="a" * 900_000,
        occurred_at="2026-06-02T00:00:01Z",
        agent_id="laptop-a",
    )
    mm.add_episode(
        source_id="s-2",
        source_class=sc_val,
        raw_text="b" * 900_000,
        occurred_at="2026-06-02T00:00:02Z",
        agent_id="laptop-a",
    )
    # Single event exceeding 1.5 MB must go in its own 1-item chunk without looping
    mm.add_episode(
        source_id="s-3",
        source_class=sc_val,
        raw_text="c" * 1_700_000,
        occurred_at="2026-06-02T00:00:03Z",
        agent_id="laptop-a",
    )

    posted_chunk_sizes: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        evs = body["events"]
        posted_chunk_sizes.append(len(evs))
        return httpx.Response(
            200,
            json={"accepted_ids": [e["event_id"] for e in evs], "duplicate_ids": [], "rejected": []},
        )

    with httpx.Client(transport=httpx.MockTransport(_handler), base_url="https://cloud.test") as hx:
        client = SyncClient(mm, "https://cloud.test", "laptop-a", token="tok", client=hx)
        res = client.push()
        assert posted_chunk_sizes == [1, 1, 1]
        assert res["chunks_sent"] == 3
        assert len(res["accepted_ids"]) == 3
    mm.close()


def test_supabase_store_fetch_tombstoned_episodes_paginates(monkeypatch) -> None:
    store = SupabaseCloudStore(url="https://example.supabase.co", service_role_key="srv_key")
    seen_offsets: list[str] = []

    class _FakeResp:
        def __init__(self, data: list[dict[str, Any]]) -> None:
            self._data = data
            self.status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> list[dict[str, Any]]:
            return self._data

    def fake_get(url, headers=None, params=None, timeout=None):
        offset = int((params or {}).get("offset", "0"))
        limit = int((params or {}).get("limit", "1000"))
        seen_offsets.append(str(offset))
        assert limit == 1000
        assert (params or {}).get("kind") == "eq.TOMBSTONE"
        if offset == 0:
            return _FakeResp([{"payload": {"episode_id": f"ep-{i}"}} for i in range(1000)])
        return _FakeResp([{"payload": {"episode_id": "ep-1000"}}])

    monkeypatch.setattr(httpx, "get", fake_get)

    eps = store.fetch_tombstoned_episodes("user-1")
    assert len(eps) == 1001
    assert "ep-0" in eps and "ep-1000" in eps
    assert seen_offsets == ["0", "1000"]


def test_supabase_store_fetch_existing_event_ids_chunks(monkeypatch) -> None:
    store = SupabaseCloudStore(url="https://example.supabase.co", service_role_key="srv_key")
    seen_params: list[dict[str, Any]] = []

    class _FakeResp:
        def __init__(self, data: list[dict[str, Any]]) -> None:
            self._data = data
            self.status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> list[dict[str, Any]]:
            return self._data

    def fake_get(url, headers=None, params=None, timeout=None):
        seen_params.append(dict(params or {}))
        in_expr = str((params or {}).get("event_id", ""))
        assert in_expr.startswith("in.(") and in_expr.endswith(")")
        ids = in_expr[4:-1].split(",")
        return _FakeResp([{"event_id": eid} for eid in ids[:2]])

    monkeypatch.setattr(httpx, "get", fake_get)

    req_ids = [f"ev-{i}" for i in range(150)]
    existing = store.fetch_existing_event_ids("user-1", req_ids)
    assert len(seen_params) == 2
    assert existing == {"ev-0", "ev-1", "ev-100", "ev-101"}


def test_v1_push_uses_fetch_existing_event_ids_instead_of_fetch_events() -> None:
    store = _FakeCloudStoreWithLookup()
    cloud_api._cloud = store
    client = TestClient(cloud_api.app)

    ev1 = _make_episode_event("alpha", "s1", "2026-07-01T10:00:00Z")
    ev2 = _make_episode_event("beta", "s2", "2026-07-01T10:01:00Z")
    store.upsert_events("user-1", [ev1])

    r = client.post(
        "/v1/push",
        headers={"Authorization": "Bearer valid_jwt"},
        json={"events": [ev1, ev2]},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["accepted_ids"] == [ev2["event_id"]]
    assert data["duplicate_ids"] == [ev1["event_id"]]
    assert len(store.fetch_existing_calls) == 1
    assert store.fetch_existing_calls[0] == ("user-1", [ev1["event_id"], ev2["event_id"]])
    assert store.fetch_events_calls == []
