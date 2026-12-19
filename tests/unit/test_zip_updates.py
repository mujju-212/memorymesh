"""Tests for the applied MemoryMesh source updates: alerts, decay, diff, export, ask, admin schema ops, CLI, and MCP."""

from __future__ import annotations

import asyncio
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from memorymesh.capture.extractor import extract_claims, make_llm_extractor
from memorymesh.cli import build_parser, main
from memorymesh.core.alerts import AlertDispatcher
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, FactStatus, SourceClass
from memorymesh.core.trust import apply_temporal_decay
from memorymesh.mcp_server.server import create_mcp_server
from memorymesh.sync.hub import create_hub_app


def _tool_payload(result) -> dict:
    sc = getattr(result, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    for c in getattr(result, "content", None) or []:
        if getattr(c, "type", None) == "text":
            return json.loads(c.text)
    raise AssertionError(f"no structured content in tool result: {result!r}")


def test_alert_dispatcher_dedup_isolation_and_engine_events(monkeypatch):
    received: list[dict] = []
    posts: list[tuple[str, dict]] = []

    def bad_cb(_alert: dict) -> None:
        raise RuntimeError("callback failure must be isolated")

    def fake_post(url: str, json: dict, timeout: float = 3.0):
        posts.append((url, json))
        raise RuntimeError("webhook down")

    monkeypatch.setattr("memorymesh.core.alerts.httpx.post", fake_post)

    dispatcher = AlertDispatcher(
        webhook_url="https://hooks.example.test/memorymesh",
        callbacks=[bad_cb, lambda a: received.append(a)],
    )
    mm = MemoryMesh(":memory:", alert_dispatcher=dispatcher)
    try:
        # 1. Quarantine alert
        mm.remember(
            subject="Server A",
            predicate="owner",
            value="Mallory",
            quote="Server A owner is Mallory",
            source_id="web-scraper",
            source_class=SourceClass.EXTERNAL_UNTRUSTED,
            valid_from="2026-01-01T00:00:00Z",
        )
        assert any(a["event"] == "SOURCE_QUARANTINED" for a in received)
        assert len(posts) >= 1

        # 2. Dispute alert
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5432",
            quote="db-1 port 5432",
            source_id="eng-alice",
            agent_id="claude-code@laptop",
            valid_from="2026-01-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5433",
            quote="db-1 port 5433",
            source_id="eng-bob",
            agent_id="codex-cli@laptop",
            valid_from="2026-01-01T10:00:00Z",
            valid_from_explicit=False,
        )
        assert any(a["event"] == "DISPUTE_OPENED" for a in received)

        # 3. Cascade alert
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A uses 3.10",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires <= 3.10",
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[{"entity": "Server A", "predicate": "python_version", "op": "<=", "value": "3.10"}],
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A upgraded to 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            event_type=EventType.UPDATE,
            valid_from="2026-02-01T00:00:00Z",
        )
        assert any(a["event"] == "CASCADE_INVALIDATED" for a in received)

        # Dedup prevents re-emitting identical alerts
        count_before = len(received)
        assert mm._emit_alerts_for_current_state() == 0
        assert len(received) == count_before
    finally:
        mm.close()


def test_hub_push_emits_alerts():
    alerts: list[dict] = []
    app, hub_mm = create_hub_app(":memory:", agent_tokens={"claude-code@laptop": "tok"})
    hub_mm.alert_dispatcher = AlertDispatcher(callbacks=[alerts.append])
    tc = TestClient(app)

    src = MemoryMesh(":memory:")
    try:
        src.remember(
            subject="Server A",
            predicate="owner",
            value="Untrusted",
            quote="Server A owner Untrusted",
            source_id="web-scraper",
            source_class=SourceClass.EXTERNAL_UNTRUSTED,
            agent_id="claude-code@laptop",
            valid_from="2026-01-01T00:00:00Z",
        )
        ev_payloads = []
        for ev in src.store.get_events():
            ev_blobs = {}
            for k in ("content_sha256", "quote_sha256", "value_sha256", "context_sha256"):
                sha = ev.payload.get(k)
                if sha:
                    b = src.store.get_blob(sha)
                    if b is not None:
                        ev_blobs[sha] = b
            ev_payloads.append(
                {
                    "event_id": ev.event_id,
                    "kind": ev.kind.value,
                    "payload": ev.payload,
                    "agent_id": ev.agent_id,
                    "recorded_at": ev.recorded_at.isoformat(),
                    "origin": ev.origin,
                    **({"blobs": ev_blobs} if ev_blobs else {}),
                }
            )
        resp = tc.post(
            "/v1/push",
            headers={"Authorization": "Bearer tok", "X-Agent-Id": "claude-code@laptop"},
            json={"agent_id": "claude-code@laptop", "events": ev_payloads},
        )
        assert resp.status_code == 200
        assert any(a["event"] == "SOURCE_QUARANTINED" for a in alerts)
    finally:
        src.close()
        hub_mm.close()


