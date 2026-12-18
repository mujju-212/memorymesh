"""Baselines (B1-B3) and MemoryMesh ablations for controlled evaluation (PRD §15.2)."""

from __future__ import annotations

from typing import Any

from memorymesh.core.config_loader import load_policy_config
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import EventType, EvidenceBasis
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.core.trust import TrustEngine
from memorymesh.eval.generator import EvalCase, EvalClaimSpec


def _context_matches(fact_ctx: dict[str, str], query_ctx: dict[str, str]) -> bool:
    for k, v in fact_ctx.items():
        if k not in query_ctx or query_ctx[k] != v:
            return False
    return True


def _select_baseline_claims(
    case: EvalCase,
    mode: str,
    res_ent: EntityResolver,
    res_pred: PredicateRegistry,
    subject: str,
    predicate: str,
    context: dict[str, str],
) -> list[EvalClaimSpec]:
    q_ent = res_ent.resolve(subject).entity_id
    q_pred = res_pred.resolve(predicate).name
    matching = [
        cl
        for cl in case.claims
        if res_ent.resolve(cl.subject).entity_id == q_ent
        and res_pred.resolve(cl.predicate).name == q_pred
        and _context_matches(cl.context, context)
    ]
    if not matching:
        return []
    if mode == "b1":
        return matching
    if mode == "b2":
        return [matching[-1]]
    if mode == "b3":
        # Tie-break equal valid_from by latest recorded_at, then last-written (ingestion order)
        _, winner = max(
            enumerate(matching),
            key=lambda item: (item[1].valid_from, item[1].recorded_at or item[1].valid_from, item[0]),
        )
        return [winner]
    raise ValueError(f"Unknown baseline mode: {mode}")


def _run_baseline_detailed(case: EvalCase, mode: str) -> tuple[set[str], bool, dict[str, Any]]:
    cfg = load_policy_config()
    res_ent = EntityResolver(cfg.aliases)
    res_pred = PredicateRegistry(cfg.predicates)

    selected = _select_baseline_claims(
        case, mode, res_ent, res_pred, case.query_subject, case.query_predicate, case.query_context
    )
    vals = {cl.value for cl in selected}
    returned_polarities = {(cl.value, bool(cl.polarity)) for cl in selected}

    review_kinds: set[str] = set()
    has_ambiguous = False
    for cl in case.claims:
        ent_res = res_ent.resolve(cl.subject)
        if ent_res.is_new and ent_res.ambiguous_candidates:
            review_kinds.add("NEW_ENTITY")
            has_ambiguous = True

    unrelated_ok = True
    if case.unrelated_check is not None:
        u_subj, u_pred, u_exp = case.unrelated_check
        u_selected = _select_baseline_claims(case, mode, res_ent, res_pred, u_subj, u_pred, {})
        unrelated_ok = {cl.value for cl in u_selected} == {u_exp}

    return vals, False, {
        "returned_polarities": returned_polarities,
        "review_kinds": review_kinds,
        "has_ambiguous": has_ambiguous,
        "unrelated_ok": unrelated_ok,
    }


def run_b1_append_only_detailed(case: EvalCase) -> tuple[set[str], bool, dict[str, Any]]:
    """B1: Append-only retrieval returning all matching claims plus actual metadata."""
    return _run_baseline_detailed(case, "b1")


def run_b2_last_write_wins_detailed(case: EvalCase) -> tuple[set[str], bool, dict[str, Any]]:
    """B2: Last-write-wins overwrite (ingestion order) plus actual metadata."""
    return _run_baseline_detailed(case, "b2")


def run_b3_max_timestamp_detailed(case: EvalCase) -> tuple[set[str], bool, dict[str, Any]]:
    """B3: Extraction + max(valid_from, recorded_at, write_order) plus actual metadata."""
    return _run_baseline_detailed(case, "b3")


def run_b1_append_only(case: EvalCase) -> tuple[set[str], bool]:
    """B1: Append-only retrieval returning all matching claims (vector-RAG style)."""
    vals, abst, _ = run_b1_append_only_detailed(case)
    return vals, abst


def run_b2_last_write_wins(case: EvalCase) -> tuple[set[str], bool]:
    """B2: Last-write-wins overwrite (ingestion order)."""
    vals, abst, _ = run_b2_last_write_wins_detailed(case)
    return vals, abst


def run_b3_max_timestamp(case: EvalCase) -> tuple[set[str], bool]:
    """B3: Extraction + blind max(valid_from) without trust, disputes, or cascades."""
    vals, abst, _ = run_b3_max_timestamp_detailed(case)
    return vals, abst


