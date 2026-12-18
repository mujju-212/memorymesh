"""Regression tests for P0/P1/P2 retrieval, cascade, and policy fixes."""

import pytest

from memorymesh.core.cascade import _condition_holds_on_fact
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, FactStatus, SourceClass
from memorymesh.core.policy import DerivedFact
from memorymesh.core.retrieval import execute_recall


def test_polarity_included_in_primary_and_disputes():
    mm = MemoryMesh(":memory:")
    try:
        # Positive and negative polarity facts
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginA",
            quote="Server A supports PluginA",
            polarity=True,
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginB",
            quote="Server A does not support PluginB",
            polarity=False,
            valid_from="2026-01-01T00:00:00Z",
        )
        res = mm.recall(subject="Server A", predicate="supports_plugin", now="2026-06-01T00:00:00Z")
        by_val = {b["value"]: b for b in res["primary_beliefs"]}
        assert by_val["PluginA"]["polarity"] is True
        assert by_val["PluginB"]["polarity"] is False

        # Disputed items also carry polarity
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5432",
            quote="db-1 port is 5432",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            valid_from="2026-02-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5433",
            quote="db-1 port is 5433",
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="codex-cli@laptop",
            valid_from="2026-02-01T10:00:00Z",
            valid_from_explicit=False,
        )
        disp = mm.recall(subject="db-1", predicate="db_port", now="2026-06-01T00:00:00Z")
        assert disp["abstain"] is True
        assert all("polarity" in c and c["polarity"] is True for c in disp["disputes"][0]["claims"])
    finally:
        mm.close()


def test_context_mode_applicable_vs_filter():
    mm = MemoryMesh(":memory:")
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

        # "applicable" (default): query {"env": "prod"} only matches facts whose dims are subset of query
        app_res = execute_recall(
            mm.store,
            mm.cfg,
            subject="Server A",
            predicate="python_version",
            context={"env": "prod"},
            context_mode="applicable",
            now="2026-06-01T00:00:00Z",
            log_recall=False,
        )
        assert {b["value"] for b in app_res["primary_beliefs"]} == {"3.12"}

        # "filter": query {"env": "prod"} matches all facts that have env=prod (including extra dims)
        flt_res = execute_recall(
            mm.store,
            mm.cfg,
            subject="Server A",
            predicate="python_version",
            context={"env": "prod"},
            context_mode="filter",
            now="2026-06-01T00:00:00Z",
            log_recall=False,
        )
        # Note: most-specific selection picks scope_specificity=2 (3.11) over 1 (3.12)
        assert {b["value"] for b in flt_res["primary_beliefs"]} == {"3.11"}
    finally:
        mm.close()


def test_abstain_when_most_specific_scope_is_disputed():
    mm = MemoryMesh(":memory:")
    try:
        # Broader ACTIVE fact ({})
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A default python is 3.10",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            context={},
            valid_from="2026-01-01T00:00:00Z",
        )
        # Narrower DISPUTED facts ({"env": "prod"})
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="Server A prod python is 3.11",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            context={"env": "prod"},
            valid_from="2026-02-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A prod python is 3.12",
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="codex-cli@laptop",
            context={"env": "prod"},
            valid_from="2026-02-01T10:00:00Z",
            valid_from_explicit=False,
        )

        res = mm.recall(
            subject="Server A",
            predicate="python_version",
            context={"env": "prod"},
            now="2026-06-01T00:00:00Z",
        )
        assert res["abstain"] is True
        assert res["primary_beliefs"] == []
        assert len(res["disputes"]) == 1
        assert "most-specific scope is disputed" in res["notes"]
    finally:
        mm.close()