def test_temporal_decay_stale_warnings_and_case_insensitive_context():
    rec = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    ref = datetime(2026, 1, 31, 0, 0, tzinfo=timezone.utc)
    decayed, age_days = apply_temporal_decay(0.80, rec, ref, half_life_days=30.0)
    assert age_days == 30.0
    assert decayed == pytest.approx(0.40, abs=1e-4)

    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="api-gateway",
            predicate="api_latency",
            value="150ms",
            quote="api-gateway latency 150ms in PROD US",
            context={"env": "PROD", "region": "US", "service": "Edge"},
            valid_from="2026-01-01T00:00:00Z",
            recorded_at="2026-01-01T00:00:00Z",
        )
        # Case-insensitive matching on env and region; exact on service
        hit = mm.recall(
            subject="api-gateway",
            predicate="api_latency",
            context={"env": "prod", "region": "us", "service": "Edge"},
            now="2026-03-01T00:00:00Z",
            log_recall=False,
        )
        assert len(hit["primary_beliefs"]) == 1
        pb = hit["primary_beliefs"][0]
        assert pb["is_stale"] is True
        assert pb["effective_confidence"] < 0.50
        assert len(hit["stale_warnings"]) == 1

        miss = mm.recall(
            subject="api-gateway",
            predicate="api_latency",
            context={"env": "prod", "region": "us", "service": "edge"},
            now="2026-03-01T00:00:00Z",
            log_recall=False,
        )
        assert miss["primary_beliefs"] == []
    finally:
        mm.close()


def test_diff_export_graph_and_ask_and_admin_schema_ops():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A runs Python 3.10 in prod",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
            recorded_at="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin needs <= 3.10",
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
            recorded_at="2026-01-02T00:00:00Z",
            depends_on=[{"entity": "Server A", "predicate": "python_version", "context": {"env": "prod"}, "op": "<=", "value": "3.10"}],
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A migrated to Python 3.12 in prod",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            event_type=EventType.UPDATE,
            valid_from="2026-03-01T00:00:00Z",
            recorded_at="2026-03-01T00:00:00Z",
        )

        d = mm.diff("2026-01-15T00:00:00Z", "2026-03-15T00:00:00Z", subject="Server A")
        assert len(d["added"]) == 1
        assert len(d["superseded"]) == 1
        assert len(d["cascade_invalidated"]) == 1

        js = json.loads(mm.export_graph(fmt="json", subject="Server A"))
        assert len(js["nodes"]) == 3
        mmd = mm.export_graph(fmt="mermaid", subject="Server A")
        assert mmd.startswith("graph LR")
        gml = mm.export_graph(fmt="graphml", subject="Server A")
        ET.fromstring(gml)
        with pytest.raises(ValueError):
            mm.export_graph(fmt="dot")

        # Natural-language ask: as_of in Jan 2026 vs current
        a_hist = mm.ask("What python version was Server A running in prod in January 2026?")
        assert a_hist["parsed"]["intent"] == "as_of"
        assert [b["value"] for b in a_hist["result"]["primary_beliefs"]] == ["3.10"]

        a_cur = mm.ask("What is the current python version of srv_a in prod?")
        assert a_cur["parsed"]["subject"] == "Server A"
        assert [b["value"] for b in a_cur["result"]["primary_beliefs"]] == ["3.12"]

        # Unmapped predicate runs conflict resolution (single-valued) and can be promoted by admin
        mm.remember(
            subject="checkout-api",
            predicate="retry_limit",
            value="3",
            quote="checkout-api retry_limit is 3",
            valid_from="2026-01-01T00:00:00Z",
        )
        r_upd = mm.remember(
            subject="checkout-api",
            predicate="retry_limit",
            value="5",
            quote="checkout-api retry_limit updated to 5",
            event_type=EventType.UPDATE,
            valid_from="2026-02-01T00:00:00Z",
        )
        assert r_upd["decision"]["outcome"] == "REPLACE_UPDATE"

        with pytest.raises(PermissionError):
            mm.promote_predicate("retry_limit", admin_agent_id="claude-code@laptop")
        prom = mm.promote_predicate("retry_limit", cardinality="single", value_type="int", aliases=["max_retries"], admin_agent_id="admin@local")
        assert prom["promoted"] == "retry_limit"
        assert mm.recall(subject="checkout-api", predicate="max_retries")["primary_beliefs"][0]["value"] == "5"

        with pytest.raises(PermissionError):
            mm.register_alias("checkout-api", "srv-checkout", admin_agent_id="claude-code@laptop")
        reg_res = mm.register_alias("checkout-api", "srv-checkout", entity_type="Service", admin_agent_id="admin@local")
        assert reg_res["canonical_entity"] == "checkout-api"
        assert mm.ask("What is the max_retries of srv-checkout?")["result"]["primary_beliefs"][0]["value"] == "5"
    finally:
        mm.close()


