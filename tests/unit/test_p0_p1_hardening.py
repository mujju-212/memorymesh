"""Regression tests for all P0 & P1 fixes from the 3-way adversarial QA audit."""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, SourceClass
from memorymesh.core.hashing import compute_event_id
from memorymesh.sync.github_repo import _index_cloud_codebase
from memorymesh.sync.hub import create_hub_app


def test_p0_gdpr_purges_all_four_fields_including_context_and_wal(tmp_path: Path):
    db_path = tmp_path / "gdpr_4fields.db"
    mm = MemoryMesh(str(db_path))
    try:
        secrets = {
            "raw": "PII_RAW_SECRET_114",
            "quote": "PII_QUOTE_SECRET_228",
            "value": "PII_VALUE_SECRET_339",
            "ctx": "PII_CONTEXT_SECRET_441",
        }
        res = mm.remember(
            subject="project:nexlab",
            predicate="secret_config",
            value=secrets["value"],
            quote=f"Config holds {secrets['quote']} and {secrets['value']}",
            raw_text=f"Log {secrets['raw']}: Config holds {secrets['quote']} and {secrets['value']}",
            context={"note": secrets["ctx"]},
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            valid_from="2026-12-01T00:00:00Z",
        )
        cl_ev = mm.store.get_event(res["claim_id"])
        assert cl_ev is not None
        assert "context" not in cl_ev.payload or not cl_ev.payload.get("context")
        assert cl_ev.payload.get("context_sha256")
        assert compute_event_id(EventKind.CLAIM, cl_ev.payload) == cl_ev.event_id

        # Forget episode -> must purge blobs, facts, FTS, AND WAL/disk bytes automatically
        mm.forget_episode(res["episode_id"], reason="GDPR 4-field audit", redacted_by="admin@local")

        # Verify 0 leaks across events table, facts table, blobs table
        events_dump = " ".join(str(r[0]) for r in mm.store.conn.execute("SELECT payload FROM events").fetchall())
        facts_dump = " ".join(str(r) for r in mm.store.conn.execute("SELECT * FROM facts").fetchall())
        blobs_dump = " ".join(str(r[0]) for r in mm.store.conn.execute("SELECT content FROM blobs").fetchall())
        for label, tok in secrets.items():
            assert tok not in events_dump, f"Leak in events for {label}"
            assert tok not in facts_dump, f"Leak in facts for {label}"
            assert tok not in blobs_dump, f"Leak in blobs for {label}"

        # Verify 0 leaks in raw SQLite .db and .db-wal bytes on disk
        db_bytes = db_path.read_bytes()
        wal_path = Path(f"{db_path}-wal")
        wal_bytes = wal_path.read_bytes() if wal_path.exists() else b""
        for label, tok in secrets.items():
            assert tok.encode("utf-8") not in db_bytes, f"Raw .db byte leak for {label}"
            assert tok.encode("utf-8") not in wal_bytes, f"Raw .db-wal byte leak for {label}"
    finally:
        mm.close()


def test_p1_idempotent_cloud_codebase_reindexing(tmp_path: Path):
    repo = tmp_path / "mini_repo"
    repo.mkdir()
    (repo / "app.py").write_text(
        'from fastapi import FastAPI\napp = FastAPI()\n@app.get("/health")\ndef health():\n    return {"ok": True}\n',
        encoding="utf-8",
    )
    mm = MemoryMesh(":memory:")
    try:
        r1 = _index_cloud_codebase(mm, repo, project_id="mini")
        ev_after_1 = mm.store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        f_after_1 = mm.store.conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        assert r1["files_indexed"] == 1
        assert ev_after_1 > 0

        # Re-index unchanged repo -> must append ZERO new events or facts
        _index_cloud_codebase(mm, repo, project_id="mini")
        ev_after_2 = mm.store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        f_after_2 = mm.store.conn.execute("SELECT COUNT(*) FROM facts").fetchone()[0]
        assert ev_after_2 == ev_after_1
        assert f_after_2 == f_after_1
    finally:
        mm.close()


def test_p1_disputes_review_queue_and_verify_draft_project_isolation(tmp_path: Path):
    db_path = tmp_path / "iso_p1.db"
    app, mm = create_hub_app(str(db_path), insecure_dev=True, include_web_ui=True)
    tc = TestClient(app)
    try:
        mm.remember(
            subject="project:nexlab",
            predicate="runner",
            value="Docker-Per-Language",
            quote="NexLab uses Docker-Per-Language",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2026-12-01T00:00:00Z",
        )
        mm.remember(
            subject="project:docu-chain",
            predicate="deployer",
            value="Hardhat",
            quote="Docu-Chain uses Hardhat",
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2026-12-01T00:00:00Z",
        )
        # /api/verify-draft with project="nexlab" must ONLY check nexlab facts (1 fact, not 2)
        vd = tc.post("/api/verify-draft", json={
            "draft_text": "NexLab uses Docker-Per-Language.",
            "project": "nexlab",
        })
        assert vd.status_code == 200
        assert vd.json()["checked_active_facts"] == 1

        # /api/disputes?project=nexlab must not leak docu-chain items in review_queue
        disp = tc.get("/api/disputes?project=nexlab").json()
        assert "docu-chain" not in str(disp["review_queue"]).lower()
    finally:
        mm.close()


