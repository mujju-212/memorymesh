"""Core memory: remember/recall, conflict ladder, disputes, lifecycle."""

from __future__ import annotations


def test_basic_remember_recall(mm, remember):
    remember()
    rec = mm.recall(subject="CampusConnect", predicate="framework")
    assert len(rec["primary_beliefs"]) == 1
    assert rec["primary_beliefs"][0]["value"] == "FastAPI"
    assert rec["abstain"] is False


def test_higher_trust_supersedes(mm):
    mm.remember(subject="CampusConnect", predicate="framework", value="Flask",
                quote="Flask", source_id="old", source_class="DOCUMENT", agent_id="admin@local")
    mm.remember(subject="CampusConnect", predicate="framework", value="FastAPI",
                quote="FastAPI", source_id="new", source_class="SYSTEM_OF_RECORD", agent_id="admin@local")
    rec = mm.recall(subject="CampusConnect", predicate="framework")
    assert [b["value"] for b in rec["primary_beliefs"]] == ["FastAPI"]
    # Old value preserved as HISTORICAL, not deleted.
    hist = mm.history(subject="CampusConnect", predicate="framework")
    statuses = [h["status"] for h in hist["primary_beliefs"]]
    assert "HISTORICAL" in statuses
    assert "ACTIVE" in statuses


def test_equal_trust_same_time_disputes(mm):
    mm.remember(subject="CampusConnect", predicate="framework", value="Flask",
                quote="Flask", source_id="a", source_class="DOCUMENT", agent_id="admin@local",
                valid_from="2026-01-01T00:00:00Z")
    mm.remember(subject="CampusConnect", predicate="framework", value="Django",
                quote="Django", source_id="b", source_class="DOCUMENT", agent_id="admin@local",
                valid_from="2026-01-01T00:00:00Z")
    rec = mm.recall(subject="CampusConnect", predicate="framework")
    assert rec["abstain"] is True
    assert len(rec["disputes"]) == 1
    assert mm.list_disputes()["disputes"]


def test_low_trust_proposal_rejected(mm, remember):
    remember()
    res = mm.remember(subject="CampusConnect", predicate="framework", value="MongoDB",
                      quote="maybe switch?", source_id="slack", source_class="UNVERIFIED_CHAT",
                      agent_id="claude-code@laptop")
    assert res["decision"]["outcome"] == "REJECT"
    rec = mm.recall(subject="CampusConnect", predicate="framework")
    assert [b["value"] for b in rec["primary_beliefs"]] == ["FastAPI"]


def test_resolve_dispute(mm):
    mm.remember(subject="X", predicate="framework", value="Flask", quote="Flask",
                source_id="a", source_class="DOCUMENT", agent_id="admin@local",
                valid_from="2026-01-01T00:00:00Z")
    mm.remember(subject="X", predicate="framework", value="Django", quote="Django",
                source_id="b", source_class="DOCUMENT", agent_id="admin@local",
                valid_from="2026-01-01T00:00:00Z")
    claims = mm.list_disputes()["disputes"][0]["claims"]
    winner, loser = claims[0]["fact_id"], claims[1]["fact_id"]
    mm.resolve_dispute(winner_claim_id=winner, loser_claim_ids=[loser],
                       reason="picked one", resolver_agent_id="admin@local")
    rec = mm.recall(subject="X", predicate="framework")
    assert rec["abstain"] is False
    assert len(rec["primary_beliefs"]) == 1


def test_forget_tombstones(mm, remember):
    res = remember(subject="Secret", value="X")
    mm.forget_episode(res["episode_id"], reason="gdpr", redacted_by="admin@local")
    rec = mm.recall(subject="Secret", predicate="framework")
    assert rec["primary_beliefs"] == []


def test_retract_removes_influence(mm, remember):
    res = remember(subject="Y", value="Flask")
    mm.retract_episode(res["episode_id"], reason="wrong", retracted_by="admin@local")
    assert mm.recall(subject="Y", predicate="framework")["primary_beliefs"] == []


def test_explain_returns_audit_trail(mm, remember):
    res = remember()
    ex = mm.explain(res["claim_id"])
    assert set(ex.keys()) >= {"fact", "claim", "episode", "evidence", "edges", "decisions"}


def test_multi_valued_predicate_coexists(mm):
    # `uses` is cardinality=multi: distinct values coexist without conflict.
    mm.remember(subject="CampusConnect", predicate="uses", value="FastAPI",
                quote="q1", source_id="s", source_class="DOCUMENT", agent_id="admin@local")
    mm.remember(subject="CampusConnect", predicate="uses", value="Flask",
                quote="q2", source_id="s", source_class="DOCUMENT", agent_id="admin@local")
    rec = mm.recall(subject="CampusConnect", predicate="uses")
    assert sorted(b["value"] for b in rec["primary_beliefs"]) == ["FastAPI", "Flask"]