def test_no_abstain_when_most_specific_scope_is_active_over_broader_dispute():
    mm = MemoryMesh(":memory:")
    try:
        # Broader DISPUTED ({})
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A python is 3.10",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            context={},
            valid_from="2026-01-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="Server A python is 3.11",
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="codex-cli@laptop",
            context={},
            valid_from="2026-01-01T10:00:00Z",
            valid_from_explicit=False,
        )
        # Narrower ACTIVE ({"env": "prod"})
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A prod python is 3.12",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            context={"env": "prod"},
            valid_from="2026-02-01T00:00:00Z",
        )

        res = mm.recall(
            subject="Server A",
            predicate="python_version",
            context={"env": "prod"},
            now="2026-06-01T00:00:00Z",
        )
        assert res["abstain"] is False
        assert [b["value"] for b in res["primary_beliefs"]] == ["3.12"]
    finally:
        mm.close()


def test_cascade_inverts_negated_premise_polarity():
    mm = MemoryMesh(":memory:")
    try:
        # Negated premise: Server A is NOT read_only=true (polarity=False)
        mm.remember(
            subject="Server A",
            predicate="read_only",
            value="true",
            quote="Server A is not read_only",
            polarity=False,
            valid_from="2026-01-01T00:00:00Z",
        )
        # Dependent requires read_only == true -> should be invalidated because premise has polarity=False
        dep = mm.remember(
            subject="Server A",
            predicate="owner",
            value="ReadOnlyTeam",
            quote="ReadOnlyTeam owns Server A when read_only is true",
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[{"entity": "Server A", "predicate": "read_only", "op": "==", "value": "true"}],
        )
        assert dep["fact_status"] == FactStatus.INVALIDATED_BY_CASCADE.value
    finally:
        mm.close()


def test_cascade_multivalued_coexisting_premises():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginA",
            quote="Server A supports PluginA",
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginB",
            quote="Server A supports PluginB",
            valid_from="2026-01-02T00:00:00Z",
        )
        dep = mm.remember(
            subject="Server A",
            predicate="owner",
            value="PluginBTeam",
            quote="PluginBTeam owns Server A when PluginB is supported",
            valid_from="2026-01-03T00:00:00Z",
            depends_on=[{"entity": "Server A", "predicate": "supports_plugin", "op": "==", "value": "PluginB"}],
        )
        assert dep["fact_status"] == FactStatus.ACTIVE.value
    finally:
        mm.close()


def test_policy_r3_does_not_swallow_open_ended_claim_into_historical():
    mm = MemoryMesh(":memory:")
    try:
        # Historical closed interval [2025-01-01, 2025-04-01) with value 3.10
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="In Q1 2025 Server A used 3.10",
            valid_from="2025-01-01T00:00:00Z",
            valid_to="2025-04-01T00:00:00Z",
        )
        # Open-ended claim starting inside 2025-02-01 with same value 3.10 must NOT be swallowed by R3
        res = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A uses 3.10 from Feb 2025 onward",
            source_id="eng-bob",
            valid_from="2025-02-01T00:00:00Z",
            valid_to=None,
        )
        assert res["decision"]["outcome"] != "CORROBORATE"
        assert res["fact_status"] == FactStatus.ACTIVE.value
    finally:
        mm.close()


def test_policy_r4_corroborates_equivalent_narrower_and_skips_multivalued():
    mm = MemoryMesh(":memory:")
    try:
        # Single-valued broader fact
        base = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A uses Python 3.12",
            source_id="eng-alice",
            context={},
            valid_from="2026-01-01T00:00:00Z",
        )
        # Narrower claim with EQUIVALENT value -> CORROBORATE, no EXCEPTION_OF edge
        narrow_eq = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A uses Python 3.12 in prod",
            source_id="eng-bob",
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
        )
        assert narrow_eq["decision"]["outcome"] == "CORROBORATE"
        assert narrow_eq["decision"]["rule_id"] == "R4"
        assert not any(e["type"] == "EXCEPTION_OF" for e in mm.store.list_edges())
        assert mm.store.get_fact(base["claim_id"]) is not None

        # Multi-valued predicate with narrower scope and distinct value -> R7 ADD, no EXCEPTION_OF
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginA",
            quote="Server A supports PluginA",
            context={},
            valid_from="2026-01-01T00:00:00Z",
        )
        mv_narrow = mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginB",
            quote="Server A supports PluginB in prod",
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
        )
        assert mv_narrow["decision"]["outcome"] == "ADD"
        assert mv_narrow["decision"]["rule_id"] == "R7"
        assert not any(e["type"] == "EXCEPTION_OF" for e in mm.store.list_edges())
    finally:
        mm.close()


