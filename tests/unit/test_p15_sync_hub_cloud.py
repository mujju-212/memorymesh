"""Unit tests for P15 Multi-Device Hub & Cloud Sync fixes."""
from __future__ import annotations

import base64
import json
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

import memorymesh.api.index as cloud_api
from memorymesh.core.config_loader import load_policy_config
from memorymesh.core.events import EventKind, iso_utc
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.sync.hub import create_hub_app
from memorymesh.sync.supabase_store import SupabaseCloudStore


def _make_episode(raw_text: str, recorded_at: str, agent_id: str = "agent-a") -> dict[str, Any]:
    content_sha = sha256_text(raw_text)
    payload = {
        "content_sha256": content_sha,
        "agent_id": agent_id,
        "source_id": "src-user",
        "source_class": "AUTHORITATIVE_USER",
        "role": "USER",
        "occurred_at": recorded_at,
        "session_id": "sess-1",
    }
    ev_id = compute_event_id(EventKind.EPISODE, payload)
    return {
        "event_id": ev_id,
        "kind": EventKind.EPISODE.value,
        "payload": payload,
        "agent_id": agent_id,
        "recorded_at": recorded_at,
        "blobs": {content_sha: raw_text},
    }


def _make_claim(
    episode_id: str,
    entity_id: str,
    predicate: str,
    value_text: str,
    recorded_at: str,
    agent_id: str = "agent-a",
    context: dict[str, str] | None = None,
) -> dict[str, Any]:
    quote_sha = sha256_text(value_text)
    value_sha = sha256_text(value_text)
    payload: dict[str, Any] = {
        "episode_id": episode_id,
        "subject": entity_id,
        "predicate": predicate,
        "value_sha256": value_sha,
        "quote_sha256": quote_sha,
        "valid_from": recorded_at,
        "extraction_label": "EXTRACTED",
        "evidence_basis": "USER_STATED",
        "source_id": "src-user",
        "source_class": "AUTHORITATIVE_USER",
        "agent_id": agent_id,
        "event_type": "STATE",
        "context": context or {},
    }
    ev_id = compute_event_id(EventKind.CLAIM, payload)
    return {
        "event_id": ev_id,
        "kind": EventKind.CLAIM.value,
        "payload": payload,
        "agent_id": agent_id,
        "recorded_at": recorded_at,
        "blobs": {quote_sha: value_text, value_sha: value_text},
    }


def _make_tombstone(episode_id: str, redacted_by: str, recorded_at: str) -> dict[str, Any]:
    payload = {
        "episode_id": episode_id,
        "reason": "gdpr_erasure",
        "redacted_by": redacted_by,
        "redacted_at": recorded_at,
    }
    ev_id = compute_event_id(EventKind.TOMBSTONE, payload)
    return {
        "event_id": ev_id,
        "kind": EventKind.TOMBSTONE.value,
        "payload": payload,
        "agent_id": redacted_by,
        "recorded_at": recorded_at,
    }


def _make_fake_hs256_jwt(sub: str) -> str:
    header = base64.urlsafe_b64encode(b'{"alg":"HS256","typ":"JWT"}').decode().rstrip("=")
    payload = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).decode().rstrip("=")
    sig = base64.urlsafe_b64encode(f"sig-{sub}".encode()).decode().rstrip("=")
    return f"{header}.{payload}.{sig}"


