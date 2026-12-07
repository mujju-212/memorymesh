"""Integration tests for Layer 2 MCP server, capture/extractor, and Layer 3 hub sync."""

import asyncio
import json

from fastapi.testclient import TestClient

from memorymesh.capture.extractor import extract_claims, ingest_transcript
from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.capture.scrub import scrub_secrets
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import Role, SourceClass
from memorymesh.mcp_server.server import create_mcp_server
from memorymesh.sync.client import SyncClient
from memorymesh.sync.hub import create_hub_app


def test_secret_scrubbing_and_rule_extractor():
    dirty = "Server A runs Python 3.12 in prod with token sk-1234567890abcdef1234 and password=supersecretvalue."
    clean = scrub_secrets(dirty)
    assert "sk-1234567890" not in clean
    assert "supersecretvalue" not in clean
    assert "[REDACTED_API_KEY]" in clean
    assert "password=[REDACTED]" in clean

    claims = extract_claims_rule_based(
        "Server A migrated to Python 3.12 in prod on 2026-11-01. Could Server A also use 3.13? Wait—what version?",
        occurred_at="2026-11-10T00:00:00Z",
        role=Role.TOOL_OUTPUT,
    )
    assert len(claims) == 1
    assert claims[0]["subject"] == "Server A"
    assert claims[0]["predicate"] == "python_version"
    assert claims[0]["value"] == "3.12"
    assert claims[0]["context"] == {"env": "prod"}
    assert claims[0]["event_type"] == "UPDATE"
    assert claims[0]["valid_from"] == "2026-11-01T00:00:00.000000Z"

    # Assistant role is skipped
    assert extract_claims_rule_based("Server A uses Python 3.10.", occurred_at="2026-01-01T00:00:00Z", role=Role.ASSISTANT) == []


