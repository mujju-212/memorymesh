"""End-to-end regression tests for Local Hub, Cloud Sync, and MCP P1 integration fixes."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from fastapi.testclient import TestClient

import memorymesh.api.index as cloud_api
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, SourceClass
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.mcp_server.server import create_mcp_server
from memorymesh.sync.client import SyncClient
from memorymesh.sync.hub import create_hub_app
from tests.test_cloud_sync_e2e import _InMemoryCloudStore


def _mcp_payload(res):
    if isinstance(res, dict):
        return res
    structured = getattr(res, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict):
        return res[1]
    items = getattr(res, "content", res[0] if isinstance(res, tuple) else res)
    txt = getattr(items[0], "text", None) if items else None
    if txt is None:
        return res
    try:
        return json.loads(txt)
    except ValueError:
        return txt


def _count_canary_bytes(db_path: Path, canaries: list[str]) -> dict[str, int]:
    hits: dict[str, int] = {}
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if not p.exists():
            continue
        raw = p.read_bytes()
        for c in canaries:
            n = raw.count(c.encode("utf-8"))
            if n:
                hits[f"{p.name}:{c}"] = n
    return hits


def test_hub_and_replica_wal_zero_pii_after_tombstone_sync(tmp_path: Path):
    """P1-1 & P1-2: Hub and Replica .db/.db-wal/.db-shm have 0 raw PII bytes after tombstone sync."""
    hub_db = tmp_path / "hub.db"
    mac_db = tmp_path / "mac.db"
    linux_db = tmp_path / "linux.db"

    app, hub_mm = create_hub_app(
        db_path=str(hub_db),
        solo_token="tok_solo",
    )
    http_client = TestClient(app)

    mac = MemoryMesh(db_path=str(mac_db))
    linux = MemoryMesh(db_path=str(linux_db))
    try:
        canaries = [
            "CANARY_RAW_SSN_999_88_7777",
            "CANARY_VAL_SECRET_TOKEN_42",
            "CANARY_CTX_REGION_PRIVATE_9",
        ]
        res = mac.remember(
            subject="user:alice_pii",
            predicate="ssn_record",
            value=canaries[1],
            quote=canaries[0],
            context={"region_note": canaries[2]},
            source_id="hr-portal",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
        )
        ep_id = res["episode_id"]

        # Sync PII from Mac -> Hub -> Linux
        c_mac = SyncClient(mac, hub_url="http://testserver", agent_id="admin@local", token="tok_solo", client=http_client)
        c_linux = SyncClient(linux, hub_url="http://testserver", agent_id="admin@local", token="tok_solo", client=http_client)
        c_mac.sync()
        c_linux.sync()
        assert linux.recall(subject="user:alice_pii")["primary_beliefs"]

        # Tombstone on Mac and sync -> Hub -> Linux
        mac.forget_episode(ep_id, reason="GDPR Art.17 erasure", redacted_by="admin@local")
        c_mac.sync()
        c_linux.sync()

        assert linux.recall(subject="user:alice_pii")["primary_beliefs"] == []
        assert mac.store.derived_state_hash() == linux.store.derived_state_hash()

        # Verify physical zero-byte residue on Mac, Hub, AND Linux (including -wal)
        assert _count_canary_bytes(mac_db, canaries) == {}
        assert _count_canary_bytes(hub_db, canaries) == {}
        assert _count_canary_bytes(linux_db, canaries) == {}
    finally:
        mac.close()
        linux.close()
        hub_mm.close()


def test_cloud_cross_batch_tombstone_scrubs_blobs_at_rest(monkeypatch, tmp_path: Path):
    """P1-3: Cross-batch TOMBSTONE scrubs persisted _blobs in Cloud store at rest and blocks resurrection."""
    fake_store = _InMemoryCloudStore()
    monkeypatch.setattr(cloud_api, "_cloud", fake_store)
    cloud_api._USER_MESH_CACHE.clear()
    cloud_api._RATE_BUCKETS.clear()

    client = TestClient(cloud_api.app)
    tok = fake_store.create_token("user-1", label="Laptop-1")["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    mm1 = MemoryMesh(db_path=str(tmp_path / "l1.db"))
    try:
        secret_val = "CLOUD_CANARY_VALUE_8844"
        secret_quote = "CLOUD_CANARY_QUOTE_7733"
        secret_ctx = "CLOUD_CANARY_CTX_6622"
        res = mm1.remember(
            subject="user:bob_cloud",
            predicate="tax_id",
            value=secret_val,
            quote=secret_quote,
            context={"note": secret_ctx},
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
        )
        ep_id = res["episode_id"]

        def _export_events(mm: MemoryMesh) -> list[dict]:
            rows = mm.store.conn.execute(
                "SELECT event_id, kind, payload, agent_id, recorded_at, origin FROM events ORDER BY seq ASC"
            ).fetchall()
            out = []
            for r in rows:
                pl = json.loads(r["payload"])
                ev_blobs = {}
                for k in ("content_sha256", "quote_sha256", "value_sha256", "context_sha256"):
                    if pl.get(k):
                        b = mm.store.get_blob(str(pl[k]))
                        if b is not None:
                            ev_blobs[str(pl[k])] = b
                if ev_blobs:
                    pl["_blobs"] = ev_blobs
                out.append(
                    {
                        "event_id": str(r["event_id"]),
                        "kind": str(r["kind"]),
                        "payload": pl,
                        "agent_id": str(r["agent_id"]),
                        "recorded_at": str(r["recorded_at"]),
                        "origin": str(r["origin"]),
                    }
                )
            return out

        # Batch 1: push EPISODE + CLAIM with _blobs
        batch1 = _export_events(mm1)
        r1 = client.post("/v1/push", json={"events": batch1}, headers=headers)
        assert r1.status_code == 200
        assert r1.json()["accepted"] >= 2

        # Warm Cloud Explorer cache
        ov1 = client.get("/api/overview", headers=headers)
        assert ov1.status_code == 200

        # Batch 2 (later): tombstone on Laptop 1 and push ONLY the new TOMBSTONE event
        mm1.forget_episode(ep_id, reason="GDPR erasure", redacted_by="admin@local")
        tomb_events = [e for e in _export_events(mm1) if e["kind"] == "TOMBSTONE"]
        assert len(tomb_events) == 1
        r2 = client.post("/v1/push", json={"events": tomb_events}, headers=headers)
        assert r2.status_code == 200

        # Raw Cloud store at rest must have ZERO _blobs and ZERO canary strings
        raw_dump = json.dumps(list(fake_store.events.values()))
        assert "_blobs" not in raw_dump
        assert secret_val not in raw_dump
        assert secret_quote not in raw_dump
        assert secret_ctx not in raw_dump

        # Stale laptop re-pushing Batch 1 must NOT resurrect _blobs at rest
        r3 = client.post("/v1/push", json={"events": batch1}, headers=headers)
        assert r3.status_code == 200
        raw_dump_after = json.dumps(list(fake_store.events.values()))
        assert "_blobs" not in raw_dump_after
        assert secret_val not in raw_dump_after
    finally:
        mm1.close()


def test_mcp_polarity_verify_draft_index_codebase_and_unknown_agent(tmp_path: Path, monkeypatch):
    """P1-4, P1-5, P1-6: MCP polarity + verify_draft sync, index_codebase Hub push, unknown agent block."""
    hub_db = tmp_path / "hub.db"
    hub_app, hub_mm = create_hub_app(
        db_path=str(hub_db),
        agent_tokens={
            "claude-code@laptop": "tok_a",
            "codex-cli@laptop": "tok_b",
        },
    )
    http_client = TestClient(hub_app)

    # 1. Unknown agent cannot write AUTHORITATIVE_USER via MCP remember
    untrusted_server, untrusted_mm = create_mcp_server(
        db_path=str(tmp_path / "untrusted.db"),
        agent_id="web-scraper@untrusted",
    )
    try:
        denied = _mcp_payload(
            asyncio.run(
                untrusted_server.call_tool(
                    "remember",
                    {
                        "subject": "service:payments",
                        "predicate": "framework",
                        "value": "Spoofed",
                        "quote": "Spoofed claim",
                        "source_class": "AUTHORITATIVE_USER",
                    },
                )
            )
        )
        assert denied.get("error") == "source_class_not_allowed"
        assert len(untrusted_mm.store.list_facts()) == 0

        # Invalid level returns invalid_argument (not file_not_found)
        bad_lvl = _mcp_payload(
            asyncio.run(
                untrusted_server.call_tool(
                    "remember",
                    {
                        "subject": "service:payments",
                        "predicate": "framework",
                        "value": "FastAPI",
                        "quote": "FastAPI",
                        "source_class": "UNVERIFIED_CHAT",
                        "level": "galaxy",
                    },
                )
            )
        )
        assert bad_lvl.get("error") == "invalid_argument"
    finally:
        untrusted_mm.close()

    # 2. Machine A writes negated fact via MCP remember(polarity=False) + indexes a mini repo -> syncs to Hub -> Machine B
    repo_dir = tmp_path / "mini_repo"
    repo_dir.mkdir()
    (repo_dir / "app.py").write_text(
        "def compute_total(items: list[int]) -> int:\n    return sum(items)\n",
        encoding="utf-8",
    )

    server_a, mm_a = create_mcp_server(
        db_path=str(tmp_path / "mcp_a.db"),
        agent_id="claude-code@laptop",
    )
    server_b, mm_b = create_mcp_server(
        db_path=str(tmp_path / "mcp_b.db"),
        agent_id="codex-cli@laptop",
    )
    try:
        neg_res = _mcp_payload(
            asyncio.run(
                server_a.call_tool(
                    "remember",
                    {
                        "subject": "service:checkout",
                        "predicate": "supports_plugin",
                        "value": "legacy_xml",
                        "quote": "Checkout service does NOT support legacy_xml",
                        "polarity": False,
                    },
                )
            )
        )
        assert neg_res.get("fact_status") == "ACTIVE"

        idx_res = _mcp_payload(
            asyncio.run(
                server_a.call_tool(
                    "index_codebase",
                    {"path": str(repo_dir), "update_only": False},
                )
            )
        )
        assert idx_res.get("files_added", 0) >= 1

        # Push from Machine A (multi-token Hub) — must have 0 agent_spoof rejections!
        c_a = SyncClient(mm_a, hub_url="http://testserver", agent_id="claude-code@laptop", token="tok_a", client=http_client)
        push_a = c_a.push()
        assert push_a["rejected"] == [], f"Unexpected rejections: {push_a['rejected']}"
        assert len(push_a["accepted_ids"]) >= 2

        # Pull onto Machine B
        c_b = SyncClient(mm_b, hub_url="http://testserver", agent_id="codex-cli@laptop", token="tok_b", client=http_client)
        pull_b = c_b.pull()
        assert pull_b["new_events"] >= 2

        # Machine B calls MCP verify_draft against the synced negated fact!
        v_res = _mcp_payload(
            asyncio.run(
                server_b.call_tool(
                    "verify_draft",
                    {
                        "draft_text": "Checkout service supports_plugin legacy_xml for enterprise exports.",
                        "subject": "service:checkout",
                    },
                )
            )
        )
        assert v_res.get("grounded") is False
        assert any(
            c.get("kind") == "DRAFT_NEGATED_FACT_CONTRADICTION"
            for c in v_res.get("contradictions", [])
        )
    finally:
        mm_a.close()
        mm_b.close()
        hub_mm.close()


def test_hub_rejects_mismatched_context_sha256_cleanly(tmp_path: Path):
    """P2 bonus: Mismatched inline context vs context_sha256 returns HTTP 200 rejected, not HTTP 500."""
    hub_app, hub_mm = create_hub_app(db_path=str(tmp_path / "hub_ctx.db"), solo_token="tok_solo")
    client = TestClient(hub_app)

    ep_payload = {
        "source_id": "eng-alice",
        "source_class": "AUTHORITATIVE_USER",
        "agent_id": "admin@local",
        "role": "USER",
        "occurred_at": "2026-01-01T00:00:00Z",
        "content_sha256": sha256_text("raw"),
        "raw_text": "raw",
    }
    ep_id = compute_event_id(EventKind.EPISODE, ep_payload)
    bad_claim_payload = {
        "episode_id": ep_id,
        "subject": "service:api",
        "predicate": "framework",
        "value": "FastAPI",
        "quote": "uses FastAPI",
        "context": {"env": "prod"},
        "context_sha256": sha256_text('{"env":"staging"}'),
        "event_type": "STATE",
        "extraction_label": "EXTRACTED",
        "evidence_basis": "OBSERVED",
        "valid_from": "2026-01-01T00:00:00Z",
    }
    bad_claim_id = compute_event_id(EventKind.CLAIM, bad_claim_payload)

    resp = client.post(
        "/v1/push",
        headers={"Authorization": "Bearer tok_solo"},
        json={
            "agent_id": "admin@local",
            "events": [
                {
                    "event_id": bad_claim_id,
                    "kind": "CLAIM",
                    "payload": bad_claim_payload,
                    "agent_id": "admin@local",
                    "recorded_at": "2026-01-01T00:00:00Z",
                }
            ]
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted_ids"] == []
    assert any(r["reason"] == "blob_hash_mismatch" for r in body["rejected"])
    hub_mm.close()


def test_cloud_incremental_pull_uses_tombstone_query_not_full_scan(monkeypatch, tmp_path: Path):
    """P2: Incremental /v1/pull?since=... uses fetch_tombstoned_episodes instead of O(N) full fetch_events."""
    class _SpyCloudStore(_InMemoryCloudStore):
        def __init__(self) -> None:
            super().__init__()
            self.full_fetch_calls = 0
            self.tombstone_fetch_calls = 0

        def fetch_events(self, user_id: str, since_iso: str | None = None) -> list[dict]:
            if since_iso is None:
                self.full_fetch_calls += 1
            return super().fetch_events(user_id, since_iso=since_iso)

        def fetch_tombstoned_episodes(self, user_id: str) -> set[str]:
            self.tombstone_fetch_calls += 1
            return super().fetch_tombstoned_episodes(user_id)

    spy = _SpyCloudStore()
    monkeypatch.setattr(cloud_api, "_cloud", spy)
    cloud_api._USER_MESH_CACHE.clear()
    cloud_api._RATE_BUCKETS.clear()

    client = TestClient(cloud_api.app)
    tok = spy.create_token("user-1", label="Laptop-1")["token"]
    headers = {"Authorization": f"Bearer {tok}"}

    mm = MemoryMesh(db_path=str(tmp_path / "inc.db"))
    try:
        mm.remember(
            subject="service:auth",
            predicate="framework",
            value="FastAPI",
            quote="Auth uses FastAPI",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
        )
        rows = mm.store.conn.execute(
            "SELECT event_id, kind, payload, agent_id, recorded_at, origin FROM events ORDER BY seq ASC"
        ).fetchall()
        events = [
            {
                "event_id": str(r["event_id"]),
                "kind": str(r["kind"]),
                "payload": json.loads(r["payload"]),
                "agent_id": str(r["agent_id"]),
                "recorded_at": str(r["recorded_at"]),
                "origin": str(r["origin"]),
            }
            for r in rows
        ]
        assert client.post("/v1/push", json={"events": events}, headers=headers).status_code == 200
        spy.full_fetch_calls = 0
        spy.tombstone_fetch_calls = 0

        r = client.get("/v1/pull", params={"since": "2020-01-01T00:00:00Z"}, headers=headers)
        assert r.status_code == 200
        assert r.json()["count"] >= 2
        assert spy.full_fetch_calls == 0
        assert spy.tombstone_fetch_calls == 1
    finally:
        mm.close()


def test_sync_client_surfaces_admin_sync_hint_on_non_admin_tombstone_push(tmp_path: Path):
    """P2: Non-admin token pushing a local admin tombstone receives an actionable admin_sync_hint."""
    hub_app, hub_mm = create_hub_app(
        db_path=str(tmp_path / "hub_hint.db"),
        agent_tokens={"claude-code@laptop": "tok_dev", "admin@local": "tok_admin"},
    )
    http_client = TestClient(hub_app)
    dev_mm = MemoryMesh(db_path=str(tmp_path / "dev.db"))
    try:
        res = dev_mm.remember(
            subject="user:temp",
            predicate="email",
            value="temp@example.com",
            quote="temp@example.com",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
        )
        dev_mm.forget_episode(res["episode_id"], reason="cleanup", redacted_by="admin@local")
        c_dev = SyncClient(dev_mm, hub_url="http://testserver", agent_id="claude-code@laptop", token="tok_dev", client=http_client)
        push_res = c_dev.push()
        assert push_res["rejected"]
        assert "admin_sync_hint" in push_res
        assert "admin@local" in push_res["admin_sync_hint"]
    finally:
        dev_mm.close()
        hub_mm.close()


def test_mcp_concurrent_remember_without_valid_from_creates_dispute(tmp_path: Path):
    """Concurrent equal-trust MCP remember() calls omitting valid_from must produce R8 DISPUTE after sync."""
    hub_app, hub_mm = create_hub_app(
        db_path=str(tmp_path / "hub_disp.db"),
        agent_tokens={"claude-code@laptop": "tok_a", "codex-cli@laptop": "tok_b"},
    )
    http_client = TestClient(hub_app)
    server_a, mm_a = create_mcp_server(db_path=str(tmp_path / "a_disp.db"), agent_id="claude-code@laptop")
    server_b, mm_b = create_mcp_server(db_path=str(tmp_path / "b_disp.db"), agent_id="codex-cli@laptop")
    try:
        r_a = _mcp_payload(
            asyncio.run(
                server_a.call_tool(
                    "remember",
                    {
                        "subject": "Server Alpha",
                        "predicate": "owner",
                        "value": "Team Alpha",
                        "quote": "Server Alpha is owned by Team Alpha",
                    },
                )
            )
        )
        r_b = _mcp_payload(
            asyncio.run(
                server_b.call_tool(
                    "remember",
                    {
                        "subject": "Server Alpha",
                        "predicate": "owner",
                        "value": "Team Beta",
                        "quote": "Server Alpha is owned by Team Beta",
                    },
                )
            )
        )
        assert r_a.get("fact_status") == "ACTIVE"
        assert r_b.get("fact_status") == "ACTIVE"

        c_a = SyncClient(mm_a, hub_url="http://testserver", agent_id="claude-code@laptop", token="tok_a", client=http_client)
        c_b = SyncClient(mm_b, hub_url="http://testserver", agent_id="codex-cli@laptop", token="tok_b", client=http_client)
        c_a.sync()
        c_b.sync()
        c_a.sync()

        disp_a = _mcp_payload(asyncio.run(server_a.call_tool("list_disputes", {})))
        disp_b = _mcp_payload(asyncio.run(server_b.call_tool("list_disputes", {})))
        assert len(disp_a.get("disputes", [])) == 1
        assert len(disp_b.get("disputes", [])) == 1

        rec_a = _mcp_payload(asyncio.run(server_a.call_tool("recall", {"subject": "Server Alpha", "predicate": "owner"})))
        rec_b = _mcp_payload(asyncio.run(server_b.call_tool("recall", {"subject": "Server Alpha", "predicate": "owner"})))
        assert rec_a.get("abstain") is True
        assert rec_b.get("abstain") is True
        assert mm_a.store.derived_state_hash() == mm_b.store.derived_state_hash() == hub_mm.store.derived_state_hash()
    finally:
        mm_a.close()
        mm_b.close()
        hub_mm.close()
