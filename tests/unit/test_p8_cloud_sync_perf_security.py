"""Unit tests for MemoryMesh P8 Track 2: Cloud sync, pooling, watermark cache, and security."""

from __future__ import annotations

import hashlib
import io
import json
import urllib.request
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import memorymesh.api.index as cloud_api
from memorymesh import cli_cloud
from memorymesh.core.config_loader import load_policy_config
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, SourceClass
from memorymesh.core.hashing import compute_event_id
from memorymesh.sync.auto import resolve_hub_config
from memorymesh.sync.hub import REDACTED, redact_tombstoned
from memorymesh.sync.supabase_store import SupabaseCloudStore
from memorymesh.web_api import create_web_router


def test_resolve_hub_config_falls_back_to_read_hub_token(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("MEMORYMESH_AUTO_SYNC", raising=False)
    monkeypatch.setenv("MEMORYMESH_HUB_URL", "https://hub.example.com")
    monkeypatch.delenv("MEMORYMESH_HUB_TOKEN", raising=False)
    monkeypatch.setattr("memorymesh.sync.auto.read_hub_token", lambda: "mm_tok_from_cloud_json")

    hub_url, token = resolve_hub_config(ws_mm_dir=tmp_path)
    assert hub_url == "https://hub.example.com"
    assert token == "mm_tok_from_cloud_json"

    # Explicit env var takes precedence over cloud.json
    monkeypatch.setenv("MEMORYMESH_HUB_TOKEN", "mm_tok_from_env")
    hub_url2, token2 = resolve_hub_config(ws_mm_dir=tmp_path)
    assert hub_url2 == "https://hub.example.com"
    assert token2 == "mm_tok_from_env"

    # Exceptions in read_hub_token fail safely to None
    monkeypatch.delenv("MEMORYMESH_HUB_TOKEN", raising=False)

    def _boom() -> str:
        raise RuntimeError("corrupt cloud.json")

    monkeypatch.setattr("memorymesh.sync.auto.read_hub_token", _boom)
    hub_url3, token3 = resolve_hub_config(ws_mm_dir=tmp_path)
    assert hub_url3 == "https://hub.example.com"
    assert token3 is None


class _FakeHTTPResponse:
    def __init__(self, payload: dict) -> None:
        self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


def test_sync_via_http_chunks_over_100_events(monkeypatch, tmp_path: Path) -> None:
    db_path = tmp_path / "chunk_test.db"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        for i in range(105):
            mm.add_episode(
                source_id=f"src-{i}",
                source_class=SourceClass.AUTHORITATIVE_USER.value,
                raw_text=f"Episode number {i}",
                occurred_at="2026-06-01T00:00:00Z",
                agent_id="tester@local",
            )
    finally:
        mm.close()

    push_sizes: list[int] = []

    def fake_urlopen(req, timeout=20.0):
        if req.full_url.endswith("/v1/push"):
            body = json.loads(req.data.decode("utf-8"))
            n = len(body["events"])
            push_sizes.append(n)
            return _FakeHTTPResponse({"accepted": n})
        return _FakeHTTPResponse(
            {
                "events": [],
                "blobs": {},
                "policy_version": load_policy_config().policy_version,
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    res = cli_cloud.sync_via_http(db_path, "https://hub.example.com", "mm_tok_test")
    assert push_sizes == [100, 5]
    assert res["pushed"] == 105
    assert res["pulled"] == 0


def test_sync_via_http_rejects_policy_mismatch_and_tampered_hashes(monkeypatch, tmp_path: Path) -> None:
    db_path = tmp_path / "verify_test.db"
    local_pv = load_policy_config().policy_version

    # 1. Policy version mismatch
    def fake_policy_mismatch(req, timeout=20.0):
        return _FakeHTTPResponse({"events": [], "blobs": {}, "policy_version": f"{local_pv}-other"})

    monkeypatch.setattr(urllib.request, "urlopen", fake_policy_mismatch)
    with pytest.raises(ValueError, match="[Pp]olicy version mismatch"):
        cli_cloud.sync_via_http(db_path, "https://hub.example.com", "mm_tok_test")

    # 2. Tampered event_id
    ep_payload = {
        "source_id": "s1",
        "source_class": SourceClass.AUTHORITATIVE_USER.value,
        "role": "USER",
        "occurred_at": "2026-06-01T00:00:00Z",
        "agent_id": "tester@local",
        "raw_text": "hello",
    }

    def fake_tampered_event_id(req, timeout=20.0):
        return _FakeHTTPResponse(
            {
                "policy_version": local_pv,
                "blobs": {},
                "events": [
                    {
                        "event_id": "tampered_event_id",
                        "kind": EventKind.EPISODE.value,
                        "payload": ep_payload,
                        "agent_id": "tester@local",
                        "recorded_at": "2026-06-01T00:00:00Z",
                        "origin": "cloud",
                    }
                ],
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_tampered_event_id)
    with pytest.raises(ValueError, match="event hash mismatch"):
        cli_cloud.sync_via_http(db_path, "https://hub.example.com", "mm_tok_test")

    # 3. Tampered inline blob SHA-256
    valid_eid = compute_event_id(EventKind.EPISODE, ep_payload)
    good_digest = hashlib.sha256(b"real content").hexdigest()

    def fake_tampered_blob(req, timeout=20.0):
        return _FakeHTTPResponse(
            {
                "policy_version": local_pv,
                "blobs": {},
                "events": [
                    {
                        "event_id": valid_eid,
                        "kind": EventKind.EPISODE.value,
                        "payload": {**ep_payload, "_blobs": {good_digest: "tampered content"}},
                        "agent_id": "tester@local",
                        "recorded_at": "2026-06-01T00:00:00Z",
                        "origin": "cloud",
                    }
                ],
            }
        )

    monkeypatch.setattr(urllib.request, "urlopen", fake_tampered_blob)
    with pytest.raises(ValueError, match="blob hash mismatch"):
        cli_cloud.sync_via_http(db_path, "https://hub.example.com", "mm_tok_test")


def test_build_user_mesh_hits_cache_via_watermark_without_fetch_events(monkeypatch) -> None:
    ep_payload = {
        "source_id": "s1",
        "source_class": SourceClass.AUTHORITATIVE_USER.value,
        "role": "USER",
        "occurred_at": "2026-06-01T00:00:00Z",
        "agent_id": "tester@local",
        "raw_text": "hello cloud",
    }
    eid = compute_event_id(EventKind.EPISODE, ep_payload)

    class _WatermarkCloudStore:
        def __init__(self) -> None:
            self.fetch_events_calls = 0
            self.fetch_watermark_calls = 0

        def fetch_watermark(self, user_id: str) -> tuple[int, str | None, str | None]:
            self.fetch_watermark_calls += 1
            return (1, "2026-06-01T00:00:00Z", eid)

        def fetch_events(self, user_id: str) -> list[dict]:
            self.fetch_events_calls += 1
            return [
                {
                    "event_id": eid,
                    "kind": EventKind.EPISODE.value,
                    "payload": ep_payload,
                    "agent_id": "tester@local",
                    "recorded_at": "2026-06-01T00:00:00Z",
                    "origin": "cloud",
                }
            ]

    fake = _WatermarkCloudStore()
    monkeypatch.setattr(cloud_api, "_cloud", fake)
    cloud_api._invalidate_user_mesh_cache("wm-user-1")
    try:
        mm1 = cloud_api._build_user_mesh("wm-user-1", use_cache=True)
        assert fake.fetch_watermark_calls == 1
        assert fake.fetch_events_calls == 1

        mm2 = cloud_api._build_user_mesh("wm-user-1", use_cache=True)
        assert mm2 is mm1
        assert fake.fetch_watermark_calls == 2
        assert fake.fetch_events_calls == 1  # 0 extra fetch_events calls on cache hit
    finally:
        cloud_api._invalidate_user_mesh_cache("wm-user-1")


def test_supabase_resolve_sync_token_throttles_patch(monkeypatch) -> None:
    store = SupabaseCloudStore(url="https://example.supabase.co", service_role_key="srv_key")
    patch_calls = 0

    class _Resp:
        def __init__(self, data, status_code=200, headers=None):
            self._data = data
            self.status_code = status_code
            self.headers = headers or {}

        def json(self):
            return self._data

        def raise_for_status(self):
            return None

    def fake_get(url, headers=None, params=None, timeout=None):
        return _Resp([{"id": "tok-1", "user_id": "user-1", "label": "Laptop"}])

    def fake_patch(url, headers=None, params=None, json=None, timeout=None):
        nonlocal patch_calls
        patch_calls += 1
        return _Resp([{"id": "tok-1"}])

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "patch", fake_patch)

    try:
        r1 = store.resolve_sync_token("mm_tok_abcdefghijklmnopqrstuvwxyz")
        r2 = store.resolve_sync_token("mm_tok_abcdefghijklmnopqrstuvwxyz")
        assert r1 and r2
        assert r1["user_id"] == "user-1"
        assert patch_calls == 1
    finally:
        store.close()


def test_redact_tombstoned_and_redact_cloud_events_redact_claim_value_and_context() -> None:
    events = [
        {
            "event_id": "ep-1",
            "kind": EventKind.EPISODE.value,
            "payload": {"raw_text": "secret episode text"},
        },
        {
            "event_id": "cl-1",
            "kind": EventKind.CLAIM.value,
            "payload": {
                "episode_id": "ep-1",
                "quote": "secret quote",
                "value": "secret value",
                "context": {"file": "secret.py", "line": 42},
                "_blobs": {"abc": "secret"},
            },
        },
        {
            "event_id": "tb-1",
            "kind": EventKind.TOMBSTONE.value,
            "payload": {"episode_id": "ep-1", "reason": "gdpr", "redacted_by": "admin@local"},
        },
    ]

    r1 = redact_tombstoned(events)
    ep1 = next(e for e in r1 if e["event_id"] == "ep-1")
    cl1 = next(e for e in r1 if e["event_id"] == "cl-1")
    assert ep1["payload"]["raw_text"] == REDACTED
    assert cl1["payload"]["quote"] == REDACTED
    assert cl1["payload"]["value"] == REDACTED
    assert cl1["payload"]["context"] == {}

    r2 = cloud_api._redact_cloud_events(events)
    cl2 = next(e for e in r2 if e["event_id"] == "cl-1")
    assert cl2["payload"]["quote"] == REDACTED
    assert cl2["payload"]["value"] == REDACTED
    assert cl2["payload"]["context"] == {}
    assert "_blobs" not in cl2["payload"]


def test_doctor_and_prune_skip_cleanly_on_memory_db() -> None:
    mm = MemoryMesh(db_path=":memory:")
    app = FastAPI()
    app.include_router(create_web_router(mm, ":memory:"))
    client = TestClient(app)
    try:
        doc = client.get("/api/doctor")
        assert doc.status_code == 200
        doc_json = doc.json()
        assert doc_json["ok"] is True
        assert doc_json["status"] == "skipped"
        assert doc_json["checks"] == []

        pr = client.post("/api/prune", json={"dry_run": True})
        assert pr.status_code == 200
        pr_json = pr.json()
        assert pr_json["status"] == "skipped"
        assert pr_json["dry_run"] is True
        assert pr_json["expired_count"] == 0
        assert pr_json["retracted_count"] == 0
    finally:
        mm.close()
