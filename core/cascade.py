"""Condition-based dependency evaluation and cascade pass (PRD §8)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import networkx as nx

from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import FactStatus
from memorymesh.core.normalize import eval_condition
from memorymesh.core.policy import DerivedFact, intervals_overlap, scope_relation
from memorymesh.core.predicates import PredicateRegistry


def _condition_holds_on_fact(fact: DerivedFact, cond: dict[str, Any], value_type: str) -> bool:
    try:
        return eval_condition(fact.value, cond["op"], cond["value"], value_type)
    except (ValueError, KeyError):
        return False


def _matching_premise_facts(
    all_facts: list[DerivedFact],
    entity_id: str,
    predicate: str,
    cond_context: dict[str, str],
) -> list[DerivedFact]:
    matches = []
    for f in all_facts:
        if f.entity_id != entity_id or f.predicate != predicate:
            continue
        if f.status in {FactStatus.REJECTED, FactStatus.QUARANTINED}:
            continue
        # Premise applies if its context is equal to or broader than cond_context (subset of cond_context)
        s_rel = scope_relation(cond_context, f.context)
        if s_rel in {"EQUAL", "NEW_NARROWER"}:
            matches.append(f)
    return matches


def evaluate_dependencies(
    facts_by_id: dict[str, DerivedFact],
    entity_resolver: EntityResolver,
    predicate_registry: PredicateRegistry,
    edges: list[dict[str, Any]],
    review_queue: list[dict[str, Any]],
) -> None:
    """Evaluate all condition-based dependencies in topological order after partition replay."""
    all_facts = list(facts_by_id.values())
    dag = nx.DiGraph()
    for f in all_facts:
        dag.add_node(f.fact_id)

    # Map each derived fact -> its resolved premise fact IDs for topological ordering & cycle guard
    derived_premise_links: dict[str, list[tuple[dict[str, Any], list[DerivedFact], str]]] = {}
    for f in all_facts:
        if not f.depends_on:
            continue
        links = []
        for cond in f.depends_on:
            p_ent = entity_resolver.resolve(cond["entity"]).entity_id
            p_spec = predicate_registry.resolve(cond["predicate"])
            cond_ctx = cond.get("context", {}) or {}
            prem_facts = _matching_premise_facts(all_facts, p_ent, p_spec.name, cond_ctx)
            # Prefer most specific scope if multiple scopes exist
            if prem_facts:
                max_spec = max(pf.scope_specificity for pf in prem_facts)
                specific = [pf for pf in prem_facts if pf.scope_specificity == max_spec]
            else:
                specific = []
            # Check for cycles before adding DAG edges
            safe_premises: list[DerivedFact] = []
            for pf in specific:
                if pf.fact_id == f.fact_id or nx.has_path(dag, f.fact_id, pf.fact_id):
                    review_queue.append(
                        {
                            "item_id": f"cycle:{f.fact_id}:{pf.fact_id}",
                            "kind": "DEPENDENCY_CYCLE",
                            "claim_id": f.fact_id,
                            "detail": {"premise_fact_id": pf.fact_id, "condition": cond},
                        }
                    )
                else:
                    dag.add_edge(pf.fact_id, f.fact_id)
                    safe_premises.append(pf)
            links.append((cond, safe_premises, p_spec.value_type))
        derived_premise_links[f.fact_id] = links

    # Topological evaluation: premises before dependents
    for fid in nx.topological_sort(dag):
        f = facts_by_id[fid]
        if fid not in derived_premise_links:
            continue
        if f.status in {FactStatus.RETRACTED, FactStatus.REJECTED, FactStatus.QUARANTINED}:
            continue

        links = derived_premise_links[fid]
        premise_confs: list[float] = []
        missing_premise = False
        has_suspect = False
        cascade_end: datetime | None = None
        cascade_cause: str | None = None
        retracted_collapse = False

        for cond, prem_facts, vtype in links:
            if not prem_facts:
                missing_premise = True
                continue

            # Record DEPENDS_ON graph edges
            for pf in prem_facts:
                edges.append(
                    {
                        "from_id": f.fact_id,
                        "to_id": pf.fact_id,
                        "type": "DEPENDS_ON",
                        "meta": {"condition": cond},
                    }
                )

            # Separate non-retracted timeline vs retracted-only
            non_retracted = [pf for pf in prem_facts if pf.status != FactStatus.RETRACTED]
            retracted = [pf for pf in prem_facts if pf.status == FactStatus.RETRACTED]

            if not non_retracted and retracted:
                # Condition only held because of an erroneous retracted fact -> interval collapses
                retracted_collapse = True
                cascade_cause = retracted[0].fact_id
                break

            # Evaluate overlapping facts across [f.valid_from, f.valid_to)
            overlapping_prem = [
                pf
                for pf in non_retracted
                if intervals_overlap(f.valid_from, f.valid_to, pf.valid_from, pf.valid_to)
            ]
            if not overlapping_prem:
                # Check if a premise collapsed via cascade before/at f.valid_from (e.g. 2-hop cascade)
                collapsed_prem = [
                    pf
                    for pf in non_retracted
                    if pf.status == FactStatus.INVALIDATED_BY_CASCADE
                    and pf.valid_from <= f.valid_from
                    and (f.valid_to is None or pf.valid_from < f.valid_to)
                ]
                if collapsed_prem:
                    cascade_end = f.valid_from
                    cascade_cause = collapsed_prem[0].fact_id
                    break
                missing_premise = True
                continue

            # Check for DISPUTED premises where candidates disagree on the condition
            disputed_prem = [pf for pf in overlapping_prem if pf.status == FactStatus.DISPUTED]
            if disputed_prem:
                holds_any = any(_condition_holds_on_fact(pf, cond, vtype) for pf in disputed_prem)
                violates_any = any(not _condition_holds_on_fact(pf, cond, vtype) for pf in disputed_prem)
                if holds_any and violates_any:
                    has_suspect = True
                    premise_confs.append(min(pf.confidence for pf in disputed_prem))
                    continue

            # Walk chronological premise timeline
            ordered = sorted(overlapping_prem, key=lambda pf: (pf.valid_from, pf.fact_id))
            satisfied_at_start = False
            violated_at: datetime | None = None
            violating_id: str | None = None

            for pf in ordered:
                # Check if premise itself was invalidated by cascade
                if pf.status == FactStatus.INVALIDATED_BY_CASCADE:
                    # Premise valid only up to pf.valid_to
                    if _condition_holds_on_fact(pf, cond, vtype):
                        satisfied_at_start = True
                        premise_confs.append(pf.confidence)
                        if pf.valid_to is not None and (f.valid_to is None or pf.valid_to < f.valid_to):
                            violated_at = pf.valid_to
                            violating_id = pf.fact_id
                            break
                    else:
                        violated_at = max(f.valid_from, pf.valid_from)
                        violating_id = pf.fact_id
                        break
                elif _condition_holds_on_fact(pf, cond, vtype):
                    satisfied_at_start = True
                    premise_confs.append(pf.confidence)
                    if pf.status == FactStatus.SUSPECT:
                        has_suspect = True
                else:
                    violated_at = max(f.valid_from, pf.valid_from)
                    violating_id = pf.fact_id
                    break

            if not satisfied_at_start and violated_at is not None:
                # Condition never held at start of derived fact
                cascade_end = f.valid_from
                cascade_cause = violating_id
                break
            if violated_at is not None:
                if cascade_end is None or violated_at < cascade_end:
                    cascade_end = violated_at
                    cascade_cause = violating_id

        if retracted_collapse:
            f.status = FactStatus.INVALIDATED_BY_CASCADE
            f.valid_to = f.valid_from
            f.status_reason = f"premise_retracted:{cascade_cause}"
        elif cascade_end is not None:
            f.status = FactStatus.INVALIDATED_BY_CASCADE
            f.valid_to = cascade_end
            f.status_reason = f"cascade:{cascade_cause}"
        elif has_suspect:
            f.status = FactStatus.SUSPECT
            f.status_reason = "premise_disputed"
        elif missing_premise:
            if f.status == FactStatus.ACTIVE:
                f.status_reason = "premise_unverified"

        if premise_confs:
            # Weakest-link cap (PRD §6.3)
            f.confidence = round(min(f.confidence, min(premise_confs)), 6)
