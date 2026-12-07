"""Cross-project regression tests for multi-hop cascades, impact dedup, and context search."""

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, Role, SourceClass


def test_cross_project_isolation_bitemporal_and_query_context():
    mm = MemoryMesh(":memory:")

    # Atlas prod & staging
    mm.remember(
        subject="Server A",
        predicate="python_version",
        value="3.10",
        quote="Atlas prod Server A runs Python 3.10.",
        source_id="ci-deploy-bot",
        source_class=SourceClass.SYSTEM_OF_RECORD,
        agent_id="ci-bot@prod",
        role=Role.TOOL_OUTPUT,
        context={"project": "atlas", "env": "prod"},
        valid_from="2026-01-10T00:00:00Z",
        recorded_at="2026-01-10T00:05:00Z",
    )
    mm.remember(
        subject="Server A",
        predicate="python_version",
        value="3.11",
        quote="Atlas staging Server A runs Python 3.11.",
        source_id="ci-deploy-bot",
        source_class=SourceClass.SYSTEM_OF_RECORD,
        agent_id="ci-bot@prod",
        role=Role.TOOL_OUTPUT,
        context={"project": "atlas", "env": "staging"},
        valid_from="2026-01-10T00:00:00Z",
        recorded_at="2026-01-10T00:05:00Z",
    )
    mm.remember(
        subject="db-1",
        predicate="db_port",
        value="5432",
        quote="Atlas db-1 listens on port 5432 in prod.",
        source_id="ci-deploy-bot",
        source_class=SourceClass.SYSTEM_OF_RECORD,
        agent_id="ci-bot@prod",
        role=Role.TOOL_OUTPUT,
        context={"project": "atlas", "env": "prod"},
        valid_from="2026-01-15T00:00:00Z",
        recorded_at="2026-01-15T00:05:00Z",
    )
    mm.remember(
        subject="api-gateway",
        predicate="owner",
        value="team-atlas",
        quote="Atlas api-gateway is owned by team-atlas.",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="claude-code@laptop",
        context={"project": "atlas"},
        valid_from="2026-01-20T00:00:00Z",
    )

    # Beacon project sharing entity names
    mm.remember(
        subject="api-gateway",
        predicate="owner",
        value="team-beacon",
        quote="Beacon api-gateway is owned by team-beacon.",
        source_id="eng-bob",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="codex-cli@laptop",
        context={"project": "beacon"},
        valid_from="2026-02-01T00:00:00Z",
    )

    # Cipher dependent on Atlas Server A <= 3.11
    mm.remember(
        subject="ml-worker",
        predicate="supports_plugin",
        value="TensorBridgeV1",
        quote="Cipher ml-worker supports TensorBridgeV1 when Atlas prod Server A python <= 3.11.",
        source_id="eng-carol",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="gemini-cli@laptop",
        context={"project": "cipher", "env": "prod"},
        valid_from="2026-03-01T00:00:00Z",
        depends_on=[
            {
                "entity": "Server A",
                "predicate": "python_version",
                "context": {"project": "atlas", "env": "prod"},
                "op": "<=",
                "value": "3.11",
            }
        ],
    )

    # Upgrade Atlas prod Server A to 3.12 in June
    mm.remember(
        subject="Server A",
        predicate="python_version",
        value="3.12",
        quote="Atlas prod Server A upgraded to Python 3.12.",
        source_id="ci-deploy-bot",
        source_class=SourceClass.SYSTEM_OF_RECORD,
        agent_id="ci-bot@prod",
        role=Role.TOOL_OUTPUT,
        event_type=EventType.UPDATE,
        context={"project": "atlas", "env": "prod"},
        valid_from="2026-06-01T00:00:00Z",
        recorded_at="2026-06-01T00:05:00Z",
    )

    # Late-arriving July migration recorded in August
    mm.remember(
        subject="db-1",
        predicate="db_port",
        value="5439",
        quote="Atlas db-1 migrated to port 5439 in prod on July 1.",
        source_id="ci-deploy-bot",
        source_class=SourceClass.SYSTEM_OF_RECORD,
        agent_id="ci-bot@prod",
        role=Role.TOOL_OUTPUT,
        event_type=EventType.UPDATE,
        context={"project": "atlas", "env": "prod"},
        valid_from="2026-07-01T00:00:00Z",
        recorded_at="2026-08-15T00:00:00Z",
    )

    # Bi-temporal check
    r_before = mm.recall(
        subject="db-1",
        predicate="db_port",
        intent="as_of",
        as_of="2026-07-15T00:00:00Z",
        known_at="2026-07-20T00:00:00Z",
        context={"project": "atlas", "env": "prod"},
        log_recall=False,
    )
    r_after = mm.recall(
        subject="db-1",
        predicate="db_port",
        intent="as_of",
        as_of="2026-07-15T00:00:00Z",
        known_at="2026-09-01T00:00:00Z",
        context={"project": "atlas", "env": "prod"},
        log_recall=False,
    )
    assert [b["value"] for b in r_before["primary_beliefs"]] == ["5432"]
    assert [b["value"] for b in r_after["primary_beliefs"]] == ["5439"]

    # Free-text query matches context tags across entities
    q_atlas = mm.recall(query="atlas", now="2026-10-01T00:00:00Z", log_recall=False)
    atlas_entities = {(b["entity"], b["predicate"], b["value"]) for b in q_atlas["primary_beliefs"]}
    assert ("Server A", "python_version", "3.12") in atlas_entities
    assert ("Server A", "python_version", "3.11") in atlas_entities
    assert ("db-1", "db_port", "5439") in atlas_entities
    assert ("api-gateway", "owner", "team-atlas") in atlas_entities
    assert ("api-gateway", "owner", "team-beacon") not in atlas_entities

    # Combined subject + query filters by context token
    q_srv_atlas = mm.recall(subject="Server A", query="staging", now="2026-10-01T00:00:00Z", log_recall=False)
    assert [(b["value"], b["context"]["env"]) for b in q_srv_atlas["primary_beliefs"]] == [("3.11", "staging")]

    # Impact query deduplicates dependent facts and respects context
    imp = mm.recall(subject="Server A", predicate="python_version", intent="impact", log_recall=False)
    assert len(imp["primary_beliefs"]) == 1
    assert imp["primary_beliefs"][0]["value"] == "TensorBridgeV1"

    imp_stg = mm.recall(
        subject="Server A",
        predicate="python_version",
        intent="impact",
        context={"project": "atlas", "env": "staging"},
        log_recall=False,
    )
    assert imp_stg["primary_beliefs"] == []
    mm.close()


