"""Unit tests for P7 P0 fixes: MCP retract_claim, CLI retract-claim, and brief auto-ranking."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EvidenceBasis, Role, SourceClass
from memorymesh.mcp_server.server import CORE_MCP_TOOLS, create_mcp_server


def _list_tools_sync(server: Any) -> dict[str, Any]:
    if hasattr(server, "_tool_manager") and hasattr(server._tool_manager, "list_tools"):
        return {t.name: t for t in server._tool_manager.list_tools()}
    res = server.list_tools()
    if asyncio.iscoroutine(res):
        return {t.name: t for t in asyncio.run(res)}
    return {t.name: t for t in res}


def _seed_two_claims_same_episode(db_path: Path) -> tuple[str, str, str]:
    mm = MemoryMesh(db_path=str(db_path))
    try:
        ep = mm.remember_batch(
            [
                {
                    "raw_text": "checkout-service runs python-3.11 and uses postgres-16",
                    "source_id": "src-p7",
                    "source_class": SourceClass.AUTHORITATIVE_USER,
                    "agent_id": "admin@local",
                    "role": Role.USER,
                    "claims": [
                        {
                            "subject": "checkout-service",
                            "predicate": "runtime",
                            "value": "python-3.11",
                            "quote": "runs python-3.11",
                            "evidence_basis": EvidenceBasis.OBSERVED,
                        },
                        {
                            "subject": "checkout-service",
                            "predicate": "database",
                            "value": "postgres-16",
                            "quote": "uses postgres-16",
                            "evidence_basis": EvidenceBasis.OBSERVED,
                        },
                    ],
                }
            ]
        )
        ep_id = ep["episode_ids"][0]
        c1, c2 = ep["claim_ids"]
        return ep_id, c1, c2
    finally:
        mm.close()


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "memorymesh.cli", *args],
        capture_output=True,
        text=True,
        check=False,
    )


def test_mcp_retract_claim_present_in_core_and_full_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MEMORYMESH_MCP_PROFILE", raising=False)
    assert "retract_claim" in CORE_MCP_TOOLS

    core_srv, core_mm = create_mcp_server(db_path=str(tmp_path / "core.db"), profile="core")
    full_srv, full_mm = create_mcp_server(db_path=str(tmp_path / "full.db"), profile="full")
    try:
        assert "retract_claim" in _list_tools_sync(core_srv)
        assert "retract_claim" in _list_tools_sync(full_srv)
    finally:
        core_mm.close()
        full_mm.close()


def test_mcp_retract_claim_preserves_sibling_in_same_episode(tmp_path: Path) -> None:
    db_path = tmp_path / "mcp_retract.db"
    ep_id, claim_a, claim_b = _seed_two_claims_same_episode(db_path)

    server, mm = create_mcp_server(db_path=str(db_path), agent_id="admin@local", profile="core")
    try:
        tool_fn = _list_tools_sync(server)["retract_claim"].fn
        res = tool_fn(claim_id=claim_a, reason="obsolete runtime")
        assert "error" not in res
        assert res["claim_id"] == claim_a
        assert res["retraction_id"]

        facts = {f["fact_id"]: f for f in mm.store.list_facts() if f["episode_id"] == ep_id}
        assert facts[claim_a]["status"] == "RETRACTED"
        assert facts[claim_b]["status"] == "ACTIVE"
        assert facts[claim_b]["value"] == "postgres-16"
    finally:
        mm.close()


def test_cli_retract_claim_preserves_sibling_in_same_episode(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_retract.db"
    ep_id, claim_a, claim_b = _seed_two_claims_same_episode(db_path)

    proc = _run_cli(
        "retract-claim",
        "--db",
        str(db_path),
        "--claim-id",
        claim_a,
        "--reason",
        "bad extraction",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["claim_id"] == claim_a
    assert payload["retraction_id"]

    mm = MemoryMesh(db_path=str(db_path))
    try:
        facts = {f["fact_id"]: f for f in mm.store.list_facts() if f["episode_id"] == ep_id}
        assert facts[claim_a]["status"] == "RETRACTED"
        assert facts[claim_b]["status"] == "ACTIVE"
        assert facts[claim_b]["value"] == "postgres-16"
    finally:
        mm.close()


def test_cli_brief_without_subjects_auto_ranks_real_entities(tmp_path: Path) -> None:
    db_path = tmp_path / "brief.db"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        mm.remember(
            subject="billing-worker",
            predicate="queue",
            value="sqs-prod",
            quote="billing-worker consumes sqs-prod",
            source_id="src-brief",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
        )
        mm.remember(
            subject="payments-api",
            predicate="owner",
            value="team-fintech",
            quote="payments-api is owned by team-fintech",
            source_id="src-brief",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
        )
    finally:
        mm.close()

    proc = _run_cli("brief", "--db", str(db_path))
    assert proc.returncode == 0, proc.stderr
    out = proc.stdout
    assert "billing-worker" in out
    assert "payments-api" in out
    assert "Server A" not in out
    assert "db-1" not in out
    assert "api-gateway" not in out