def run_memorymesh(case: EvalCase, ablation: str | None = None) -> tuple[set[str], bool, dict[str, Any]]:
    """Run MemoryMesh (full or ablated) on an EvalCase."""
    mm = MemoryMesh(":memory:")

    if ablation == "no_trust_gate":
        # Truly disable trust-based gating: flatten every trust source to a
        # uniform 0.80 (class trusts, per-source overrides, agent ceilings)
        # while keeping tau at its normal 0.15. With equal trust everywhere
        # delta == 0.0, so R8 FORWARD + delta >= 0 -> REPLACE_UPDATE lets
        # low-trust poisoning overwrite SYSTEM_OF_RECORD, while SAME/correction
        # conflicts still DISPUTE (dispute cases keep abstaining).
        for sc_entry in mm.cfg.trust.get("source_classes", {}).values():
            if isinstance(sc_entry, dict):
                sc_entry["trust"] = 0.80
                sc_entry["quarantined"] = False
        mm.cfg.sources["sources"] = {}
        mm.cfg.sources["failed_sources"] = []
        for agent_entry in mm.cfg.agents.get("agents", {}).values():
            if isinstance(agent_entry, dict):
                agent_entry["max_trust"] = 0.80
        # Rebuild the engine so mm.remember uses the ablated config too;
        # replay constructs a fresh TrustEngine from the same mutated cfg.
        mm.trust_engine = TrustEngine(mm.cfg)
    elif ablation == "no_disputed_state":
        mm.cfg.trust["parameters"]["tau"] = 0.0
    elif ablation == "no_echo_defense":
        mm.cfg.trust["parameters"]["echo_window_hours"] = 0

    last_episode_id: str | None = None
    for cl in case.claims:
        if cl.recall_before and ablation != "no_echo_defense":
            mm.replay()
            mm.recall(
                subject=cl.subject,
                predicate=cl.predicate,
                context=cl.context,
                now=cl.recorded_at or cl.valid_from,
                agent_id=cl.agent_id,
                log_recall=True,
            )
        depends = [] if ablation == "no_cascade" else cl.depends_on
        ev_type = (
            EventType.UPDATE
            if (ablation == "no_update_revision_split" and cl.event_type == EventType.CORRECTION)
            else cl.event_type
        )
        ev_basis = (
            EvidenceBasis.OBSERVED
            if (ablation == "no_echo_defense" and cl.evidence_basis == EvidenceBasis.FROM_MEMORY_RECALL)
            else cl.evidence_basis
        )
        rem_res = mm.remember(
            subject=cl.subject,
            predicate=cl.predicate,
            value=cl.value,
            quote=cl.quote,
            source_id=cl.source_id,
            source_class=cl.source_class,
            agent_id=cl.agent_id,
            valid_from=cl.valid_from,
            valid_to=cl.valid_to,
            valid_from_explicit=cl.valid_from_explicit,
            event_type=ev_type,
            context=cl.context,
            recorded_at=cl.recorded_at,
            depends_on=depends,
            polarity=cl.polarity,
            evidence_basis=ev_basis,
            auto_replay=False,
        )
        last_episode_id = rem_res["episode_id"]
    mm.replay()

    for action in case.post_actions:
        if action == "retract_last_episode" and last_episode_id is not None:
            mm.retract_episode(last_episode_id, reason="eval retraction", retracted_by="admin@local")
        elif action == "forget_last_episode" and last_episode_id is not None:
            mm.forget_episode(last_episode_id, reason="eval tombstone", redacted_by="admin@local")

    recall_intent = "current" if ablation == "no_bitemporal" else case.query_intent
    recall_as_of = None if ablation == "no_bitemporal" else (case.query_time if case.query_intent == "as_of" else None)
    recall_known_at = None if ablation == "no_bitemporal" else case.known_at

    res = mm.recall(
        subject=case.query_subject,
        predicate=case.query_predicate,
        context=case.query_context,
        intent=recall_intent,
        as_of=recall_as_of,
        known_at=recall_known_at,
        now=case.query_time,
        log_recall=False,
    )
    vals = {b["value"] for b in res["primary_beliefs"]}
    unrelated_ok = True
    if case.unrelated_check is not None:
        u_subj, u_pred, u_exp = case.unrelated_check
        u_res = mm.recall(subject=u_subj, predicate=u_pred, now=case.query_time, log_recall=False)
        unrelated_ok = {b["value"] for b in u_res["primary_beliefs"]} == {u_exp}

    polarities_ok = True
    if case.expected_polarities is not None:
        got_pol = {b["value"]: bool(b["polarity"]) for b in res["primary_beliefs"]}
        polarities_ok = got_pol == case.expected_polarities

    review_ok = True
    if case.expected_review_kinds or case.expected_ambiguous:
        rq = mm.store.list_review_queue()
        rq_kinds = {item["kind"] for item in rq}
        if case.expected_review_kinds and not case.expected_review_kinds.issubset(rq_kinds):
            review_ok = False
        if case.expected_ambiguous and not any(bool(item.get("detail", {}).get("ambiguous_candidates")) for item in rq):
            review_ok = False

    confidence_ok = True
    if case.expected_max_confidence is not None:
        confidence_ok = all(
            float(b["confidence"]) <= case.expected_max_confidence + 1e-9
            for b in res["primary_beliefs"]
        )

    mm.close()
    return vals, bool(res["abstain"]), {
        "unrelated_ok": unrelated_ok,
        "polarities_ok": polarities_ok,
        "review_ok": review_ok,
        "confidence_ok": confidence_ok,
    }