def test_retraction_creates_retracted_fact_and_collapses_sole_premise():
    mm = MemoryMesh(":memory:")
    try:
        prem = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A runs erroneous310",
            valid_from="2026-01-01T00:00:00Z",
        )
        dep = mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires <= 3.10",
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[{"entity": "Server A", "predicate": "python_version", "op": "<=", "value": "3.10"}],
        )
        mm.retract_episode(prem["episode_id"], reason="erroneous report", retracted_by="admin@local")
        prem_fact = mm.store.get_fact(prem["claim_id"])
        dep_fact = mm.store.get_fact(dep["claim_id"])
        assert prem_fact is not None and prem_fact["status"] == FactStatus.RETRACTED.value
        assert dep_fact is not None and dep_fact["status"] == FactStatus.INVALIDATED_BY_CASCADE.value
        assert "premise_retracted:" in dep_fact["status_reason"]
        assert prem["claim_id"] not in mm.store.search_fts("3.10")
        assert mm.store.search_fts("erroneous310") == []
    finally:
        mm.close()


def test_make_llm_extractor_providers_and_extract_claims_default_time(monkeypatch):
    def fake_post(url: str, json: dict | None = None, headers: dict | None = None, timeout: float = 15.0):
        class _Resp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                payload = json_resp
                return payload

        if "generativelanguage" in url:
            json_resp = {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "text": json_module.dumps(
                                        [
                                            {
                                                "subject": "checkout-api",
                                                "predicate": "python_version",
                                                "value": "3.12",
                                                "quote": "checkout-api migrated to Python 3.12 in prod.",
                                                "context": {"env": "prod"},
                                                "assertion": True,
                                            }
                                        ]
                                    )
                                }
                            ]
                        }
                    }
                ]
            }
        elif "openai.com" in url:
            json_resp = {"choices": [{"message": {"content": "[]"}}]}
        else:
            json_resp = {"response": "[]"}
        return _Resp()

    import json as json_module
    monkeypatch.setattr("httpx.post", fake_post)
    monkeypatch.setenv("GEMINI_API_KEY", "test-gem-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-oai-key")

    gem_fn = make_llm_extractor("gemini")
    claims = extract_claims("checkout-api migrated to Python 3.12 in prod.", llm_fn=gem_fn)
    assert len(claims) == 1
    assert claims[0]["subject"] == "checkout-api"
    assert claims[0]["value"] == "3.12"

    assert make_llm_extractor("openai")("text", "2026-01-01T00:00:00Z") == "[]"
    assert make_llm_extractor("ollama")("prompt only") == "[]"
    with pytest.raises(ValueError):
        make_llm_extractor("unknown-provider")


def test_new_cli_and_mcp_tools(tmp_path, capsys):
    db = str(tmp_path / "v2.db")
    parser = build_parser()
    help_text = parser.format_help()
    for cmd in ("resolve", "retract", "forget", "diff", "export", "ask", "review-queue", "promote-predicate", "register-alias"):
        assert cmd in help_text

    assert main(["remember", "--db", db, "--subject", "Server A", "--predicate", "custom_flag", "--value", "on", "--quote", "Server A custom_flag is on"]) == 0
    capsys.readouterr()

    assert main(["review-queue", "--db", db]) == 0
    rq = json.loads(capsys.readouterr().out)
    assert any(item["kind"] == "UNMAPPED_PREDICATE" for item in rq)

    assert main(["promote-predicate", "--db", db, "--agent-id", "admin@local", "--name", "custom_flag", "--type", "string"]) == 0
    capsys.readouterr()

    assert main(["register-alias", "--db", db, "--agent-id", "admin@local", "--entity", "Server A", "--alias", "srv-alpha"]) == 0
    capsys.readouterr()

    assert main(["ask", "--db", db, "What is custom_flag of srv-alpha?"]) == 0
    ask_out = json.loads(capsys.readouterr().out)
    assert ask_out["result"]["primary_beliefs"][0]["value"] == "on"

    assert main(["export", "--db", db, "--format", "mermaid", "--subject", "Server A"]) == 0
    assert "graph LR" in capsys.readouterr().out

    assert main(["diff", "--db", db, "--from", "2025-01-01T00:00:00Z", "--to", "2027-01-01T00:00:00Z"]) == 0
    diff_out = json.loads(capsys.readouterr().out)
    assert len(diff_out["added"]) == 1

    # Verify MCP server exposes all 25 tools (18 core + 7 workspace) and enforces admin RBAC on admin tools
    server, mm = create_mcp_server(db_path=db, agent_id="claude-code@laptop")
    try:
        tools = asyncio.run(server.list_tools())
        names = {t.name for t in tools}
        assert len(names) == 26
        assert "verify_draft" in names
        assert "index_codebase" not in names
        assert {"diff_beliefs", "export_graph", "ask", "promote_predicate", "register_alias", "graph_insights", "get_context", "project_status", "init_project", "update_project", "project_pending", "impact", "verify_project"}.issubset(names)

        exp = _tool_payload(asyncio.run(server.call_tool("export_graph", {"fmt": "mermaid", "subject": "Server A"})))
        assert "graph LR" in exp["content"]

        asked = _tool_payload(asyncio.run(server.call_tool("ask", {"question": "What is custom_flag of Server A?"})))
        assert asked["result"]["primary_beliefs"][0]["value"] == "on"

        denied = _tool_payload(asyncio.run(server.call_tool("promote_predicate", {"name": "foo"})))
        assert denied["error"] == "permission_denied"
    finally:
        mm.close()