class _PagedCloudStore:
    """In-memory cloud store double supporting composite keyset cursor and limit."""

    def __init__(self) -> None:
        self.configured = True
        self.url = "https://mock.supabase.co"
        self.anon_key = "mock_anon"
        self.events: dict[tuple[str, str], dict[str, Any]] = {}
        self.fetch_calls: list[dict[str, Any]] = []
        self.tokens: dict[str, dict[str, Any]] = {}

    def verify_jwt(self, jwt_token: str) -> dict[str, Any] | None:
        return self.tokens.get(jwt_token)

    def upsert_events(self, user_id: str, events: list[dict[str, Any]]) -> int:
        added = 0
        for ev in events:
            key = (user_id, str(ev["event_id"]))
            if key not in self.events:
                self.events[key] = dict(ev)
                added += 1
        return added

    def fetch_existing_event_ids(self, user_id: str, event_ids: list[str]) -> set[str]:
        return {eid for eid in event_ids if (user_id, eid) in self.events}

    def fetch_events(
        self,
        user_id: str,
        since_iso: str | None = None,
        since_event_id: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        self.fetch_calls.append(
            {
                "user_id": user_id,
                "since_iso": since_iso,
                "since_event_id": since_event_id,
                "limit": limit,
            }
        )
        out = [ev for (uid, _), ev in self.events.items() if uid == user_id]
        if since_iso and since_event_id:
            out = [
                ev
                for ev in out
                if (iso_utc(str(ev["recorded_at"])), str(ev["event_id"]))
                > (iso_utc(since_iso), since_event_id)
            ]
        elif since_iso:
            out = [ev for ev in out if iso_utc(str(ev["recorded_at"])) >= iso_utc(since_iso)]
        out.sort(key=lambda e: (iso_utc(str(e["recorded_at"])), str(e["event_id"])))
        if limit is not None:
            return out[:limit]
        return out

    def fetch_tombstoned_episodes(self, user_id: str) -> set[str]:
        return set()


def test_file_backed_hub_push_pull_tombstone_no_deadlock(tmp_path: Path) -> None:
    """[P0] Real file-backed SQLite Hub POST /v1/push does not deadlock and erases tombstoned bytes."""
    db_file = tmp_path / "hub_real.db"
    app, mm = create_hub_app(
        db_path=str(db_file),
        agent_tokens={"admin@local": "tok-admin"},
        include_web_ui=False,
    )
    try:
        client = TestClient(app)
        headers = {"Authorization": "Bearer tok-admin", "X-Agent-Id": "admin@local"}
        secret = "SUPER_SECRET_GDPR_TOKEN_987654321"
        ep = _make_episode(secret, "2026-06-01T10:00:00.000000Z", agent_id="admin@local")
        cl = _make_claim(
            episode_id=ep["event_id"],
            entity_id="project:alpha",
            predicate="secret_note",
            value_text=secret,
            recorded_at="2026-06-01T10:00:01.000000Z",
            agent_id="admin@local",
        )

        t0 = time.perf_counter()
        resp = client.post(
            "/v1/push",
            headers=headers,
            json={"agent_id": "admin@local", "events": [ep, cl]},
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body["accepted_ids"]) == {ep["event_id"], cl["event_id"]}
        assert elapsed_ms < 2000.0  # fast, zero SQLite lock timeout/deadlock

        # Verify pull returns both events and blobs
        pull_resp = client.get("/v1/pull", headers=headers)
        assert pull_resp.status_code == 200
        pull_data = pull_resp.json()
        assert len(pull_data["events"]) == 2
        assert secret in pull_data["blobs"].values()

        # Verify raw bytes exist on disk (main DB or WAL) before tombstone
        raw_before = b"".join(
            Path(str(db_file) + suffix).read_bytes()
            for suffix in ("", "-wal")
            if Path(str(db_file) + suffix).exists()
        )
        assert secret.encode("utf-8") in raw_before

        # Push GDPR TOMBSTONE on the same file-backed Hub
        tb = _make_tombstone(ep["event_id"], "admin@local", "2026-06-01T10:05:00.000000Z")
        t1 = time.perf_counter()
        tb_resp = client.post(
            "/v1/push",
            headers=headers,
            json={"agent_id": "admin@local", "events": [tb]},
        )
        tb_elapsed_ms = (time.perf_counter() - t1) * 1000.0
        assert tb_resp.status_code == 200, tb_resp.text
        assert tb_resp.json()["accepted_ids"] == [tb["event_id"]]
        assert tb_elapsed_ms < 2000.0

        # Confirm raw secret bytes are physically erased from the SQLite file + WAL
        for suffix in ("", "-wal"):
            p = Path(str(db_file) + suffix)
            if p.exists():
                assert secret.encode("utf-8") not in p.read_bytes()

        # Confirm pull no longer returns erased blobs
        pull_after = client.get("/v1/pull", headers=headers).json()
        assert secret not in pull_after["blobs"].values()
    finally:
        mm.close()


def test_hub_pull_project_filter(tmp_path: Path) -> None:
    """[P2] Hub GET /v1/pull?project=<name> returns only matching project events and parent episodes."""
    db_file = tmp_path / "hub_proj.db"
    app, mm = create_hub_app(
        db_path=str(db_file),
        agent_tokens={"admin": "tok-admin"},
        include_web_ui=False,
    )
    try:
        client = TestClient(app)
        headers = {"Authorization": "Bearer tok-admin", "X-Agent-Id": "admin"}
        ep_a = _make_episode("Alpha episode", "2026-06-01T10:00:00.000000Z", agent_id="admin")
        cl_a = _make_claim(
            ep_a["event_id"], "project:alpha/api", "lang", "python", "2026-06-01T10:00:01.000000Z", agent_id="admin"
        )
        ep_b = _make_episode("Beta episode", "2026-06-01T10:01:00.000000Z", agent_id="admin")
        cl_b = _make_claim(
            ep_b["event_id"], "project:beta", "lang", "rust", "2026-06-01T10:01:01.000000Z", agent_id="admin"
        )

        push_resp = client.post(
            "/v1/push",
            headers=headers,
            json={"agent_id": "admin", "events": [ep_a, cl_a, ep_b, cl_b]},
        )
        assert push_resp.status_code == 200

        pull_alpha = client.get("/v1/pull?project=alpha", headers=headers).json()
        alpha_ids = {ev["event_id"] for ev in pull_alpha["events"]}
        assert alpha_ids == {ep_a["event_id"], cl_a["event_id"]}
        assert pull_alpha["latest_seq"] >= 4
    finally:
        mm.close()


def test_cloud_pull_bounded_1000_pagination(monkeypatch: Any) -> None:
    """[P1] Cloud pull caps pages at 1000 events: 1050 events -> page1=1000(has_more=True), page2=50(has_more=False)."""
    fake_store = _PagedCloudStore()
    fake_store.tokens["jwt-page"] = {"id": "user-page", "email": "page@example.com"}
    for i in range(1050):
        mm = i // 60
        ss = i % 60
        rec = f"2026-06-01T12:{mm:02d}:{ss:02d}.000000Z"
        ev = _make_episode(f"event-{i}", rec)
        fake_store.events[("user-page", ev["event_id"])] = ev

    monkeypatch.setattr(cloud_api, "_cloud", fake_store)
    cloud_api._RATE_BUCKETS.clear()
    client = TestClient(cloud_api.app)
    headers = {"Authorization": "Bearer jwt-page"}

    r1 = client.get("/v1/pull", headers=headers)
    assert r1.status_code == 200
    d1 = r1.json()
    assert len(d1["events"]) == 1000
    assert d1["count"] == 1000
    assert d1["has_more"] is True
    assert d1["next_cursor"] is not None
    assert fake_store.fetch_calls[-1]["limit"] == 1001

    r2 = client.get("/v1/pull", params={"since": d1["next_cursor"]}, headers=headers)
    assert r2.status_code == 200
    d2 = r2.json()
    assert len(d2["events"]) == 50
    assert d2["count"] == 50
    assert d2["has_more"] is False

    ids1 = {ev["event_id"] for ev in d1["events"]}
    ids2 = {ev["event_id"] for ev in d2["events"]}
    assert ids1.isdisjoint(ids2)
    assert len(ids1 | ids2) == 1050


def test_supabase_store_fetch_events_respects_limit(monkeypatch: Any) -> None:
    """[P1] SupabaseCloudStore.fetch_events stops fetching once limit rows are collected."""
    store = SupabaseCloudStore(url="https://mock.supabase.co", service_role_key="svc-key")
    rows_db = [
        {
            "event_id": f"ev-{i:04d}",
            "kind": "EPISODE",
            "payload": {},
            "agent_id": "a",
            "recorded_at": f"2026-06-01T10:{i // 60:02d}:{i % 60:02d}.000000Z",
            "origin": "cloud",
        }
        for i in range(1050)
    ]
    calls: list[dict[str, str]] = []

    def _mock_get(url: str, **kwargs: Any) -> httpx.Response:
        params = dict(kwargs.get("params") or {})
        calls.append(params)
        offset = int(params.get("offset", "0"))
        lim = int(params.get("limit", "1000"))
        return httpx.Response(
            200,
            json=rows_db[offset : offset + lim],
            request=httpx.Request("GET", url, params=params),
        )

    monkeypatch.setattr(httpx, "get", _mock_get)
    try:
        got = store.fetch_events("u1", page_size=1000, limit=1001)
        assert len(got) == 1001
        assert len(calls) == 2
        assert calls[0]["limit"] == "1000"
        assert calls[1]["limit"] == "1"
    finally:
        store.close()


def test_cloud_mixed_iso_cursor_zero_skipped_events(monkeypatch: Any) -> None:
    """[P1] Mixed `Z` vs `.500000+00:00` timestamps are normalized so cursor pull never skips events."""
    fake_store = _PagedCloudStore()
    fake_store.tokens["jwt-iso"] = {"id": "user-iso", "email": "iso@example.com"}

    ev1 = _make_episode("first-z", "2026-06-01T10:00:00Z")
    ev2 = _make_episode("second-micro-offset", "2026-06-01T10:00:00.500000+00:00")
    ev3 = _make_episode("third-offset", "2026-06-01T10:00:01+00:00")

    monkeypatch.setattr(cloud_api, "_cloud", fake_store)
    cloud_api._RATE_BUCKETS.clear()
    client = TestClient(cloud_api.app)
    headers = {"Authorization": "Bearer jwt-iso"}

    # Push with mixed formats and verify canonicalization + policy_version metadata
    expected_pv = load_policy_config().policy_version
    pr = client.post(
        "/v1/push",
        headers=headers,
        json={"events": [ev1, ev2, ev3], "policy_version": "legacy-v0"},
    )
    assert pr.status_code == 200
    pb = pr.json()
    assert pb["policy_version"] == expected_pv
    assert pb["client_policy_version"] == "legacy-v0"
    assert pb["policy_mismatch"] is True

    # Pull using unnormalized `Z` cursor matching ev1 -> must still return ev2 and ev3
    r = client.get("/v1/pull", params={"since": f"2026-06-01T10:00:00Z|{ev1['event_id']}"}, headers=headers)
    assert r.status_code == 200
    data = r.json()
    got_ids = [ev["event_id"] for ev in data["events"]]
    assert got_ids == [ev2["event_id"], ev3["event_id"]]
    assert all(ev["recorded_at"].endswith("Z") and "." in ev["recorded_at"] for ev in data["events"])
    assert data["next_cursor"] == f"2026-06-01T10:00:01.000000Z|{ev3['event_id']}"


def test_cloud_jwt_rate_limit_bucket_isolation(monkeypatch: Any) -> None:
    """[P1] Distinct HS256 JWTs with identical prefixes get isolated rate-limit buckets."""
    jwt_a = _make_fake_hs256_jwt("user-alpha")
    jwt_b = _make_fake_hs256_jwt("user-beta")
    # Confirm both share the same 24-char HS256 header prefix that previously collided
    assert jwt_a[:24] == jwt_b[:24]

    fake_store = _PagedCloudStore()
    fake_store.tokens[jwt_a] = {"id": "user-alpha", "email": "a@example.com"}
    fake_store.tokens[jwt_b] = {"id": "user-beta", "email": "b@example.com"}

    monkeypatch.setattr(cloud_api, "_cloud", fake_store)
    monkeypatch.setattr(cloud_api, "_RATE_LIMIT_RPM", 3)
    cloud_api._RATE_BUCKETS.clear()

    client = TestClient(cloud_api.app)
    for _ in range(3):
        assert client.get("/v1/pull", headers={"Authorization": f"Bearer {jwt_a}"}).status_code == 200

    # User A is now rate-limited
    assert client.get("/v1/pull", headers={"Authorization": f"Bearer {jwt_a}"}).status_code == 429

    # User B MUST still succeed with 200
    assert client.get("/v1/pull", headers={"Authorization": f"Bearer {jwt_b}"}).status_code == 200
