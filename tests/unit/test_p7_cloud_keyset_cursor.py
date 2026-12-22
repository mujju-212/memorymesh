"""Unit tests for P7 Track 2: composite (recorded_at, event_id) keyset cursor."""
from __future__ import annotations

from typing import Any

import httpx
from fastapi.testclient import TestClient

import memorymesh.api.index as cloud_api
from memorymesh.core.engine import MemoryMesh, SourceClass
from memorymesh.core.events import EventKind
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.sync.client import SyncClient
from memorymesh.sync.supabase_store import SupabaseCloudStore


class _KeysetCloudStore:
    """Cloud store double supporting composite keyset cursor and tracking tombstone calls."""

    def __init__(self) -> None:
        self.configured = True
        self.url = "https://mock.supabase.co"
        self.anon_key = "mock_anon"
        self.events: dict[tuple[str, str], dict[str, Any]] = {}
        self.fetch_events_calls: list[dict[str, Any]] = []
        self.tombstone_calls: int = 0

    def verify_jwt(self, jwt_token: str) -> dict[str, Any] | None:
        if jwt_token == "valid_jwt":
            return {"id": "user-1", "email": "dev@example.com"}
        return None

    def upsert_events(self, user_id: str, events: list[dict[str, Any]]) -> int:
        added = 0
        for ev in events:
            key = (user_id, str(ev["event_id"]))
            if key not in self.events:
                self.events[key] = ev
                added += 1
        return added

    def fetch_events(
        self,
        user_id: str,
        since_iso: str | None = None,
        since_event_id: str | None = None,
    ) -> list[dict[str, Any]]:
        self.fetch_events_calls.append(
            {"user_id": user_id, "since_iso": since_iso, "since_event_id": since_event_id}
        )
        out = [ev for (uid, _), ev in self.events.items() if uid == user_id]
        if since_iso and since_event_id:
            out = [
                ev
                for ev in out
                if (str(ev.get("recorded_at") or ""), str(ev.get("event_id") or ""))
                > (since_iso, since_event_id)
            ]
        elif since_iso:
            out = [ev for ev in out if str(ev.get("recorded_at") or "") >= since_iso]
        out.sort(key=lambda e: (str(e.get("recorded_at") or ""), str(e.get("event_id") or "")))
        return out

    def fetch_tombstoned_episodes(self, user_id: str) -> set[str]:
        self.tombstone_calls += 1
        return set()


class _MinimalLegacyCloudStore:
    """Test double whose fetch_events only accepts (user_id, since_iso=...) and uses gte."""

    def __init__(self) -> None:
        self.configured = True
        self.url = "https://mock.supabase.co"
        self.anon_key = "mock_anon"
        self.events: list[dict[str, Any]] = []
        self.tombstone_calls: int = 0

    def verify_jwt(self, jwt_token: str) -> dict[str, Any] | None:
        return {"id": "user-1", "email": "dev@example.com"} if jwt_token == "valid_jwt" else None

    def fetch_events(self, user_id: str, since_iso: str | None = None) -> list[dict[str, Any]]:
        out = list(self.events)
        if since_iso:
            out = [ev for ev in out if str(ev.get("recorded_at") or "") >= since_iso]
        out.sort(key=lambda e: (str(e.get("recorded_at") or ""), str(e.get("event_id") or "")))
        return out

    def fetch_tombstoned_episodes(self, user_id: str) -> set[str]:
        self.tombstone_calls += 1
        return set()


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


def test_v1_pull_returns_composite_cursor_and_backward_compat() -> None:
    store = _KeysetCloudStore()
    ts1 = "2026-12-19T12:00:00Z"
    ev1 = _make_episode_event("first", "s1", ts1)
    store.upsert_events("user-1", [ev1])

    cloud_api._cloud = store
    client = TestClient(cloud_api.app)
    hdrs = {"Authorization": "Bearer valid_jwt"}

    r = client.get("/v1/pull", headers=hdrs)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["count"] == 1
    assert data["next_cursor"] == f"{ts1[:-1]}.000000Z|{ev1['event_id']}"

    # Digit-only since=0 performs full pull
    r_zero = client.get("/v1/pull", params={"since": "0"}, headers=hdrs)
    assert r_zero.status_code == 200
    assert r_zero.json()["count"] == 1
    assert r_zero.json()["next_cursor"] == f"{ts1[:-1]}.000000Z|{ev1['event_id']}"

    # Legacy ISO-only cursor falls back to since_iso with no since_event_id
    r_iso = client.get("/v1/pull", params={"since": ts1}, headers=hdrs)
    assert r_iso.status_code == 200
    assert r_iso.json()["count"] == 1
    assert store.fetch_events_calls[-1]["since_iso"] == f"{ts1[:-1]}.000000Z"
    assert store.fetch_events_calls[-1]["since_event_id"] is None


