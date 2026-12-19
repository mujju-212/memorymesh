"""Unit tests for P4 Track A improvements:
- Read-time TTL expiry in core/retrieval.py (is_fact_expired, recall, brief, history).
- Single-fact retraction (MemoryMesh.retract_claim) and mixed-episode prune safety.
- remember_note(ttl_days=...) preservation on rule-extracted notes.
- Write-path vector indexing in remember_batch() and VectorIndex.has_vectors().
- _redact_claim_payload() JSON context hydration without NameError.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from memorymesh.cli_prune import run_prune
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.core.retrieval import is_fact_expired
from memorymesh.mcp_server.server import create_mcp_server
from memorymesh.search.hybrid import VectorIndex


def test_is_fact_expired_and_read_time_ttl_filtering(tmp_path: Path) -> None:
    cutoff = datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc)
    assert is_fact_expired({"context": {"expires_at": "2026-12-01T00:00:00Z"}}, now=cutoff) is True
    assert is_fact_expired({"context": {"expires_at": "2026-12-20T00:00:00Z"}}, now=cutoff) is True
    assert is_fact_expired({"context": {"expires_at": "2099-01-01T00:00:00Z"}}, now=cutoff) is False
    assert is_fact_expired({"context": {"expires_at": "not-a-timestamp"}}, now=cutoff) is False
    assert is_fact_expired({"context": {}}, now=cutoff) is False
    assert is_fact_expired({}, now=cutoff) is False

    db = str(tmp_path / "ttl_read.db")
    mm = MemoryMesh(db_path=db)
    try:
        mm.remember(
            subject="service:api",
            predicate="temp_flag",
            value="expired_val",
            quote="Temp flag expired",
            source_class=SourceClass.AUTHORITATIVE_USER,
            context={"expires_at": "2020-01-01T00:00:00Z"},
        )
        mm.remember(
            subject="service:api",
            predicate="active_flag",
            value="live_val",
            quote="Active flag live",
            source_class=SourceClass.AUTHORITATIVE_USER,
            context={"expires_at": "2099-01-01T00:00:00Z"},
        )

        # Before prune runs: recall(intent="current") hides expired fact
        cur = mm.recall(subject="service:api", intent="current")
        cur_vals = {b["value"] for b in cur["primary_beliefs"]}
        assert "expired_val" not in cur_vals
        assert "live_val" in cur_vals

        # brief() delegates to recall(intent="current"), so expired fact is hidden there too
        brief_text = mm.brief(["service:api"])
        assert "expired_val" not in brief_text
        assert "live_val" in brief_text

        # history() still returns the expired fact
        hist = mm.history("service:api")
        hist_vals = {b["value"] for b in hist["primary_beliefs"]}
        assert "expired_val" in hist_vals
        assert "live_val" in hist_vals
    finally:
        mm.close()


def test_retract_claim_and_mixed_episode_prune(tmp_path: Path) -> None:
    db = str(tmp_path / "mixed_prune.db")
    mm = MemoryMesh(db_path=db)
    try:
        ep_id = mm.add_episode(
            raw_text="api temp flag is on and database is PostgreSQL",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        expired_res = mm.remember(
            subject="service:api",
            predicate="temp_flag",
            value="on",
            quote="api temp flag is on",
            source_class=SourceClass.AUTHORITATIVE_USER,
            episode_id=ep_id,
            context={"expires_at": "2020-01-01T00:00:00Z"},
        )
        sibling_res = mm.remember(
            subject="service:api",
            predicate="database",
            value="PostgreSQL",
            quote="database is PostgreSQL",
            source_class=SourceClass.AUTHORITATIVE_USER,
            episode_id=ep_id,
        )

        # Unauthorized agent cannot retract a claim
        with pytest.raises(PermissionError):
            mm.retract_claim(expired_res["claim_id"], reason="nope", retracted_by="untrusted@external")
    finally:
        mm.close()

    cutoff = datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc)
    out = run_prune(tmp_path, db_path=db, now=cutoff)
    assert out["expired_count"] == 1
    assert out["pruned_count"] == 1
    assert not out.get("skipped_mixed")
    assert out["expired"][0]["expires_at"] == "2020-01-01T00:00:00Z"

    mm2 = MemoryMesh(db_path=db)
    try:
        expired_fact = mm2.store.get_fact(expired_res["claim_id"])
        sibling_fact = mm2.store.get_fact(sibling_res["claim_id"])
        assert expired_fact is not None and expired_fact["status"] == "RETRACTED"
        assert sibling_fact is not None and sibling_fact["status"] == "ACTIVE"
    finally:
        mm2.close()


def test_remember_note_ttl_preserved_on_extracted_claim(tmp_path: Path) -> None:
    srv, mm = create_mcp_server(
        db_path=str(tmp_path / "note_ttl.db"),
        agent_id="claude-code@local",
        profile="core",
    )
    try:
        tools = {t.name: t for t in srv._tool_manager.list_tools()}
        note_fn = tools["remember_note"].fn

        res = note_fn(note="Server A uses Python 3.12 in prod", ttl_days=5)
        assert "error" not in res
        assert res["mode"] == "extracted"

        active = [f for f in mm.store.list_facts() if f.get("status") == "ACTIVE"]
        assert len(active) >= 1
        assert all((f.get("context") or {}).get("expires_at") for f in active)
    finally:
        mm.close()


def test_remember_batch_populates_vectors(tmp_path: Path) -> None:
    db = str(tmp_path / "batch_vec.db")
    mm = MemoryMesh(db_path=db)
    try:
        vi = VectorIndex(db)
        assert vi.has_vectors() is False

        mm.remember_batch(
            [
                {
                    "raw_text": "Service payments uses PostgreSQL",
                    "source_id": "doc-1",
                    "source_class": SourceClass.AUTHORITATIVE_USER,
                    "claims": [
                        {
                            "subject": "service:payments",
                            "predicate": "database",
                            "value": "PostgreSQL",
                            "quote": "Service payments uses PostgreSQL",
                        }
                    ],
                }
            ]
        )

        assert vi.has_vectors() is True
    finally:
        mm.close()


def test_redact_claim_payload_hydrates_context_sha256() -> None:
    import hashlib

    mm = MemoryMesh(db_path=":memory:")
    try:
        ctx = {"env": "prod", "region": "ap-south-1"}
        raw_ctx = json.dumps(ctx, sort_keys=True)
        sha = hashlib.sha256(raw_ctx.encode("utf-8")).hexdigest()
        mm.store.put_blobs({sha: raw_ctx})
        payload = {
            "quote": "db is postgres",
            "value": "PostgreSQL",
            "context": {},
            "context_sha256": sha,
        }
        out = mm._redact_claim_payload("ep-1", payload, tombstoned=set())
        assert out["context"] == ctx
    finally:
        mm.close()
