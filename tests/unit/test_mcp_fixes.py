"""Tests for P1 MCP integration fixes: hub token + cleanup, structured errors, ingest gate, echo scoping."""

import asyncio
import json

from memorymesh.core.engine import MemoryMesh
from memorymesh.mcp_server.server import create_mcp_server


def _tool_payload(result) -> dict:
    """Extract the tool's returned dict from an mcp 2.x CallToolResult."""
    sc = getattr(result, "structuredContent", None)
    if isinstance(sc, dict):
        return sc
    for c in getattr(result, "content", None) or []:
        if getattr(c, "type", None) == "text":
            return json.loads(c.text)
    raise AssertionError(f"no structured content in tool result: {result!r}")


def test_sync_passes_hub_token_and_closes_client(monkeypatch, tmp_path):
    import memorymesh.sync.client as sync_client_mod

    captured: dict = {}

    class FakeSyncClient:
        def __init__(self, mm, hub_url, agent_id, token=None, client=None):
            captured["hub_url"] = hub_url
            captured["agent_id"] = agent_id
            captured["token"] = token
            captured["closed"] = False

        def sync(self):
            return {"push": {"pushed": 0}, "pull": {"pulled_total": 0, "new_events": 0}}

        def close(self):
            captured["closed"] = True

    monkeypatch.setattr(sync_client_mod, "SyncClient", FakeSyncClient)
    monkeypatch.setenv("MEMORYMESH_HUB_URL", "http://hub.example")
    monkeypatch.setenv("MEMORYMESH_HUB_TOKEN", "secret-token-123")

    server, mm = create_mcp_server(db_path=str(tmp_path / "mcp.db"), agent_id="agent-x")
    try:
        result = asyncio.run(server.call_tool("sync", {}))
        payload = _tool_payload(result)
        assert captured["token"] == "secret-token-123"
        assert captured["hub_url"] == "http://hub.example"
        assert captured["agent_id"] == "agent-x"
        assert captured["closed"] is True
        assert payload["push"]["pushed"] == 0
    finally:
        mm.close()


def test_sync_without_token_env_passes_none(monkeypatch, tmp_path):
    import memorymesh.sync.client as sync_client_mod

    captured: dict = {}

    class FakeSyncClient:
        def __init__(self, mm, hub_url, agent_id, token=None, client=None):
            captured["token"] = token
            captured["closed"] = False

        def sync(self):
            return {"push": {}, "pull": {}}

        def close(self):
            captured["closed"] = True

    monkeypatch.setattr(sync_client_mod, "SyncClient", FakeSyncClient)
    monkeypatch.setenv("MEMORYMESH_HUB_URL", "http://hub.example")
    monkeypatch.delenv("MEMORYMESH_HUB_TOKEN", raising=False)

    server, mm = create_mcp_server(db_path=str(tmp_path / "mcp.db"), agent_id="agent-x")
    try:
        asyncio.run(server.call_tool("sync", {}))
        assert captured["token"] is None
        assert captured["closed"] is True
    finally:
        mm.close()


def test_remember_invalid_source_class_returns_error_dict_not_exception(tmp_path):
    server, mm = create_mcp_server(db_path=str(tmp_path / "mcp.db"), agent_id="agent-x")
    try:
        result = asyncio.run(
            server.call_tool(
                "remember",
                {
                    "subject": "Server A",
                    "predicate": "python_version",
                    "value": "3.12",
                    "quote": "Server A uses 3.12",
                    "source_class": "NOT_A_REAL_CLASS",
                },
            )
        )
        payload = _tool_payload(result)
        assert payload.get("error") == "invalid_argument"
        assert "NOT_A_REAL_CLASS" in payload.get("detail", "")
        assert len(mm.store.list_facts()) == 0

        # invalid event_type is also a structured error
        result2 = asyncio.run(
            server.call_tool(
                "remember",
                {
                    "subject": "Server A",
                    "predicate": "python_version",
                    "value": "3.12",
                    "quote": "Server A uses 3.12",
                    "event_type": "BOGUS_EVENT",
                },
            )
        )
        payload2 = _tool_payload(result2)
        assert payload2.get("error") == "invalid_argument"
        assert len(mm.store.list_facts()) == 0
    finally:
        mm.close()


