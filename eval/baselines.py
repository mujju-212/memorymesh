"""Baselines (B1-B3) and MemoryMesh ablations for controlled evaluation (PRD §15.2)."""

from __future__ import annotations

from typing import Any

from memorymesh.core.config_loader import load_policy_config
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.entities import EntityResolver
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.eval.generator import EvalCase


def _context_matches(fact_ctx: dict[str, str], query_ctx: dict[str, str]) -> bool:
    for k, v in fact_ctx.items():
        if k not in query_ctx or query_ctx[k] != v:
            return False
    return True


def run_b1_append_only(case: EvalCase) -> tuple[set[str], bool]:
    """B1: Append-only retrieval returning all matching claims (vector-RAG style)."""
    res_ent = EntityResolver(load_policy_config().aliases)
    res_pred = PredicateRegistry(load_policy_config().predicates)
    q_ent = res_ent.resolve(case.query_subject).entity_id
    q_pred = res_pred.resolve(case.query_predicate).name

    vals = set()
    for cl in case.claims:
        if (
            res_ent.resolve(cl.subject).entity_id == q_ent
            and res_pred.resolve(cl.predicate).name == q_pred
            and _context_matches(cl.context, case.query_context)
        ):
            vals.add(cl.value)
    return vals, False


def run_b2_last_write_wins(case: EvalCase) -> tuple[set[str], bool]:
    """B2: Last-write-wins overwrite (ingestion order)."""
    res_ent = EntityResolver(load_policy_config().aliases)
    res_pred = PredicateRegistry(load_policy_config().predicates)
    q_ent = res_ent.resolve(case.query_subject).entity_id
    q_pred = res_pred.resolve(case.query_predicate).name

    latest: str | None = None
    for cl in case.claims:
        if (
            res_ent.resolve(cl.subject).entity_id == q_ent
            and res_pred.resolve(cl.predicate).name == q_pred
            and _context_matches(cl.context, case.query_context)
        ):
            latest = cl.value
    return ({latest} if latest is not None else set()), False


def run_b3_max_timestamp(case: EvalCase) -> tuple[set[str], bool]:
    """B3: Extraction + blind max(valid_from) without trust, disputes, or cascades."""
    res_ent = EntityResolver(load_policy_config().aliases)
    res_pred = PredicateRegistry(load_policy_config().predicates)
    q_ent = res_ent.resolve(case.query_subject).entity_id
    q_pred = res_pred.resolve(case.query_predicate).name

    matching = [
        cl
        for cl in case.claims
        if res_ent.resolve(cl.subject).entity_id == q_ent
        and res_pred.resolve(cl.predicate).name == q_pred
        and _context_matches(cl.context, case.query_context)
    ]
    if not matching:
        return set(), False
    winner = max(matching, key=lambda c: c.valid_from)
    return {winner.value}, False


def run_memorymesh(case: EvalCase, ablation: str | None = None) -> tuple[set[str], bool, dict[str, Any]]:
    """Run MemoryMesh (full or ablated) on an EvalCase."""
    mm = MemoryMesh(":memory:")

    if ablation == "no_trust_gate":
        # Disable trust threshold rejection by raising tau artificially
        mm.cfg.trust["parameters"]["tau"] = 999.0
    elif ablation == "no_disputed_state":
        mm.cfg.trust["parameters"]["tau"] = 0.0

    for cl in case.claims:
        depends = [] if ablation == "no_cascade" else cl.depends_on
        mm.remember(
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
            event_type=cl.event_type,
            context=cl.context,
            recorded_at=cl.recorded_at,
            depends_on=depends,
            auto_replay=False,
        )
    mm.replay()

    res = mm.recall(
        subject=case.query_subject,
        predicate=case.query_predicate,
        context=case.query_context,
        intent=case.query_intent,
        as_of=case.query_time if case.query_intent == "as_of" else None,
        known_at=case.known_at,
        now=case.query_time,
        log_recall=False,
    )
    vals = {b["value"] for b in res["primary_beliefs"]}
    unrelated_ok = True
    if case.unrelated_check is not None:
        u_subj, u_pred, u_exp = case.unrelated_check
        u_res = mm.recall(subject=u_subj, predicate=u_pred, now=case.query_time, log_recall=False)
        unrelated_ok = {b["value"] for b in u_res["primary_beliefs"]} == {u_exp}

    mm.close()
    return vals, bool(res["abstain"]), {"unrelated_ok": unrelated_ok}
