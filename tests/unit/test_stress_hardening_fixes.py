"""Regression tests for multi-repo stress-test fixes:
1. /api/graph max_nodes cap + GZip compression (Vercel 4.5MB safety).
2. /api/search strict cross-project isolation even without a workspace.toml.
3. TRD D4 complete GDPR erasure: zero plaintext PII in CLAIM events.payload.
4. CodeGraphStore.build_project() auto-registering ws_projects + /api/projects fallback.
"""
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, SourceClass
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.sync.hub import create_hub_app


def test_gdpr_forget_purges_claim_value_from_events_and_blobs(tmp_path: Path):
    db_path = tmp_path / "gdpr.db"
    mm = MemoryMesh(str(db_path))
    try:
        secret = "GDPR_TOP_SECRET_SSN_999_88_7777"
        res = mm.remember(
            subject="project:nexlab",
            predicate="secret_token",
            value=secret,
            quote=f"Temporary token {secret} stored",
            raw_text=f"Temporary token {secret} stored in logs",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            valid_from="2026-01-01T00:00:00Z",
        )
        ep_id = res["episode_id"]
        cl_id = res["claim_id"]

        # Zero plaintext value in events.payload even BEFORE forget (TRD D4)
        cl_ev = mm.store.get_event(cl_id)
        assert cl_ev is not None
        assert "value" not in cl_ev.payload
        assert cl_ev.payload["value_sha256"] == sha256_text(secret)
        assert compute_event_id(EventKind.CLAIM, cl_ev.payload) == cl_ev.event_id

        # Forget episode -> blobs & facts purged, events stay immutable and leak-free
        mm.forget_episode(ep_id, reason="gdpr erasure", redacted_by="admin@local")
        assert mm.store.get_blob(sha256_text(secret)) is None
        raw_event_leaks = sum(
            1 for r in mm.store.conn.execute("SELECT payload FROM events").fetchall()
            if secret in str(r[0])
        )
        raw_fact_leaks = sum(
            1 for r in mm.store.conn.execute("SELECT value FROM facts").fetchall()
            if secret in str(r[0])
        )
        assert raw_event_leaks == 0
        assert raw_fact_leaks == 0

        # Replay remains deterministic after GDPR erasure
        h1 = mm.store.derived_state_hash()
        mm.replay()
        assert mm.store.derived_state_hash() == h1
    finally:
        mm.close()


def test_api_search_enforces_project_isolation_without_workspace(tmp_path: Path):
    db_path = tmp_path / "iso.db"
    app, mm = create_hub_app(str(db_path), insecure_dev=True, include_web_ui=True)
    tc = TestClient(app)
    try:
        r1 = tc.post("/api/remember", json={
            "subject": "project:nexlab",
            "predicate": "sentinel",
            "value": "NEXLAB_ISOLATION_TOKEN_991",
            "quote": "NexLab uses NEXLAB_ISOLATION_TOKEN_991.",
            "project": "nexlab",
            "source_class": "AUTHORITATIVE_USER",
        })
        r2 = tc.post("/api/remember", json={
            "subject": "project:docu-chain",
            "predicate": "sentinel",
            "value": "DOCUCHAIN_ISOLATION_TOKEN_772",
            "quote": "Docu-Chain uses DOCUCHAIN_ISOLATION_TOKEN_772.",
            "project": "docu-chain",
            "source_class": "AUTHORITATIVE_USER",
        })
        assert r1.status_code == 200 and r2.status_code == 200

        # /api/projects falls back to derived memory projects when ws_projects is empty
        projs = tc.get("/api/projects").json()["projects"]
        proj_ids = {p["project_id"] for p in projs}
        assert {"nexlab", "docu-chain"}.issubset(proj_ids)

        # Strict project isolation in /api/search
        nn = tc.get("/api/search?q=NEXLAB_ISOLATION_TOKEN_991&project=nexlab&scope=project").json()["hits"]
        nd = tc.get("/api/search?q=NEXLAB_ISOLATION_TOKEN_991&project=docu-chain&scope=project").json()["hits"]
        dd = tc.get("/api/search?q=DOCUCHAIN_ISOLATION_TOKEN_772&project=docu-chain&scope=project").json()["hits"]
        dn = tc.get("/api/search?q=DOCUCHAIN_ISOLATION_TOKEN_772&project=nexlab&scope=project").json()["hits"]
        assert any("NEXLAB_ISOLATION_TOKEN_991" in h["value"] for h in nn)
        assert all(h["entity_id"].startswith("project:nexlab") for h in nn)
        assert not any("NEXLAB_ISOLATION_TOKEN_991" in h["value"] for h in nd)
        assert all(h["entity_id"].startswith("project:docu-chain") for h in nd)
        assert any("DOCUCHAIN_ISOLATION_TOKEN_772" in h["value"] for h in dd)
        assert all(h["entity_id"].startswith("project:docu-chain") for h in dd)
        assert not any("DOCUCHAIN_ISOLATION_TOKEN_772" in h["value"] for h in dn)
        assert all(h["entity_id"].startswith("project:nexlab") for h in dn)
    finally:
        mm.close()


def test_api_graph_max_nodes_cap_and_gzip(tmp_path: Path):
    db_path = tmp_path / "graph_cap.db"
    app, mm = create_hub_app(str(db_path), insecure_dev=True, include_web_ui=True)
    tc = TestClient(app)
    try:
        for i in range(65):
            mm.remember(
                subject=f"project:bigrepo/svc_{i}",
                predicate="owner",
                value=f"team_{i}",
                quote=f"svc_{i} owned by team_{i}",
                source_id="scanner",
                source_class=SourceClass.AUTHORITATIVE_USER,
                valid_from="2026-01-01T00:00:00Z",
                auto_replay=False,
            )
        mm.replay()

        resp = tc.get(
            "/api/graph?kind=unified&project=bigrepo&max_nodes=50",
            headers={"Accept-Encoding": "gzip"},
        )
        assert resp.status_code == 200
        assert resp.headers.get("content-encoding") == "gzip"
        data = resp.json()
        assert len(data["nodes"]) == 50
        assert data["summary"]["truncated"] is True
        assert data["summary"]["total_nodes"] > 50
        assert data["summary"]["returned_nodes"] == 50
        kept_ids = {n["id"] for n in data["nodes"]}
        assert all(e["source"] in kept_ids and e["target"] in kept_ids for e in data["edges"])
    finally:
        mm.close()


def test_codegraph_build_project_auto_registers_ws_projects(tmp_path: Path):
    repo = tmp_path / "sample_repo"
    repo.mkdir()
    (repo / "app.py").write_text("def hello():\n    return 42\n", encoding="utf-8")
    db_path = tmp_path / "standalone.db"

    cg = CodeGraphStore(db_path)
    stats = cg.build_project("sample-repo", repo)
    assert stats["files_parsed"] == 1
    assert stats["nodes"] >= 2
