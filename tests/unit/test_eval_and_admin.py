"""Tests for retrieval intents, admin ops (tombstone/resolution), and evaluation harness."""

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import ExtractionLabel, SourceClass
from memorymesh.eval.report import format_markdown_report, run_full_evaluation


def test_admin_ops_tombstone_resolution_and_gates():
    mm = MemoryMesh(":memory:")

    # Premise dispute -> dependent becomes SUSPECT
    c1 = mm.remember(
        subject="Server A", predicate="python_version", value="3.10", quote="3.10",
        source_id="eng-alice", source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="claude-code@laptop", valid_from="2026-01-01T09:00:00Z", valid_from_explicit=False,
        context={"env": "prod"},
    )
    c2 = mm.remember(
        subject="Server A", predicate="python_version", value="3.12", quote="3.12",
        source_id="eng-bob", source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="codex-cli@laptop", valid_from="2026-01-01T10:00:00Z", valid_from_explicit=False,
        context={"env": "prod"},
    )
    dep = mm.remember(
        subject="Server A", predicate="supports_plugin", value="LegacyPlugin", quote="LegacyPlugin",
        source_id="eng-alice", source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="claude-code@laptop", valid_from="2026-01-02T00:00:00Z",
        context={"env": "prod"},
        depends_on=[{"entity": "Server A", "predicate": "python_version", "context": {"env": "prod"}, "op": "<=", "value": "3.10"}],
    )
    assert mm.store.get_fact(dep["claim_id"])["status"] == "SUSPECT"

    # Non-admin cannot resolve dispute
    try:
        mm.resolve_dispute(c1["claim_id"], [c2["claim_id"]], "unauthorized", resolver_agent_id="claude-code@laptop")
        assert False, "Expected PermissionError"
    except PermissionError:
        pass

    # Admin resolves dispute in favor of c1 -> dep becomes ACTIVE
    mm.resolve_dispute(c1["claim_id"], [c2["claim_id"]], "confirmed 3.10", resolver_agent_id="admin@local")
    assert mm.store.get_fact(c1["claim_id"])["status"] == "ACTIVE"
    assert mm.store.get_fact(c2["claim_id"])["status"] == "RETRACTED"
    assert mm.store.get_fact(dep["claim_id"])["status"] == "ACTIVE"

    # Impact query finds dependent
    imp = mm.recall(subject="Server A", predicate="python_version", intent="impact")
    assert any(b["fact_id"] == dep["claim_id"] for b in imp["primary_beliefs"])

    # Broken quote & AMBIGUOUS & unmapped predicate gates
    bq = mm.remember(
        subject="Server A", predicate="owner", value="Ops",
        quote="missing quote", raw_text="unrelated text",
        valid_from="2026-01-01T00:00:00Z",
    )
    assert bq["fact_status"] is None

    amb = mm.remember(
        subject="Server A", predicate="owner", value="Ops",
        quote="maybe Ops", extraction_label=ExtractionLabel.AMBIGUOUS,
        valid_from="2026-01-01T00:00:00Z",
    )
    assert amb["fact_status"] is None

    unm = mm.remember(
        subject="Server A", predicate="rack_location", value="R4",
        quote="rack R4", valid_from="2026-01-01T00:00:00Z",
    )
    assert unm["fact_status"] == "ACTIVE"
    rq_kinds = {item["kind"] for item in mm.store.list_review_queue()}
    assert {"BROKEN_QUOTE", "AMBIGUOUS", "UNMAPPED_PREDICATE"}.issubset(rq_kinds)

    # Tombstone keeps the event log immutable (zero PII in payload, hash still valid),
    # deletes blobs, and removes the derived fact
    ep_before = mm.store.get_event(unm["episode_id"])
    assert ep_before is not None
    assert "raw_text" not in ep_before.payload
    content_sha = ep_before.payload["content_sha256"]
    assert mm.store.get_blob(content_sha) == "rack R4"

    mm.forget_episode(unm["episode_id"], reason="privacy request")
    ep_after = mm.store.get_event(unm["episode_id"])
    assert ep_after is not None
    assert ep_after.payload == ep_before.payload
    assert mm.store.get_blob(content_sha) is None
    from memorymesh.core.events import EventKind
    from memorymesh.core.hashing import compute_event_id

    assert compute_event_id(EventKind.EPISODE, ep_after.payload) == ep_after.event_id
    assert any(
        ev.kind == EventKind.TOMBSTONE and ev.payload["episode_id"] == unm["episode_id"]
        for ev in mm.store.get_events(kinds=[EventKind.TOMBSTONE])
    )
    assert mm.explain(unm["claim_id"])["episode"]["raw_text"] == "[REDACTED BY TOMBSTONE]"
    assert mm.store.get_fact(unm["claim_id"]) is None
    pre_tomb = mm.recall(
        subject="Server A",
        predicate="rack_location",
        intent="as_of",
        as_of="2026-06-01T00:00:00Z",
        known_at=ep_before.recorded_at,
        log_recall=False,
    )
    assert pre_tomb["primary_beliefs"] == []
    mm.close()


def test_eval_harness_end_to_end():
    rep = run_full_evaluation(n_generated=90, n_held_out=32)
    md = format_markdown_report(rep)
    assert "MemoryMesh" in md
    mm_gen = next(r for r in rep["generated_benchmark"] if r["system"] == "MemoryMesh")
    mm_held = next(r for r in rep["held_out_benchmark"] if r["system"] == "MemoryMesh")
    assert mm_gen["accuracy"] >= 0.95
    assert mm_gen["stale_leakage_rate"] == 0.0
    assert mm_held["accuracy"] >= 0.95
    assert mm_held["stale_leakage_rate"] == 0.0