def test_llm_extractor_mock_and_transcript_ingest(tmp_path):
    transcript = tmp_path / "session.jsonl"
    rows = [
        {"role": "TOOL_OUTPUT", "source_id": "ci-deploy-bot", "source_class": "SYSTEM_OF_RECORD", "occurred_at": "2026-01-01T00:00:00Z", "text": "Server A runs Python 3.10 in prod. api_key=mysecret12345"},
        {"role": "ASSISTANT", "source_id": "assistant", "occurred_at": "2026-01-02T00:00:00Z", "text": "Server A runs Python 2.7."},
        {"role": "WEB", "source_id": "web-scraper", "occurred_at": "2026-01-03T00:00:00Z", "text": "Server A runs Python 2.7 in prod."},
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

    mm = MemoryMesh(":memory:")
    res = ingest_transcript(mm, transcript, agent_id="admin@local")
    assert res["skipped_assistant"] == 1
    assert res["episodes_processed"] == 2
    rec = mm.recall(subject="Server A", predicate="python_version", context={"env": "prod"})
    assert [b["value"] for b in rec["primary_beliefs"]] == ["3.10"]

    # Mock LLM extractor validates quote in episode
    def fake_llm(_prompt: str) -> str:
        return json.dumps([
            {"subject": "db-1", "predicate": "db_port", "value": "5432", "quote": "db-1 uses port 5432", "assertion": True},
            {"subject": "db-1", "predicate": "db_port", "value": "9999", "quote": "hallucinated quote", "assertion": True},
        ])

    extracted = extract_claims("db-1 uses port 5432 in prod.", "2026-01-01T00:00:00Z", llm_fn=fake_llm)
    assert len(extracted) == 1
    assert extracted[0]["value"] == "5432"
    mm.close()


def test_mcp_server_tools_and_permissions(tmp_path):
    db_file = tmp_path / "mcp.db"
    server, mm = create_mcp_server(db_path=str(db_file), agent_id="claude-code@laptop")

    async def _run():
        tools = await server.list_tools()
        names = {t.name for t in tools}
        assert {"remember", "recall", "history", "explain", "list_disputes", "resolve_dispute"}.issubset(names)

        # Spoofed SYSTEM_OF_RECORD rejected by agent allowed_source_classes or capped
        spoof_res = await server.call_tool(
            "remember",
            {
                "subject": "Server A",
                "predicate": "python_version",
                "value": "3.10",
                "quote": "3.10",
                "source_class": "SYSTEM_OF_RECORD",
            },
        )
        # call_tool returns list of content / tuple depending on mcp 2.x; verify DB unchanged
        assert len(mm.store.list_facts()) == 0

        await server.call_tool(
            "remember",
            {
                "subject": "Server A",
                "predicate": "python_version",
                "value": "3.10",
                "quote": "Server A uses 3.10",
                "source_class": "AUTHORITATIVE_USER",
                "context": {"env": "prod"},
                "valid_from": "2026-01-01T00:00:00Z",
            },
        )
        assert len(mm.store.list_facts()) == 1
        brief_txt = mm.brief(["Server A"], context={"env": "prod"})
        assert "3.10" in brief_txt

    asyncio.run(_run())
    mm.close()


def test_hub_sync_cross_agent_dispute_and_determinism():
    tokens = {"claude-code@laptop": "tok-claude", "codex-cli@laptop": "tok-codex"}
    app, hub_mm = create_hub_app(":memory:", agent_tokens=tokens)
    tc = TestClient(app)

    node_a = MemoryMesh(":memory:")
    node_b = MemoryMesh(":memory:")

    node_a.remember(
        subject="Server A",
        predicate="owner",
        value="Team Alpha",
        quote="owner Team Alpha",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="claude-code@laptop",
        valid_from="2026-06-01T09:00:00Z",
        valid_from_explicit=False,
    )
    node_b.remember(
        subject="Server A",
        predicate="owner",
        value="Team Beta",
        quote="owner Team Beta",
        source_id="eng-bob",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="codex-cli@laptop",
        valid_from="2026-06-01T10:00:00Z",
        valid_from_explicit=False,
    )

    client_a = SyncClient(node_a, "http://testserver", "claude-code@laptop", token="tok-claude", client=tc)
    client_b = SyncClient(node_b, "http://testserver", "codex-cli@laptop", token="tok-codex", client=tc)

    client_a.sync()
    client_b.sync()
    client_a.pull()

    # Both replicas and the hub converge to identical derived state hash and DISPUTED state
    assert node_a.store.derived_state_hash() == hub_mm.store.derived_state_hash()
    assert node_b.store.derived_state_hash() == hub_mm.store.derived_state_hash()

    res_a = node_a.recall(subject="Server A", predicate="owner", now="2026-06-02T00:00:00Z")
    assert res_a["abstain"] is True
    assert {c["agent"] for c in res_a["disputes"][0]["claims"]} == {"claude-code@laptop", "codex-cli@laptop"}

    client_a.close()
    client_b.close()
    node_a.close()
    node_b.close()
    hub_mm.close()


def test_capture_sync_and_tombstone_blob_convergence(tmp_path):
    tokens = {"claude-code@laptop": "tok-claude", "admin@local": "tok-admin"}
    app, hub_mm = create_hub_app(":memory:", agent_tokens=tokens)
    tc = TestClient(app)

    transcript = tmp_path / "cap.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "role": "USER",
                "source_id": "eng-alice",
                "source_class": "AUTHORITATIVE_USER",
                "occurred_at": "2026-06-01T09:00:00Z",
                "text": "Server A runs Python 3.12 in prod. api_key=secretvalue12345",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    node_a = MemoryMesh(":memory:")
    node_b = MemoryMesh(":memory:")
    ing = ingest_transcript(node_a, transcript, agent_id="claude-code@laptop")
    assert ing["claims_ingested"] == 1
    assert ing["results"][0]["fact_status"] == "ACTIVE"
    ep_id = ing["results"][0]["episode_id"]

    client_a = SyncClient(node_a, "http://testserver", "claude-code@laptop", token="tok-claude", client=tc)
    client_b = SyncClient(node_b, "http://testserver", "admin@local", token="tok-admin", client=tc)

    push_res = client_a.push()
    assert len(push_res["accepted_ids"]) == 2
    pull_b = client_b.pull()
    assert pull_b["new_events"] == 2
    assert node_b.store.derived_state_hash() == hub_mm.store.derived_state_hash()
    assert node_b.recall(subject="Server A", predicate="python_version", context={"env": "prod"})["primary_beliefs"][0]["value"] == "3.12"

    # Admin tombstones on node_b and pushes to hub; node_a pulls and deletes local blobs.
    node_b.forget_episode(ep_id, "cleanup", redacted_by="admin@local")
    client_b.push()
    client_a.pull()

    ep_sha = node_a.store.get_event(ep_id).payload["content_sha256"]
    assert hub_mm.store.get_blob(ep_sha) is None
    assert node_a.store.get_blob(ep_sha) is None
    assert node_b.store.get_blob(ep_sha) is None
    assert node_a.store.derived_state_hash() == hub_mm.store.derived_state_hash()

    client_a.close()
    client_b.close()
    node_a.close()
    node_b.close()
    hub_mm.close()