def test_echo_scoped_to_matching_context_and_value():
    mm = MemoryMesh(":memory:")
    try:
        # Fact A in {env: prod}
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A uses Python 3.12 in prod",
            context={"env": "prod"},
            agent_id="agent-x",
            valid_from="2026-01-01T00:00:00Z",
            recorded_at="2026-01-01T00:00:00Z",
        )
        # Agent X recalls it (logged in recall_log at the given now)
        rec = mm.recall(
            subject="Server A",
            predicate="python_version",
            agent_id="agent-x",
            now="2026-01-01T12:00:00Z",
        )
        assert rec["primary_beliefs"], "expected the prod fact to be recalled and logged"

        # Same entity/predicate, DIFFERENT value in {env: staging}, inferred basis:
        # must NOT be marked echo even though some partition fact was recently recalled.
        res_staging = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.13",
            quote="Server A uses Python 3.13 in staging",
            context={"env": "staging"},
            agent_id="agent-x",
            evidence_basis="INFERRED",
            valid_from="2026-01-02T00:00:00Z",
            recorded_at="2026-01-02T00:00:00Z",
        )
        staging_outcome = (res_staging.get("decision") or {}).get("outcome")
        assert staging_outcome != "CORROBORATE_ECHO", f"staging claim wrongly marked echo: {staging_outcome}"

        # Same value + same context within the echo window: IS an echo.
        res_echo = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A uses Python 3.12 in prod again",
            context={"env": "prod"},
            agent_id="agent-x",
            evidence_basis="INFERRED",
            valid_from="2026-01-02T06:00:00Z",
            recorded_at="2026-01-02T06:00:00Z",
        )
        echo_outcome = (res_echo.get("decision") or {}).get("outcome")
        assert echo_outcome == "CORROBORATE_ECHO", f"expected CORROBORATE_ECHO, got: {echo_outcome}"
    finally:
        mm.close()


def test_mcp_structured_errors_across_all_tools(monkeypatch, tmp_path):
    import httpx
    import memorymesh.sync.client as sync_client_mod

    server, mm = create_mcp_server(
        db_path=str(tmp_path / "mcp.db"),
        agent_id="claude-code@laptop",
        hub_url="http://hub.example",
    )
    try:
        # Non-admin calling admin tools -> structured permission_denied
        for tool_name, args in (
            ("resolve_dispute", {"winner_claim_id": "c1", "loser_claim_ids": ["c2"], "reason": "r"}),
            ("retract_episode", {"episode_id": "ep1", "reason": "r"}),
            ("forget_episode", {"episode_id": "ep1", "reason": "r"}),
        ):
            res = _tool_payload(asyncio.run(server.call_tool(tool_name, args)))
            assert res["error"] == "permission_denied"

        # Missing transcript file -> structured file_not_found
        missing = _tool_payload(
            asyncio.run(server.call_tool("ingest_transcript", {"path": str(tmp_path / "missing.jsonl")}))
        )
        assert missing["error"] == "file_not_found"

        # Invalid recall arguments -> structured invalid_argument
        bad_recall = _tool_payload(
            asyncio.run(server.call_tool("recall", {"subject": "Server A", "context_mode": "bogus"}))
        )
        assert bad_recall["error"] == "invalid_argument"

        # Sync HTTP error -> structured sync_error
        class FailingSyncClient:
            def __init__(self, mm, hub_url, agent_id, token=None, client=None):
                pass

            def sync(self):
                raise httpx.ConnectError("hub unreachable")

            def close(self):
                pass

        monkeypatch.setattr(sync_client_mod, "SyncClient", FailingSyncClient)
        sync_err = _tool_payload(asyncio.run(server.call_tool("sync", {})))
        assert sync_err["error"] == "sync_error"
    finally:
        mm.close()


def test_mcp_recall_context_mode_and_ci_bot_ingest(tmp_path):
    # 1. recall context_mode="applicable" vs "filter"
    server, mm = create_mcp_server(db_path=str(tmp_path / "mcp.db"), agent_id="claude-code@laptop")
    try:
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="Server A uses 3.11 in prod batch-worker",
            context={"env": "prod", "service": "batch-worker"},
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A uses 3.12 in prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
        )
        app_res = _tool_payload(
            asyncio.run(
                server.call_tool(
                    "recall",
                    {"subject": "Server A", "predicate": "python_version", "context": {"env": "prod"}, "context_mode": "applicable"},
                )
            )
        )
        assert {b["value"] for b in app_res["primary_beliefs"]} == {"3.12"}

        flt_res = _tool_payload(
            asyncio.run(
                server.call_tool(
                    "recall",
                    {"subject": "Server A", "predicate": "python_version", "context": {"env": "prod"}, "context_mode": "filter"},
                )
            )
        )
        assert {b["value"] for b in flt_res["primary_beliefs"]} == {"3.11"}
    finally:
        mm.close()

    # 2. ci-bot@prod can ingest SYSTEM_OF_RECORD transcripts via MCP (no hardcoded AUTHORITATIVE_USER block)
    transcript = tmp_path / "ci.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "role": "TOOL_OUTPUT",
                "source_id": "ci-deploy-bot",
                "source_class": "SYSTEM_OF_RECORD",
                "occurred_at": "2026-01-01T00:00:00Z",
                "text": "Server A runs Python 3.12 in prod.",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ci_server, ci_mm = create_mcp_server(db_path=str(tmp_path / "ci.db"), agent_id="ci-bot@prod")
    try:
        res = _tool_payload(asyncio.run(ci_server.call_tool("ingest_transcript", {"path": str(transcript)})))
        assert res["claims_ingested"] == 1
        assert res["results"][0]["fact_status"] == "ACTIVE"
    finally:
        ci_mm.close()