# ---------- P1 #6: polarity=False in cascade & policy ----------


def test_cascade_condition_holds_on_negated_non_bool_facts():
    from datetime import datetime, timezone
    from memorymesh.core.events import ExtractionLabel

    def _fact(val: str, polarity: bool) -> DerivedFact:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        return DerivedFact(
            fact_id="f1",
            entity_id="Server A",
            predicate="supports_plugin",
            value=val,
            value_norm=val.lower(),
            polarity=polarity,
            context={},
            scope_specificity=0,
            valid_from=now,
            valid_to=None,
            valid_from_inferred=False,
            recorded_at=now,
            expired_at=None,
            status=FactStatus.ACTIVE,
            status_reason="add",
            episode_id="ep1",
            source_id="ci-deploy-bot",
            agent_id="ci-bot@prod",
            trust=1.0,
            extraction_label=ExtractionLabel.EXTRACTED,
            extraction_score=1.0,
            confidence=1.0,
        )

    neg_a = _fact("PluginA", polarity=False)
    # != PluginA does NOT prove == PluginB
    assert _condition_holds_on_fact(neg_a, {"op": "==", "value": "PluginB"}, "string") is False
    # != PluginA proves it is NOT == PluginA
    assert _condition_holds_on_fact(neg_a, {"op": "==", "value": "PluginA"}, "string") is False
    # != PluginA proves != PluginA
    assert _condition_holds_on_fact(neg_a, {"op": "!=", "value": "PluginA"}, "string") is True
    # != PluginA does NOT prove != PluginB
    assert _condition_holds_on_fact(neg_a, {"op": "!=", "value": "PluginB"}, "string") is False
    # in / ordering ops cannot be proven from != single value
    assert _condition_holds_on_fact(neg_a, {"op": "in", "value": ["PluginB", "PluginC"]}, "string") is False

    neg_ver = _fact("3.10", polarity=False)
    assert _condition_holds_on_fact(neg_ver, {"op": "<", "value": "3.12"}, "semver") is False
    assert _condition_holds_on_fact(neg_ver, {"op": ">=", "value": "3.11"}, "semver") is False
    assert _condition_holds_on_fact(neg_ver, {"op": "!=", "value": "3.10"}, "semver") is True

    # Bool negation remains exact
    neg_bool = _fact("true", polarity=False)
    assert _condition_holds_on_fact(neg_bool, {"op": "==", "value": "false"}, "bool") is True
    assert _condition_holds_on_fact(neg_bool, {"op": "==", "value": "true"}, "bool") is False