def test_v1_pull_same_timestamp_tiebreaker_and_zero_tombstone_calls(monkeypatch) -> None:
    ts = "2026-12-19T12:00:00Z"
    ev_a = _make_episode_event("alpha same ts", "s-a", ts)
    ev_b = _make_episode_event("beta same ts", "s-b", ts)
    smaller, larger = sorted([ev_a, ev_b], key=lambda e: str(e["event_id"]))

    # 1) Full keyset-aware store
    store = _KeysetCloudStore()
    store.upsert_events("user-1", [ev_a, ev_b])
    cloud_api._cloud = store
    client = TestClient(cloud_api.app)
    hdrs = {"Authorization": "Bearer valid_jwt"}

    tombstone_wrapper_calls = 0
    orig_tombstone_fn = cloud_api._existing_cloud_tombstones

    def _spy_tombstones(user_id: str) -> set[str]:
        nonlocal tombstone_wrapper_calls
        tombstone_wrapper_calls += 1
        return orig_tombstone_fn(user_id)

    monkeypatch.setattr(cloud_api, "_existing_cloud_tombstones", _spy_tombstones)

    r1 = client.get("/v1/pull", params={"since": f"{ts}|{smaller['event_id']}"}, headers=hdrs)
    assert r1.status_code == 200
    d1 = r1.json()
    assert [e["event_id"] for e in d1["events"]] == [larger["event_id"]]
    assert d1["next_cursor"] == f"{ts[:-1]}.000000Z|{larger['event_id']}"
    assert store.fetch_events_calls[-1]["since_iso"] == f"{ts[:-1]}.000000Z"
    assert store.fetch_events_calls[-1]["since_event_id"] == smaller["event_id"]

    tombstone_wrapper_calls = 0
    store.tombstone_calls = 0
    r2 = client.get("/v1/pull", params={"since": f"{ts}|{larger['event_id']}"}, headers=hdrs)
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["events"] == []
    assert d2["count"] == 0
    assert d2["next_cursor"] == f"{ts}|{larger['event_id']}"
    assert tombstone_wrapper_calls == 0
    assert store.tombstone_calls == 0

    # 2) Minimal legacy test double (no since_event_id param, uses gte)
    legacy = _MinimalLegacyCloudStore()
    legacy.events = [ev_a, ev_b]
    cloud_api._cloud = legacy

    r3 = client.get("/v1/pull", params={"since": f"{ts}|{smaller['event_id']}"}, headers=hdrs)
    assert r3.status_code == 200
    d3 = r3.json()
    assert [e["event_id"] for e in d3["events"]] == [larger["event_id"]]
    assert d3["next_cursor"] == f"{ts[:-1]}.000000Z|{larger['event_id']}"

    tombstone_wrapper_calls = 0
    legacy.tombstone_calls = 0
    r4 = client.get("/v1/pull", params={"since": f"{ts}|{larger['event_id']}"}, headers=hdrs)
    assert r4.status_code == 200
    d4 = r4.json()
    assert d4["events"] == []
    assert d4["count"] == 0
    assert d4["next_cursor"] == f"{ts}|{larger['event_id']}"
    assert tombstone_wrapper_calls == 0
    assert legacy.tombstone_calls == 0


def test_supabase_store_fetch_events_emits_keyset_or_filter(monkeypatch) -> None:
    store = SupabaseCloudStore(url="https://example.supabase.co", service_role_key="srv_key")
    seen_params: list[dict[str, str]] = []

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
        return _FakeResp([])

    monkeypatch.setattr(httpx, "get", fake_get)

    ts = "2026-12-19T12:00:00Z"
    eid = "evt_abc123"
    store.fetch_events("user-1", since_iso=ts, since_event_id=eid)
    assert len(seen_params) == 1
    assert seen_params[0]["or"] == f"(recorded_at.gt.{ts[:-1]}.000000Z,and(recorded_at.eq.{ts[:-1]}.000000Z,event_id.gt.{eid}))"
    assert "recorded_at" not in seen_params[0]

    # Legacy ISO-only cursor keeps recorded_at=gte.<ts>
    store.fetch_events("user-1", since_iso=ts)
    assert len(seen_params) == 2
    assert seen_params[1]["recorded_at"] == f"gte.{ts[:-1]}.000000Z"
    assert "or" not in seen_params[1]


def test_sync_client_pull_twice_preserves_composite_cursor_and_stops_refetching(tmp_path) -> None:
    ts = "2026-12-19T12:00:00Z"
    ev1 = _make_episode_event("e1", "s1", ts)
    ev2 = _make_episode_event("e2", "s2", ts)
    _, larger = sorted([ev1, ev2], key=lambda e: str(e["event_id"]))
    expected_cursor = f"{ts}|{larger['event_id']}"

    store = _KeysetCloudStore()
    store.upsert_events("user-1", [ev1, ev2])
    cloud_api._cloud = store
    api_client = TestClient(cloud_api.app)

    seen_since: list[str | None] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_since.append(request.url.params.get("since"))
        query = request.url.query.decode()
        path = request.url.path + (f"?{query}" if query else "")
        r = api_client.get(path, headers={"Authorization": request.headers.get("Authorization", "")})
        return httpx.Response(r.status_code, json=r.json())

    mm = MemoryMesh(db_path=str(tmp_path / "keyset.db"))
    try:
        with httpx.Client(transport=httpx.MockTransport(_handler), base_url="https://cloud.test") as hx:
            sc = SyncClient(mm, "https://cloud.test", "laptop-a", token="valid_jwt", client=hx)
            res1 = sc.pull()
            assert res1["pulled_total"] == 2
            assert res1["new_events"] == 2
            assert seen_since[0] == "0"
            assert sc._last_pulled_cursor() == expected_cursor.replace("Z|", ".000000Z|")

            store.tombstone_calls = 0
            res2 = sc.pull()
            assert seen_since[1] == expected_cursor.replace("Z|", ".000000Z|")
            assert res2["pulled_total"] == 0
            assert res2["new_events"] == 0
            assert sc._last_pulled_cursor() == expected_cursor.replace("Z|", ".000000Z|")
            assert store.tombstone_calls == 0
    finally:
        mm.close()