def test_two_hop_suspect_and_cascade_propagation():
    mm = MemoryMesh(":memory:")

    # Disputed premise in Beacon
    mm.remember(
        subject="db-1",
        predicate="db_port",
        value="5433",
        quote="Beacon db-1 uses port 5433 in prod.",
        source_id="eng-bob",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="codex-cli@laptop",
        context={"project": "beacon", "env": "prod"},
        valid_from="2026-05-01T00:00:00Z",
    )
    mm.remember(
        subject="db-1",
        predicate="db_port",
        value="6432",
        quote="Beacon db-1 uses port 6432 in prod.",
        source_id="eng-dave",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="claude-code@laptop",
        context={"project": "beacon", "env": "prod"},
        valid_from="2026-05-01T00:00:00Z",
    )

    # Hop 1: Cipher depends on Beacon db-1 == 5433
    hop1 = mm.remember(
        subject="ml-worker",
        predicate="supports_plugin",
        value="BeaconSync",
        quote="Cipher ml-worker supports BeaconSync when Beacon db-1 port == 5433.",
        source_id="eng-carol",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="gemini-cli@laptop",
        context={"project": "cipher", "env": "prod"},
        valid_from="2026-05-02T00:00:00Z",
        depends_on=[
            {
                "entity": "db-1",
                "predicate": "db_port",
                "context": {"project": "beacon", "env": "prod"},
                "op": "==",
                "value": "5433",
            }
        ],
    )

    # Hop 2: Delta depends on Cipher BeaconSync
    hop2 = mm.remember(
        subject="delta-ui",
        predicate="read_only",
        value="false",
        quote="Delta UI is writable when Cipher ml-worker supports BeaconSync.",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="claude-code@laptop",
        context={"project": "delta", "env": "prod"},
        valid_from="2026-05-03T00:00:00Z",
        depends_on=[
            {
                "entity": "ml-worker",
                "predicate": "supports_plugin",
                "context": {"project": "cipher", "env": "prod"},
                "op": "==",
                "value": "BeaconSync",
            }
        ],
    )

    # Both hop 1 and hop 2 must be SUSPECT while Beacon db-1 is DISPUTED
    assert mm.store.get_fact(hop1["claim_id"])["status"] == "SUSPECT"
    assert mm.store.get_fact(hop2["claim_id"])["status"] == "SUSPECT"

    # Resolve dispute in favor of 6432 -> both hop 1 and hop 2 must cascade-invalidate
    disputes = mm.list_disputes()["disputes"][0]["claims"]
    winner = [c["fact_id"] for c in disputes if c["value"] == "6432"][0]
    losers = [c["fact_id"] for c in disputes if c["value"] != "6432"]
    mm.resolve_dispute(winner, losers, "Confirmed 6432", resolver_agent_id="admin@local")

    f1 = mm.store.get_fact(hop1["claim_id"])
    f2 = mm.store.get_fact(hop2["claim_id"])
    assert f1["status"] == "INVALIDATED_BY_CASCADE"
    assert f2["status"] == "INVALIDATED_BY_CASCADE"
    assert f2["valid_to"] == "2026-05-03T00:00:00.000000Z"

    r_delta = mm.recall(
        subject="delta-ui",
        predicate="read_only",
        context={"project": "delta", "env": "prod"},
        now="2026-06-01T00:00:00Z",
        log_recall=False,
    )
    assert r_delta["primary_beliefs"] == []
    assert len(r_delta["cascade_warnings"]) == 1
    mm.close()