def test_policy_r8_negated_claims_do_not_conflict_unless_same_value_opposite_polarity():
    mm = MemoryMesh(":memory:")
    try:
        # Two negated claims with different values on single-valued predicate do NOT conflict
        r1 = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A does not run 3.10",
            polarity=False,
            valid_from="2026-01-01T00:00:00Z",
        )
        r2 = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="Server A does not run 3.11",
            polarity=False,
            source_id="eng-bob",
            valid_from="2026-01-01T00:00:00Z",
        )
        assert r1["fact_status"] == FactStatus.ACTIVE.value
        assert r2["fact_status"] == FactStatus.ACTIVE.value
        assert r2["decision"]["outcome"] == "ADD"

        # Positive claim with different value (== 3.12) is consistent with != 3.10 and != 3.11
        r3 = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A runs 3.12",
            polarity=True,
            source_id="eng-carol",
            valid_from="2026-01-01T00:00:00Z",
        )
        assert r3["fact_status"] == FactStatus.ACTIVE.value
        assert r3["decision"]["outcome"] == "ADD"

        # Negated claim with SAME value as positive claim (== 3.12 vs != 3.12) DOES conflict
        mm_flip = MemoryMesh(":memory:")
        try:
            mm_flip.remember(
                subject="Server A",
                predicate="python_version",
                value="3.12",
                quote="Server A runs 3.12",
                polarity=True,
                source_id="eng-carol",
                valid_from="2026-01-01T00:00:00Z",
            )
            r4 = mm_flip.remember(
                subject="Server A",
                predicate="python_version",
                value="3.12",
                quote="Server A does not run 3.12",
                polarity=False,
                source_id="eng-dave",
                valid_from="2026-01-01T00:00:00Z",
            )
            # Note: replay sorts claims by (valid_from, event_type_rank, claim_id), so
            # whichever claim replays second triggers the DISPUTE decision.
            statuses = {
                f["status"]
                for f in mm_flip.store.list_facts(entity_id="Server A", predicate="python_version")
            }
            assert statuses == {FactStatus.DISPUTED.value}
        finally:
            mm_flip.close()

        # Also verify positive claim vs existing negated claim of SAME value conflicts
        mm2 = MemoryMesh(":memory:")
        try:
            mm2.remember(
                subject="Server A",
                predicate="python_version",
                value="3.12",
                quote="Server A does not run 3.12",
                polarity=False,
                source_id="eng-alice",
                valid_from="2026-01-01T00:00:00Z",
            )
            r_pos = mm2.remember(
                subject="Server A",
                predicate="python_version",
                value="3.12",
                quote="Server A runs 3.12",
                polarity=True,
                source_id="eng-bob",
                valid_from="2026-01-01T00:00:00Z",
            )
            statuses2 = {
                f["status"]
                for f in mm2.store.list_facts(entity_id="Server A", predicate="python_version")
            }
            assert statuses2 == {FactStatus.DISPUTED.value}
        finally:
            mm2.close()
    finally:
        mm.close()


# ---------- P1 #7: Multi-valued & filter-mode dispute suppression ----------


def test_multivalued_dispute_does_not_suppress_unrelated_active_value():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginA",
            quote="Server A supports PluginA in prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
        )
        # Polarity-flip dispute on PluginB in prod
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginB",
            quote="Server A supports PluginB in prod",
            polarity=True,
            source_id="eng-alice",
            agent_id="claude-code@laptop",
            context={"env": "prod"},
            valid_from="2026-01-02T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="PluginB",
            quote="Server A does not support PluginB in prod",
            polarity=False,
            source_id="eng-bob",
            agent_id="codex-cli@laptop",
            context={"env": "prod"},
            valid_from="2026-01-02T10:00:00Z",
            valid_from_explicit=False,
        )

        res = mm.recall(
            subject="Server A",
            predicate="supports_plugin",
            context={"env": "prod"},
            now="2026-06-01T00:00:00Z",
        )
        assert res["abstain"] is False
        assert [b["value"] for b in res["primary_beliefs"]] == ["PluginA"]
        assert len(res["disputes"]) == 1
        assert res["notes"].count("most-specific scope is disputed") <= 1
    finally:
        mm.close()


