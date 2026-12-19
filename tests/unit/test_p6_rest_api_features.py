"""Unit tests for P6 Track 3 REST API features (TTL, retract-claim, doctor, prune, summary)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from memorymesh.core.events import EvidenceBasis, Role, SourceClass
from memorymesh.sync.hub import create_hub_app


def _make_client(tmp_path: Path):
    db_path = tmp_path / "memory.db"
    app, mm = create_hub_app(str(db_path), insecure_dev=True, include_web_ui=True)
    return TestClient(app), mm, db_path


def test_remember_ttl_days_and_validation(tmp_path: Path):
    tc, mm, _ = _make_client(tmp_path)
    try:
        bad = tc.post(
            "/api/remember",
            json={
                "subject": "service:api",
                "predicate": "note",
                "value": "temporary",
                "quote": "temporary note",
                "ttl_days": 0,
            },
        )
        assert bad.status_code == 400
        assert "ttl_days" in bad.json()["detail"]

        ok = tc.post(
            "/api/remember",
            json={
                "subject": "service:api",
                "predicate": "note",
                "value": "valid for a week",
                "quote": "valid for a week",
                "ttl_days": 7,
                "context": {"env": "staging"},
            },
        )
        assert ok.status_code == 200
        fact_id = ok.json()["claim_id"]
        facts = {f["fact_id"]: f for f in mm.store.list_facts()}
        ctx = facts[fact_id]["context"]
        assert ctx.get("env") == "staging"
        assert "expires_at" in ctx
        exp = datetime.fromisoformat(ctx["expires_at"].replace("Z", "+00:00"))
        delta_days = (exp - datetime.now(timezone.utc)).total_seconds() / 86400
        assert 6.5 <= delta_days <= 7.1
    finally:
        mm.close()


def test_retract_claim_preserves_sibling_in_same_episode(tmp_path: Path):
    tc, mm, _ = _make_client(tmp_path)
    try:
        ep = mm.remember_batch(
            [
                {
                    "raw_text": "uses python3.12 and postgres16",
                    "source_id": "test-batch",
                    "source_class": SourceClass.AUTHORITATIVE_USER,
                    "agent_id": "admin@local",
                    "role": Role.USER,
                    "claims": [
                        {
                            "subject": "service:billing",
                            "predicate": "runtime",
                            "value": "python3.12",
                            "quote": "uses python3.12",
                            "evidence_basis": EvidenceBasis.OBSERVED,
                        },
                        {
                            "subject": "service:billing",
                            "predicate": "database",
                            "value": "postgres16",
                            "quote": "postgres16",
                            "evidence_basis": EvidenceBasis.OBSERVED,
                        },
                    ],
                }
            ]
        )
        c1, c2 = ep["claim_ids"]

        res = tc.post(
            "/api/retract-claim",
            json={
                "claim_id": c1,
                "reason": "incorrect runtime",
                "agent_id": "admin@local",
            },
        )
        assert res.status_code == 200
        assert res.json()["claim_id"] == c1

        facts = {f["fact_id"]: f for f in mm.store.list_facts()}
        assert facts[c1]["status"] == "RETRACTED"
        assert facts[c2]["status"] == "ACTIVE"
    finally:
        mm.close()


def test_doctor_endpoint_returns_checks_and_summary(tmp_path: Path):
    tc, mm, _ = _make_client(tmp_path)
    try:
        res = tc.get("/api/doctor")
        assert res.status_code == 200
        data = res.json()
        assert "checks" in data and isinstance(data["checks"], list) and len(data["checks"]) > 0
        assert "summary" in data and isinstance(data["summary"], str)
    finally:
        mm.close()


def test_prune_dry_run_then_apply(tmp_path: Path):
    tc, mm, _ = _make_client(tmp_path)
    try:
        past = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        expired = mm.remember(
            subject="service:cache",
            predicate="note",
            value="stale note",
            quote="stale note",
            source_id="test-src",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
            role=Role.USER,
            context={"expires_at": past},
            evidence_basis=EvidenceBasis.OBSERVED,
        )
        exp_id = expired["claim_id"]

        dry = tc.post("/api/prune", json={"dry_run": True, "agent_id": "admin@local"})
        assert dry.status_code == 200
        dry_data = dry.json()
        assert dry_data["dry_run"] is True
        assert dry_data["expired_count"] == 1
        assert dry_data["pruned_count"] == 0

        applied = tc.post("/api/prune", json={"dry_run": False, "agent_id": "admin@local"})
        assert applied.status_code == 200
        app_data = applied.json()
        assert app_data["dry_run"] is False
        assert app_data["pruned_count"] == 1

        facts = {f["fact_id"]: f for f in mm.store.list_facts()}
        assert facts[exp_id]["status"] == "RETRACTED"
    finally:
        mm.close()


def test_summary_endpoint_returns_markdown(tmp_path: Path):
    tc, mm, _ = _make_client(tmp_path)
    try:
        tc.post(
            "/api/remember",
            json={
                "subject": "project:demo/app",
                "predicate": "framework",
                "value": "FastAPI",
                "quote": "Built with FastAPI",
            },
        )
        res = tc.get("/api/summary?project=demo")
        assert res.status_code == 200
        data = res.json()
        assert data["project"] == "demo"
        assert "# MemoryMesh Project Summary" in data["markdown"]
    finally:
        mm.close()
