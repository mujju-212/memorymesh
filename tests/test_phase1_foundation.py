"""Regression tests for Phase 1A foundation fixes (store, policy, extractor, hub)."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from memorymesh.capture.extractor import ingest_transcript
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, EventType, SourceClass
from memorymesh.sync.hub import create_hub_app


def test_clear_partition_preserves_unrelated_depends_on_and_rebuild_keeps_cascade():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A uses Python 3.10",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-01-01T00:00:00Z",
        )
        dep = mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires Python <= 3.10",
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[
                {"entity": "Server A", "predicate": "python_version", "op": "<=", "value": "3.10"}
            ],
        )
        # Unrelated partition with its own DEPENDS_ON edge
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5432",
            quote="db-1 port 5432",
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="api-gateway",
            predicate="owner",
            value="Core",
            quote="api-gateway owned by Core when db-1 port == 5432",
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[
                {"entity": "db-1", "predicate": "db_port", "op": "==", "value": "5432"}
            ],
        )

        # Trigger incremental replay on Server A.python_version -> cascades to LegacyPlugin
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A upgraded to Python 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            event_type=EventType.UPDATE,
            valid_from="2026-02-01T00:00:00Z",
        )
        h_before = mm.store.derived_state_hash()
        rec_before = mm.recall(subject="Server A", predicate="supports_plugin", now="2026-03-01T00:00:00Z", log_recall=False)
        assert any(w["fact_id"] == dep["claim_id"] for w in rec_before["cascade_warnings"])
        # Unrelated DEPENDS_ON edge survived incremental partition clearing
        assert any(e["type"] == "DEPENDS_ON" for e in mm.store.list_edges(edge_type="DEPENDS_ON"))

        # Full rebuild produces identical state and keeps cascade warning
        mm.rebuild()
        assert mm.store.derived_state_hash() == h_before
        rec_after = mm.recall(subject="Server A", predicate="supports_plugin", now="2026-03-01T00:00:00Z", log_recall=False)
        assert any(w["fact_id"] == dep["claim_id"] for w in rec_after["cascade_warnings"])
    finally:
        mm.close()


def test_r8_no_conflict_fallback_records_rule_id_r8():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A uses 3.10 in prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
        )
        # Partial context overlap ({"env": "prod"} vs {"region": "us"}) -> R8 non-conflicting ADD
        res = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="Server A uses 3.11 in region us",
            context={"region": "us"},
            valid_from="2026-01-02T00:00:00Z",
        )
        explained = mm.explain(res["claim_id"])
        assert explained["decisions"][0]["rule_id"] == "R8"
    finally:
        mm.close()


def test_ingest_transcript_no_hardcoded_2026_01_01_and_idempotent(tmp_path):
    transcript = tmp_path / "no_date.jsonl"
    transcript.write_text(
        json.dumps({"role": "user", "text": "Server A runs Python 3.12 in prod.", "source_id": "eng-alice"}) + "\n",
        encoding="utf-8",
    )
    mtime = datetime(2026, 7, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    os.utime(transcript, (mtime, mtime))

    mm = MemoryMesh(":memory:")
    try:
        r1 = ingest_transcript(mm, transcript, agent_id="claude-code@laptop")
        r2 = ingest_transcript(mm, transcript, agent_id="claude-code@laptop")
        assert r1["claims_ingested"] == 1
        assert r2["claims_ingested"] == 1
        episodes = mm.store.get_events(kinds=[EventKind.EPISODE])
        assert len(episodes) == 1  # idempotent across two runs using file mtime
        occ = episodes[0].payload["occurred_at"]
        assert not occ.startswith("2026-01-01")
        assert occ.startswith("2026-07-15T12:00:00")

        # Explicit occurred_at parameter overrides mtime
        t2 = tmp_path / "explicit.jsonl"
        t2.write_text(
            json.dumps({"role": "user", "text": "db-1 port is 5432.", "source_id": "eng-alice"}) + "\n",
            encoding="utf-8",
        )
        ingest_transcript(mm, t2, agent_id="claude-code@laptop", occurred_at="2026-08-01T09:30:00Z")
        eps2 = [e for e in mm.store.get_events(kinds=[EventKind.EPISODE]) if e.event_id != episodes[0].event_id]
        assert len(eps2) == 1
        assert eps2[0].payload["occurred_at"].startswith("2026-08-01T09:30:00")
    finally:
        mm.close()


def test_hub_refuses_no_tokens_without_insecure_flag_and_rejects_unauth(monkeypatch):
    monkeypatch.delenv("MEMORYMESH_HUB_INSECURE", raising=False)
    with pytest.raises(RuntimeError, match="token"):
        create_hub_app(":memory:", agent_tokens=None)

    # Explicit insecure_dev=True or env var allows local dev
    app_dev, mm_dev = create_hub_app(":memory:", agent_tokens=None, insecure_dev=True)
    mm_dev.close()

    monkeypatch.setenv("MEMORYMESH_HUB_INSECURE", "1")
    app_env, mm_env = create_hub_app(":memory:", agent_tokens=None)
    mm_env.close()

    # With tokens configured, unauthenticated requests get 401
    app, mm = create_hub_app(":memory:", agent_tokens={"claude-code@laptop": "secret"})
    try:
        tc = TestClient(app)
        assert tc.get("/v1/pull").status_code == 401
        assert tc.post("/v1/push", json={"agent_id": "claude-code@laptop", "events": []}).status_code == 401
    finally:
        mm.close()