def test_filter_mode_disjoint_scopes_do_not_suppress_each_other():
    mm = MemoryMesh(":memory:")
    try:
        # Active in prod + api
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A api in prod uses 3.12",
            context={"env": "prod", "service": "api"},
            valid_from="2026-01-01T00:00:00Z",
        )
        # Disputed in prod + worker (disjoint service, equal specificity=2)
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A worker in prod uses 3.10",
            source_id="eng-alice",
            agent_id="claude-code@laptop",
            context={"env": "prod", "service": "worker"},
            valid_from="2026-01-02T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="Server A worker in prod uses 3.11",
            source_id="eng-bob",
            agent_id="codex-cli@laptop",
            context={"env": "prod", "service": "worker"},
            valid_from="2026-01-02T10:00:00Z",
            valid_from_explicit=False,
        )

        res = execute_recall(
            mm.store,
            mm.cfg,
            subject="Server A",
            predicate="python_version",
            context={"env": "prod"},
            context_mode="filter",
            now="2026-06-01T00:00:00Z",
            log_recall=False,
        )
        assert [b["value"] for b in res["primary_beliefs"]] == ["3.12"]
        assert len(res["disputes"]) == 1
        assert res["abstain"] is False
    finally:
        mm.close()


# ---------- P1 #9: history/disputes context filtering, include_rejected, context_mode validation ----------


def test_history_disputes_context_filtering_and_include_rejected():
    mm = MemoryMesh(":memory:")
    try:
        with pytest.raises(ValueError):
            execute_recall(mm.store, mm.cfg, context_mode="bogus", log_recall=False)

        # Prod active + rejected
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="prod 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="2.7",
            quote="prod 2.7 rumor",
            source_id="slack-anon",
            source_class=SourceClass.UNVERIFIED_CHAT,
            agent_id="claude-code@laptop",
            context={"env": "prod"},
            valid_from="2026-02-01T00:00:00Z",
        )
        # Staging disputed + rejected
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="staging 3.11",
            source_id="eng-alice",
            agent_id="claude-code@laptop",
            context={"env": "staging"},
            valid_from="2026-01-05T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.13",
            quote="staging 3.13",
            source_id="eng-bob",
            agent_id="codex-cli@laptop",
            context={"env": "staging"},
            valid_from="2026-01-05T10:00:00Z",
            valid_from_explicit=False,
        )

        # history with context={"env": "prod"} and include_rejected=False excludes staging and REJECTED
        h_prod = mm.recall(
            subject="Server A",
            predicate="python_version",
            intent="history",
            context={"env": "prod"},
            include_rejected=False,
            log_recall=False,
        )
        assert [(b["value"], b["status"]) for b in h_prod["primary_beliefs"]] == [("3.12", "ACTIVE")]

        # history with include_rejected=True includes REJECTED in prod only
        h_prod_rej = mm.recall(
            subject="Server A",
            predicate="python_version",
            intent="history",
            context={"env": "prod"},
            include_rejected=True,
            log_recall=False,
        )
        assert {b["value"] for b in h_prod_rej["primary_beliefs"]} == {"3.12", "2.7"}

        # disputes with context={"env": "prod"} excludes staging disputes
        d_prod = mm.recall(
            subject="Server A",
            predicate="python_version",
            intent="disputes",
            context={"env": "prod"},
            log_recall=False,
        )
        assert d_prod["disputes"] == []

        d_stg = mm.recall(
            subject="Server A",
            predicate="python_version",
            intent="disputes",
            context={"env": "staging"},
            log_recall=False,
        )
        assert len(d_stg["disputes"]) == 1

        # current with include_rejected=True respects context and ref_t
        cur_stg_rej = mm.recall(
            subject="Server A",
            predicate="python_version",
            intent="current",
            context={"env": "staging"},
            include_rejected=True,
            now="2026-06-01T00:00:00Z",
            log_recall=False,
        )
        assert all(b["context"] == {"env": "staging"} for b in cur_stg_rej["primary_beliefs"])
        assert "2.7" not in {b["value"] for b in cur_stg_rej["primary_beliefs"]}

        # current with include_rejected=True before rejected valid_from excludes future rejected
        cur_prod_early = mm.recall(
            subject="Server A",
            predicate="python_version",
            intent="current",
            context={"env": "prod"},
            include_rejected=True,
            now="2026-01-15T00:00:00Z",
            log_recall=False,
        )
        assert [b["value"] for b in cur_prod_early["primary_beliefs"]] == ["3.12"]
    finally:
        mm.close()