def test_p1_overview_sanitized_when_unauthenticated(tmp_path: Path):
    db_path = tmp_path / "auth_ov.db"
    app, mm = create_hub_app(str(db_path), solo_token="secret-tok", include_web_ui=True)
    tc = TestClient(app)
    try:
        r_unauth = tc.get("/api/overview")
        assert r_unauth.status_code == 200
        body = r_unauth.json()
        assert body["authenticated"] is False
        assert body["db_path"] is None
        assert body["workspace_root"] is None
        assert body["projects"] == []
        assert body["counts"] == {}

        r_auth = tc.get("/api/overview", headers={"Authorization": "Bearer secret-tok"})
        assert r_auth.status_code == 200
        assert r_auth.json()["db_path"] == str(db_path)
    finally:
        mm.close()


def test_p1_verify_draft_catches_negated_and_retracted_facts():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="auth-service",
            predicate="supports_sso",
            value="true",
            polarity=False,
            quote="auth-service does not support SSO",
            source_id="ci-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-12-01T00:00:00Z",
        )
        res_neg = mm.verify_draft("The auth-service supports SSO with true.", subject="auth-service")
        assert res_neg["grounded"] is False
        assert any(c["kind"] == "DRAFT_NEGATED_FACT_CONTRADICTION" for c in res_neg["contradictions"])

        r_ret = mm.remember(
            subject="cache-layer",
            predicate="provider",
            value="redis-cluster",
            quote="cache-layer uses redis-cluster",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2026-12-01T00:00:00Z",
        )
        mm.retract_episode(r_ret["episode_id"], reason="wrong infra", retracted_by="admin@local")
        res_ret = mm.verify_draft("Our cache-layer uses redis-cluster.", subject="cache-layer")
        assert res_ret["grounded"] is False
        assert any(c["kind"] == "RETRACTED_VALUE_IN_DRAFT" for c in res_ret["contradictions"])
    finally:
        mm.close()


def test_p1_offline_api_ask_routes_codebase_categories(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    repo = tmp_path / "docu"
    (repo / "blockchain" / "contracts").mkdir(parents=True)
    (repo / "backend" / "app" / "routes").mkdir(parents=True)
    (repo / "blockchain" / "contracts" / "DocumentManager.sol").write_text(
        "pragma solidity ^0.8.20;\ncontract DocumentManager {}\n",
        encoding="utf-8",
    )
    (repo / "backend" / "app" / "routes" / "approvals.py").write_text(
        'from fastapi import APIRouter\nrouter = APIRouter()\n@router.post("/approve/{req_id}")\ndef approve(req_id: str):\n    return {"ok": True}\n',
        encoding="utf-8",
    )
    db_path = tmp_path / "ask.db"
    app, mm = create_hub_app(str(db_path), insecure_dev=True, include_web_ui=True)
    tc = TestClient(app)
    try:
        _index_cloud_codebase(mm, repo, project_id="docu-chain")
        r1 = tc.post("/api/ask", json={"question": "What smart contracts exist in Docu-Chain?", "project": "docu-chain"}).json()
        r2 = tc.post("/api/ask", json={"question": "What backend API endpoints exist in Docu-Chain?", "project": "docu-chain"}).json()
        assert len(r1["result"]["primary_beliefs"]) >= 1
        assert r1.get("answer")
        assert len(r2["result"]["primary_beliefs"]) >= 1
        assert r2.get("answer")
    finally:
        mm.close()


def test_p1_cli_forget_default_actor_and_top_level_db_flag(tmp_path: Path):
    from memorymesh.cli import main as cli_main

    db_path = tmp_path / "cli_forget.db"
    mm = MemoryMesh(str(db_path))
    try:
        res = mm.remember(
            subject="project:nexlab",
            predicate="api_key_note",
            value="secret-xyz",
            quote="API key is secret-xyz",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2026-12-01T00:00:00Z",
        )
        ep_id = res["episode_id"]
    finally:
        mm.close()

    # Top-level --db BEFORE subcommand + default admin actor must succeed (exit 0)
    rc = cli_main(["--db", str(db_path), "forget", "--episode-id", ep_id, "--reason", "CLI default test"])
    assert rc == 0

    # Explicit unauthorized actor must exit cleanly with code 2 (no raw traceback)
    rc_denied = cli_main([
        "forget",
        "--db", str(db_path),
        "--agent-id", "untrusted-bot",
        "--episode-id", ep_id,
        "--reason", "should fail cleanly",
    ])
    assert rc_denied == 2


def test_p1_http_error_sanitization_strips_internal_paths():
    from memorymesh.web_api import _safe_error_detail

    assert _safe_error_detail(RuntimeError("sqlite3.OperationalError: unable to open /tmp/secret.db"), "Operation failed") == "Operation failed"
    assert _safe_error_detail(ValueError("Traceback (most recent call last):\n  File '/working_dir/x.py'"), "Invalid request") == "Invalid request"
    assert _safe_error_detail(ValueError("Subject is required"), "Invalid request") == "Subject is required"


def test_p1_semantic_contradiction_precomputed_fast_and_accurate():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="api-gateway",
            predicate="auth_policy",
            value="no cookies allowed",
            quote="api-gateway does not use cookies",
            source_id="sec-team",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2026-12-01T00:00:00Z",
        )
        mm.remember(
            subject="api-gateway",
            predicate="session_storage",
            value="browser cookies",
            quote="api-gateway stores session in cookies",
            source_id="web-team",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2026-12-02T00:00:00Z",
        )
        clashes = mm.detect_semantic_contradictions(subject="api-gateway")
        assert len(clashes) >= 1
        assert any(c["kind"] == "NEGATION_CLASH" for c in clashes)
    finally:
        mm.close()
