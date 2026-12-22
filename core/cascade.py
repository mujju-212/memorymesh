"""Condition-based dependency evaluation and cascade pass (PRD §8)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import networkx as nx

from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import FactStatus
from memorymesh.core.normalize import _normalize_op, compare_values, eval_condition
from memorymesh.core.policy import DerivedFact, intervals_overlap, scope_relation
from memorymesh.core.predicates import PredicateRegistry


def _condition_holds_on_fact(fact: DerivedFact, cond: dict[str, Any], value_type: str) -> bool:
    try:
        from memorymesh.core.normalize import normalize_value

        op_raw = str(cond["op"]).strip().lower()
        op_norm = _normalize_op(op_raw)
        if op_raw == "not_in":
            op_norm = "not_in"
        try:
            if fact.polarity:
                if op_norm == "not_in":
                    items = cond["value"] if isinstance(cond["value"], (list, tuple, set)) else [str(cond["value"])]
                    return not any(eval_condition(fact.value, "eq", item, value_type) for item in items)
                return eval_condition(fact.value, cond["op"], cond["value"], value_type)
            if value_type == "bool":
                return not eval_condition(fact.value, cond["op"], cond["value"], value_type)
            # Non-bool negated fact (entity.pred != fact.value) only speaks to fact.value:
            if op_norm == "ne":
                return compare_values(fact.value, cond["value"], value_type) == "EQUIVALENT"
            # eq, in, lt, le, gt, ge cannot be proven from != fact.value
            return False
        except ValueError:
            # Fallback for non-semver strings (e.g. "15-alpine", "sqlalchemy-1.4")
            if not fact.polarity:
                return False
            a_s = normalize_value(fact.value, "string")
            if op_norm == "eq":
                return a_s == normalize_value(cond["value"], "string")
            if op_norm == "ne":
                return a_s != normalize_value(cond["value"], "string")
            if op_norm in {"in", "not_in"}:
                items = cond["value"] if isinstance(cond["value"], (list, tuple, set)) else [str(cond["value"])]
                matched = any(a_s == normalize_value(item, "string") for item in items)
                return matched if op_norm == "in" else not matched
            return False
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
            # Check for cycles before adding DAG edges (keep all matching scopes;
            # specificity is resolved per time point during timeline evaluation).
            safe_premises: list[DerivedFact] = []
            for pf in prem_facts:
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
            collapsed_prem = [
                pf
                for pf in non_retracted
                if pf.status == FactStatus.INVALIDATED_BY_CASCADE
                and (pf.valid_to is not None and pf.valid_to <= pf.valid_from)
                and pf.valid_from >= f.valid_from
                and (f.valid_to is None or pf.valid_from < f.valid_to)
            ]
            # Also catch premises that collapsed at or before f.valid_from
            collapsed_at_or_before = [
                pf
                for pf in non_retracted
                if pf.status == FactStatus.INVALIDATED_BY_CASCADE
                and (pf.valid_to is not None and pf.valid_to <= pf.valid_from)
                and pf.valid_from <= f.valid_from
                and (f.valid_to is None or pf.valid_from < f.valid_to)
            ]
            if not overlapping_prem:
                if collapsed_at_or_before:
                    # Pick most specific collapsed premise
                    best_col = sorted(
                        collapsed_at_or_before,
                        key=lambda pf: (-pf.scope_specificity, pf.valid_from, pf.fact_id),
                    )[0]
                    cascade_end = f.valid_from
                    cascade_cause = best_col.fact_id
                    break
                missing_premise = True
                continue

            # Build effective timeline over [f.valid_from, f.valid_to) preferring highest
            # scope_specificity at each time point.
            # Collect all boundary points within [f.valid_from, f.valid_to).
            boundaries: set[datetime] = {f.valid_from}
            for pf in overlapping_prem:
                if pf.valid_from > f.valid_from and (f.valid_to is None or pf.valid_from < f.valid_to):
                    boundaries.add(pf.valid_from)
                if pf.valid_to is not None and pf.valid_to > f.valid_from and (f.valid_to is None or pf.valid_to < f.valid_to):
                    boundaries.add(pf.valid_to)
            for pf in collapsed_prem:
                if pf.valid_from > f.valid_from and (f.valid_to is None or pf.valid_from < f.valid_to):
                    boundaries.add(pf.valid_from)
            sorted_pts = sorted(boundaries)

            def _covering_at(t: datetime) -> list[DerivedFact]:
                cov = [
                    pf
                    for pf in overlapping_prem
                    if pf.valid_from <= t and (pf.valid_to is None or t < pf.valid_to)
                ]
                if not cov:
                    return []
                max_s = max(pf.scope_specificity for pf in cov)
                return [pf for pf in cov if pf.scope_specificity == max_s]

            def _collapsed_at(t: datetime) -> list[DerivedFact]:
                return [
                    pf
                    for pf in non_retracted
                    if pf.status == FactStatus.INVALIDATED_BY_CASCADE
                    and pf.valid_to is not None
                    and pf.valid_to <= pf.valid_from
                    and pf.valid_from == t
                ]

            def _coexisting_satisfier(
                exclude: DerivedFact,
                pool: list[DerivedFact],
                t: datetime,
            ) -> DerivedFact | None:
                """Another premise in the same context covering t that satisfies the condition."""
                for q in pool:
                    if q is exclude:
                        continue
                    if q.context != exclude.context:
                        continue
                    if q.status not in {FactStatus.ACTIVE, FactStatus.SUSPECT, FactStatus.HISTORICAL}:
                        continue
                    if not (q.valid_from <= t and (q.valid_to is None or t < q.valid_to)):
                        continue
                    if _condition_holds_on_fact(q, cond, vtype):
                        return q
                return None

            satisfied_at_start = False
            violated_at: datetime | None = None
            violating_id: str | None = None

            for idx, t in enumerate(sorted_pts):
                cov = _covering_at(t)
                # Check if a collapsed premise at t is at least as specific as any covering premise
                col_here = [
                    pf
                    for pf in (collapsed_at_or_before if t == f.valid_from else _collapsed_at(t))
                    if not cov or pf.scope_specificity >= cov[0].scope_specificity
                ]
                if col_here:
                    best_col = sorted(col_here, key=lambda pf: (-pf.scope_specificity, pf.fact_id))[0]
                    violated_at = t
                    violating_id = best_col.fact_id
                    break

                if not cov:
                    if idx == 0:
                        # Uncovered prefix at f.valid_from while a later premise exists
                        violated_at = f.valid_from
                        first_later = sorted(overlapping_prem, key=lambda pf: (pf.valid_from, pf.fact_id))[0]
                        violating_id = first_later.fact_id
                        break
                    # Gap after an earlier covering premise ended at t
                    prev_cov = _covering_at(sorted_pts[idx - 1])
                    prev_id = prev_cov[0].fact_id if prev_cov else overlapping_prem[0].fact_id
                    violated_at = t
                    violating_id = prev_id
                    break

                # Check DISPUTED cluster at time t
                disputed_here = [pf for pf in cov if pf.status == FactStatus.DISPUTED]
                if disputed_here:
                    holds_any = any(_condition_holds_on_fact(pf, cond, vtype) for pf in disputed_here)
                    violates_any = any(not _condition_holds_on_fact(pf, cond, vtype) for pf in disputed_here)
                    if holds_any and violates_any:
                        if idx == 0:
                            satisfied_at_start = True
                        has_suspect = True
                        premise_confs.append(min(pf.confidence for pf in disputed_here))
                        continue

                # Evaluate non-disputed (or unanimous disputed) covering premises at t
                ordered_cov = sorted(cov, key=lambda pf: (pf.valid_from, pf.fact_id))
                step_ok = False
                step_viol_id: str | None = None
                for pf in ordered_cov:
                    if _condition_holds_on_fact(pf, cond, vtype):
                        step_ok = True
                        premise_confs.append(pf.confidence)
                        if pf.status == FactStatus.SUSPECT:
                            has_suspect = True
                        break
                    else:
                        satisfier = _coexisting_satisfier(pf, cov, t)
                        if satisfier is not None:
                            step_ok = True
                            premise_confs.append(satisfier.confidence)
                            if satisfier.status == FactStatus.SUSPECT:
                                has_suspect = True
                            break
                        step_viol_id = pf.fact_id

                if step_ok:
                    if idx == 0:
                        satisfied_at_start = True
                else:
                    violated_at = t
                    violating_id = step_viol_id or ordered_cov[0].fact_id
                    break

            # Also check if the last covering premise ends before f.valid_to (or f.valid_to is None)
            if violated_at is None and sorted_pts:
                last_t = sorted_pts[-1]
                last_cov = _covering_at(last_t)
                if last_cov:
                    # Find the latest valid_to among satisfying premises in last_cov
                    sat_last = [pf for pf in last_cov if _condition_holds_on_fact(pf, cond, vtype)]
                    if sat_last and all(pf.valid_to is not None for pf in sat_last):
                        max_end = max(pf.valid_to for pf in sat_last if pf.valid_to is not None)
                        if f.valid_to is None or max_end < f.valid_to:
                            # Check if any premise covers max_end
                            if not _covering_at(max_end):
                                violated_at = max_end
                                violating_id = sat_last[0].fact_id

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
            if f.status == FactStatus.ACTIVE:
                f.status = FactStatus.SUSPECT
                f.status_reason = "premise_disputed"
        elif missing_premise:
            if f.status == FactStatus.ACTIVE:
                f.status_reason = "premise_unverified"

        if premise_confs:
            # Weakest-link cap (PRD §6.3)
            f.confidence = round(min(f.confidence, min(premise_confs)), 6)