# ---------- P1 #10: Cascade timeline, scope merging, gaps, warnings, tombstones ----------


def test_cascade_merges_broader_and_narrower_premise_timelines():
    mm = MemoryMesh(":memory:")
    try:
        # Broader {} premise [Jan 1, Feb 1) = 3.10
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A ran 3.10 in Jan",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={},
            valid_from="2026-01-01T00:00:00Z",
            valid_to="2026-02-01T00:00:00Z",
        )
        # Narrower {"env": "prod"} premise [Feb 1, None) = 3.10
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A prod runs 3.10 from Feb",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-02-01T00:00:00Z",
        )
        # Dependent starting Jan 15 in prod requiring <= 3.10 should stay ACTIVE across both!
        dep = mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires <= 3.10",
            context={"env": "prod"},
            valid_from="2026-01-15T00:00:00Z",
            depends_on=[
                {
                    "entity": "Server A",
                    "predicate": "python_version",
                    "context": {"env": "prod"},
                    "op": "<=",
                    "value": "3.10",
                }
            ],
        )
        assert dep["fact_status"] == FactStatus.ACTIVE.value
    finally:
        mm.close()


def test_cascade_invalidates_on_historical_premise_gap():
    mm = MemoryMesh(":memory:")
    try:
        # Closed historical premise [Jan 1, Mar 1) = 3.10 with no successor
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A ran 3.10 Jan-Feb",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
            valid_to="2026-03-01T00:00:00Z",
        )
        dep = mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires <= 3.10",
            context={"env": "prod"},
            valid_from="2026-01-15T00:00:00Z",
            depends_on=[
                {
                    "entity": "Server A",
                    "predicate": "python_version",
                    "context": {"env": "prod"},
                    "op": "<=",
                    "value": "3.10",
                }
            ],
        )
        fact = mm.store.get_fact(dep["claim_id"])
        assert fact is not None
        assert fact["status"] == FactStatus.INVALIDATED_BY_CASCADE.value
        assert fact["valid_to"] == "2026-03-01T00:00:00.000000Z"
    finally:
        mm.close()


def test_cascade_two_hop_collapsed_premise_and_disputed_timeline():
    mm = MemoryMesh(":memory:")
    try:
        # Premise 1: python_version = 3.10 [Jan 1, None)
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A runs 3.10",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
        )
        # Hop 1: supports_plugin = LegacyPlugin [Jan 2, None) depends on python_version <= 3.10
        hop1 = mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires <= 3.10",
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[
                {
                    "entity": "Server A",
                    "predicate": "python_version",
                    "context": {"env": "prod"},
                    "op": "<=",
                    "value": "3.10",
                }
            ],
        )
        # Hop 2: owner = LegacyTeam [Jan 2, None) depends on supports_plugin == LegacyPlugin
        hop2 = mm.remember(
            subject="Server A",
            predicate="owner",
            value="LegacyTeam",
            quote="LegacyTeam owns Server A when LegacyPlugin active",
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[
                {
                    "entity": "Server A",
                    "predicate": "supports_plugin",
                    "context": {"env": "prod"},
                    "op": "==",
                    "value": "LegacyPlugin",
                }
            ],
        )
        # Upgrade python_version to 3.12 at Jan 2 -> hop1 collapses [Jan 2, Jan 2), hop2 must also collapse!
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A upgraded to 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            event_type=EventType.UPDATE,
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
        )
        f1 = mm.store.get_fact(hop1["claim_id"])
        f2 = mm.store.get_fact(hop2["claim_id"])
        assert f1 is not None and f1["status"] == FactStatus.INVALIDATED_BY_CASCADE.value
        assert f2 is not None and f2["status"] == FactStatus.INVALIDATED_BY_CASCADE.value
        assert f2["valid_to"] == "2026-01-02T00:00:00.000000Z"
    finally:
        mm.close()


def test_cascade_disputed_premise_does_not_mask_earlier_violation():
    mm = MemoryMesh(":memory:")
    try:
        # Earlier non-disputed premise [Jan 1, Feb 1) = 3.12 (violates <= 3.10!)
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A ran 3.12 in Jan",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
            valid_to="2026-02-01T00:00:00Z",
        )
        # Later DISPUTED premise [Feb 1, None) = 3.10 vs 3.12
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A ran 3.10 from Feb",
            source_id="eng-alice",
            agent_id="claude-code@laptop",
            context={"env": "prod"},
            valid_from="2026-02-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A ran 3.12 from Feb",
            source_id="eng-bob",
            agent_id="codex-cli@laptop",
            context={"env": "prod"},
            valid_from="2026-02-01T10:00:00Z",
            valid_from_explicit=False,
        )
        dep = mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires <= 3.10",
            context={"env": "prod"},
            valid_from="2026-01-15T00:00:00Z",
            depends_on=[
                {
                    "entity": "Server A",
                    "predicate": "python_version",
                    "context": {"env": "prod"},
                    "op": "<=",
                    "value": "3.10",
                }
            ],
        )
        # Must be INVALIDATED_BY_CASCADE at Jan 15, NOT masked as SUSPECT by the Feb dispute!
        assert dep["fact_status"] == FactStatus.INVALIDATED_BY_CASCADE.value
    finally:
        mm.close()


def test_cascade_warnings_filtered_by_context_and_as_of_and_dispute_quote_redacted():
    mm = MemoryMesh(":memory:")
    try:
        # Prod cascade
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="prod 3.10",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin prod",
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[
                {
                    "entity": "Server A",
                    "predicate": "python_version",
                    "context": {"env": "prod"},
                    "op": "<=",
                    "value": "3.10",
                }
            ],
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="prod 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            event_type=EventType.UPDATE,
            context={"env": "prod"},
            valid_from="2026-06-01T00:00:00Z",
        )

        # Staging recall should NOT see prod cascade warning
        stg = mm.recall(
            subject="Server A",
            context={"env": "staging"},
            now="2026-07-01T00:00:00Z",
            log_recall=False,
        )
        assert stg["cascade_warnings"] == []

        # as_of before invalidation (2026-03-01) should NOT emit cascade warning
        early = mm.recall(
            subject="Server A",
            intent="as_of",
            as_of="2026-03-01T00:00:00Z",
            context={"env": "prod"},
            log_recall=False,
        )
        assert early["cascade_warnings"] == []

        # as_of after invalidation (2026-07-01) DOES emit cascade warning
        late = mm.recall(
            subject="Server A",
            intent="as_of",
            as_of="2026-07-01T00:00:00Z",
            context={"env": "prod"},
            log_recall=False,
        )
        assert len(late["cascade_warnings"]) == 1

        # Dispute quote resolved from blob store (not empty)
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5432",
            quote="db-1 port is 5432",
            source_id="eng-alice",
            agent_id="claude-code@laptop",
            valid_from="2026-02-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5433",
            quote="db-1 port is 5433",
            source_id="eng-bob",
            agent_id="codex-cli@laptop",
            valid_from="2026-02-01T10:00:00Z",
            valid_from_explicit=False,
        )
        disp = mm.recall(subject="db-1", predicate="db_port", now="2026-06-01T00:00:00Z", log_recall=False)
        quotes = {c["quote"] for c in disp["disputes"][0]["claims"]}
        assert quotes == {"db-1 port is 5432", "db-1 port is 5433"}
    finally:
        mm.close()


# ---------- P1 #11: Policy ladder R3 & R4 ----------


def test_policy_r4_prefers_active_over_historical_and_resolves_dispute():
    mm = MemoryMesh(":memory:")
    try:
        # Broader DISPUTED facts ({})
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A python is 3.10",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            context={},
            valid_from="2026-01-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A python is 3.12",
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="codex-cli@laptop",
            context={},
            valid_from="2026-01-01T10:00:00Z",
            valid_from_explicit=False,
        )
        # Narrower SoR claim with equivalent value 3.12 corroborates via R4 and triggers R10!
        res = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="CI confirms Server A prod runs 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-02T00:00:00Z",
        )
        decs = mm.store.list_decisions(claim_id=res["claim_id"])
        assert any(d["outcome"] == "CORROBORATE" and d["rule_id"] == "R4" for d in decs)
        assert any(d["outcome"] == "DISPUTE_RESOLVED" and d["rule_id"] == "R10_AUTHORITY" for d in decs)
        cur = mm.recall(subject="Server A", predicate="python_version", now="2026-06-01T00:00:00Z", log_recall=False)
        assert cur["abstain"] is False
        assert [b["value"] for b in cur["primary_beliefs"]] == ["3.12"]
    finally:
        mm.close()


def test_policy_r4_does_not_swallow_open_ended_into_historical_broader():
    mm = MemoryMesh(":memory:")
    try:
        # Closed historical broader fact [Jan 1, Apr 1) = 3.10
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A ran 3.10 in Q1",
            context={},
            valid_from="2026-01-01T00:00:00Z",
            valid_to="2026-04-01T00:00:00Z",
        )
        # Open-ended narrower claim with same value 3.10 must NOT be swallowed into closed historical
        res = mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A prod runs 3.10 from Feb onward",
            source_id="eng-bob",
            context={"env": "prod"},
            valid_from="2026-02-01T00:00:00Z",
            valid_to=None,
        )
        assert res["decision"]["outcome"] != "CORROBORATE"
        assert res["fact_status"] == FactStatus.ACTIVE.value
    finally:
        mm.close()


# ---------- P2: query= matching (punctuation, AND semantics, aliases, quotes) ----------


def test_query_matching_and_semantics_punctuation_aliases_and_quotes():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Atlas deployment uses Python 3.12 on srv_a",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server B",
            predicate="python_version",
            value="3.11",
            quote="Beacon deployment uses Python 3.11 on srv_b",
            context={"env": "staging"},
            valid_from="2026-01-01T00:00:00Z",
        )

        # AND semantics + punctuation stripping: "Atlas, prod!" matches only Server A
        r1 = mm.recall(query="Atlas, prod!", now="2026-06-01T00:00:00Z", log_recall=False)
        assert [(b["entity"], b["value"]) for b in r1["primary_beliefs"]] == [("Server A", "3.12")]

        # AND semantics: "Atlas staging" matches nothing (Atlas is prod, staging is Beacon)
        r2 = mm.recall(query="Atlas staging", now="2026-06-01T00:00:00Z", log_recall=False)
        assert r2["primary_beliefs"] == []

        # Entity alias + predicate alias matching: "srv_a py_version"
        r3 = mm.recall(query="srv_a py_version", now="2026-06-01T00:00:00Z", log_recall=False)
        assert [(b["entity"], b["value"]) for b in r3["primary_beliefs"]] == [("Server A", "3.12")]

        # Trailing period, comma-joined tokens, and punctuation-only queries
        r4 = mm.recall(query="3.12.", now="2026-06-01T00:00:00Z", log_recall=False)
        assert [(b["entity"], b["value"]) for b in r4["primary_beliefs"]] == [("Server A", "3.12")]
        r5 = mm.recall(query="python,3.12", now="2026-06-01T00:00:00Z", log_recall=False)
        assert [(b["entity"], b["value"]) for b in r5["primary_beliefs"]] == [("Server A", "3.12")]
        r6 = mm.recall(query="!!!", now="2026-06-01T00:00:00Z", log_recall=False)
        assert r6["primary_beliefs"] == []
    finally:
        mm.close()
