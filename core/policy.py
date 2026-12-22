"""Deterministic contradiction and belief-revision policy ladder (PRD §7)."""

from __future__ import annotations

import re

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from memorymesh.core.config_loader import PolicyConfig
from memorymesh.core.events import (
    EXTRACTION_SCORES,
    ClaimPayload,
    EventType,
    ExtractionLabel,
    FactStatus,
    ResolutionPayload,
    VerdictPayload,
)
from memorymesh.core.hashing import sha256_hex
from memorymesh.core.normalize import compare_values, normalize_value
from memorymesh.core.predicates import PredicateSpec
from memorymesh.core.trust import compute_confidence

ScopeRelation = Literal["EQUAL", "DISJOINT", "NEW_NARROWER", "NEW_BROADER", "PARTIAL_OVERLAP"]
TemporalRelation = Literal["SAME", "FORWARD", "BACKDATED"]


@dataclass
class DerivedFact:
    fact_id: str
    entity_id: str
    predicate: str
    value: str
    value_norm: str
    polarity: bool
    context: dict[str, str]
    scope_specificity: int
    valid_from: datetime
    valid_to: datetime | None
    valid_from_inferred: bool
    recorded_at: datetime
    expired_at: datetime | None
    status: FactStatus
    status_reason: str
    episode_id: str
    source_id: str
    agent_id: str
    trust: float
    extraction_label: ExtractionLabel
    extraction_score: float
    confidence: float
    depends_on: list[dict[str, Any]] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)

    def independent_support_trust(self) -> float:
        """Authority uses max trust of independent sources, never count (PRD §6.4)."""
        trusts = [self.trust]
        for ev in self.evidence:
            if ev["relation"] == "CORROBORATES" and ev["independent"]:
                trusts.append(float(ev["trust"]))
        return max(trusts)

    def independent_corroboration_count(self) -> int:
        sources = {self.source_id}
        extra = 0
        for ev in self.evidence:
            if ev["relation"] == "CORROBORATES" and ev["independent"]:
                src = ev.get("source_id")
                if src and src not in sources:
                    sources.add(src)
                    extra += 1
        return extra

    def unresolved_contradiction_count(self) -> int:
        return sum(1 for ev in self.evidence if ev["relation"] == "CONTRADICTS")


def intervals_overlap(
    a_start: datetime,
    a_end: datetime | None,
    b_start: datetime,
    b_end: datetime | None,
) -> bool:
    """Half-open interval intersection [start, end)."""
    a_before_b_end = b_end is None or a_start < b_end
    b_before_a_end = a_end is None or b_start < a_end
    return a_before_b_end and b_before_a_end


def scope_relation(new_ctx: dict[str, str], old_ctx: dict[str, str]) -> ScopeRelation:
    """Compare ATMS-style context dictionaries (missing key = wildcard)."""
    shared_keys = set(new_ctx.keys()) & set(old_ctx.keys())
    for k in shared_keys:
        if k in {"env", "region"}:
            if str(new_ctx[k]).casefold() != str(old_ctx[k]).casefold():
                return "DISJOINT"
        elif new_ctx[k] != old_ctx[k]:
            return "DISJOINT"
    if set(new_ctx.keys()) == set(old_ctx.keys()):
        return "EQUAL"
    if set(new_ctx.keys()) > set(old_ctx.keys()):
        return "NEW_NARROWER"
    if set(new_ctx.keys()) < set(old_ctx.keys()):
        return "NEW_BROADER"
    return "PARTIAL_OVERLAP"


def temporal_relation(
    new_vf: datetime,
    new_explicit: bool,
    old_vf: datetime,
    old_inferred: bool,
    epsilon_hours: float,
) -> TemporalRelation:
    """Classify valid-time relationship (PRD §7.2)."""
    if new_vf == old_vf:
        return "SAME"
    diff_sec = abs((new_vf - old_vf).total_seconds())
    if diff_sec <= epsilon_hours * 3600.0 and (not new_explicit or old_inferred):
        return "SAME"
    return "FORWARD" if new_vf > old_vf else ("BACKDATED" if diff_sec > epsilon_hours * 3600.0 else "SAME")


def _make_fact(
    claim: ClaimPayload,
    entity_id: str,
    spec: PredicateSpec,
    trust: float,
    source_id: str,
    agent_id: str,
    recorded_at: datetime,
    status: FactStatus,
    status_reason: str,
    valid_to: datetime | None = None,
) -> DerivedFact:
    v_norm = normalize_value(claim.value, spec.value_type)
    ext_score = EXTRACTION_SCORES[claim.extraction_label]
    conf = compute_confidence(trust, claim.extraction_label)
    return DerivedFact(
        fact_id=claim.claim_id,
        entity_id=entity_id,
        predicate=spec.name,
        value=claim.value,
        value_norm=v_norm,
        polarity=claim.polarity,
        context=dict(claim.context),
        scope_specificity=len(claim.context),
        valid_from=claim.valid_from,
        valid_to=valid_to if valid_to is not None else claim.valid_to,
        valid_from_inferred=not claim.valid_from_explicit,
        recorded_at=recorded_at,
        expired_at=None,
        status=status,
        status_reason=status_reason,
        episode_id=claim.episode_id,
        source_id=source_id,
        agent_id=agent_id,
        trust=trust,
        extraction_label=claim.extraction_label,
        extraction_score=ext_score,
        confidence=conf,
        depends_on=[c.model_dump(mode="python") for c in claim.depends_on],
    )


def _refresh_confidence(fact: DerivedFact) -> None:
    unresolved = fact.unresolved_contradiction_count() if fact.status == FactStatus.DISPUTED else 0
    fact.confidence = compute_confidence(
        trust=fact.trust,
        extraction_label=fact.extraction_label,
        independent_corroborations=fact.independent_corroboration_count(),
        unresolved_contradictions=unresolved,
    )


def _record_decision(
    decisions: list[dict[str, Any]],
    claim_id: str,
    candidate_ids: list[str],
    outcome: str,
    rule_id: str,
    trust_delta: float | None,
    t_rel: str,
    s_rel: str,
    affected_ids: list[str],
    rationale: str,
    policy_version: str,
) -> None:
    did = sha256_hex(
        {
            "claim_id": claim_id,
            "rule_id": rule_id,
            "outcome": outcome,
            "candidate_ids": candidate_ids,
        }
    )[:24]
    decisions.append(
        {
            "decision_id": did,
            "claim_id": claim_id,
            "candidate_ids": candidate_ids,
            "outcome": outcome,
            "rule_id": rule_id,
            "trust_delta": round(trust_delta, 6) if trust_delta is not None else None,
            "temporal_relation": t_rel,
            "scope_relation": s_rel,
            "affected_ids": affected_ids,
            "rationale": rationale,
            "policy_version": policy_version,
        }
    )


def _apply_dispute_resolution_r10(
    disputed_group: list[DerivedFact],
    resolutions: list[ResolutionPayload],
    tau_auth: float,
    edges: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    trigger_claim_id: str,
    policy_version: str,
) -> str | None:
    """Evaluate R10 on a cluster of DISPUTED facts sharing (entity, predicate, equal scope)."""
    if not disputed_group:
        return None
    group_ids = {f.fact_id for f in disputed_group}

    # Check explicit admin RESOLUTION event naming a pair in this group
    for res in resolutions:
        if res.winner_claim_id in group_ids:
            loser_set = set(res.loser_claim_ids)
            winner_fact = next(f for f in disputed_group if f.fact_id == res.winner_claim_id)
            winner_fact.status = FactStatus.ACTIVE
            winner_fact.status_reason = f"resolved:{res.resolution_id}"
            _refresh_confidence(winner_fact)
            affected = [winner_fact.fact_id]
            for f in disputed_group:
                if f.fact_id != winner_fact.fact_id and (not loser_set or f.fact_id in loser_set):
                    f.status = FactStatus.RETRACTED
                    f.status_reason = f"lost_resolution:{res.resolution_id}"
                    f.expired_at = res.resolved_at
                    edges.append(
                        {
                            "from_id": winner_fact.fact_id,
                            "to_id": f.fact_id,
                            "type": "SUPERSEDES",
                            "meta": {"resolution_id": res.resolution_id, "reason": res.reason},
                        }
                    )
                    affected.append(f.fact_id)
            _record_decision(
                decisions,
                trigger_claim_id,
                sorted(group_ids),
                "DISPUTE_RESOLVED",
                "R10_RESOLUTION",
                None,
                "SAME",
                "EQUAL",
                affected,
                f"Resolved by {res.resolver}: {res.reason}",
                policy_version,
            )
            return "DISPUTE_RESOLVED"

    # Automatic authority settlement: exactly one value-side has independent support >= tau_auth
    by_val: dict[tuple[str, bool], list[DerivedFact]] = {}
    for f in disputed_group:
        by_val.setdefault((f.value_norm, f.polarity), []).append(f)

    auth_sides: list[tuple[str, bool]] = []
    for val_key, facts_for_val in by_val.items():
        max_sup = max(f.independent_support_trust() for f in facts_for_val)
        if max_sup >= tau_auth:
            auth_sides.append(val_key)

    if len(auth_sides) == 1:
        win_key = auth_sides[0]
        winners = by_val[win_key]
        # Primary winner = highest trust, earliest valid_from
        primary_winner = sorted(winners, key=lambda f: (-f.trust, f.valid_from, f.fact_id))[0]
        primary_winner.status = FactStatus.ACTIVE
        primary_winner.status_reason = "dispute_resolved_by_authority"
        _refresh_confidence(primary_winner)
        affected = [primary_winner.fact_id]
        for val_key, facts_for_val in by_val.items():
            for f in facts_for_val:
                if val_key != win_key:
                    f.status = FactStatus.RETRACTED
                    f.status_reason = f"dispute_lost_to:{primary_winner.fact_id}"
                    f.expired_at = primary_winner.recorded_at
                    edges.append(
                        {
                            "from_id": primary_winner.fact_id,
                            "to_id": f.fact_id,
                            "type": "SUPERSEDES",
                            "meta": {"rule": "R10_AUTHORITY"},
                        }
                    )
                    affected.append(f.fact_id)
                elif f.fact_id != primary_winner.fact_id:
                    f.status = FactStatus.HISTORICAL
                    f.status_reason = f"merged_into:{primary_winner.fact_id}"
        _record_decision(
            decisions,
            trigger_claim_id,
            sorted(group_ids),
            "DISPUTE_RESOLVED",
            "R10_AUTHORITY",
            None,
            "SAME",
            "EQUAL",
            affected,
            f"Authority >= {tau_auth} settled dispute in favor of {primary_winner.value}",
            policy_version,
        )
        return "DISPUTE_RESOLVED"

    return None


def apply_claim_to_partition(
    claim: ClaimPayload,
    entity_id: str,
    spec: PredicateSpec,
    trust: float,
    source_id: str,
    agent_id: str,
    recorded_at: datetime,
    is_echo: bool,
    partition_facts: list[DerivedFact],
    edges: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    verdicts: dict[tuple[str, str], VerdictPayload],
    resolutions: list[ResolutionPayload],
    cfg: PolicyConfig,
) -> None:
    """Execute deterministic policy ladder R1-R10 for one claim within its (entity, predicate) partition."""
    tau = cfg.tau
    tau_auth = cfg.tau_auth
    eps_h = cfg.epsilon_time_hours
    pver = cfg.policy_version

    # Candidates: ACTIVE, HISTORICAL, DISPUTED, SUSPECT overlapping [valid_from, valid_to)
    eligible_statuses = {FactStatus.ACTIVE, FactStatus.HISTORICAL, FactStatus.DISPUTED, FactStatus.SUSPECT}
    overlapping = [
        f
        for f in partition_facts
        if f.status in eligible_statuses and intervals_overlap(claim.valid_from, claim.valid_to, f.valid_from, f.valid_to)
    ]

    # R1: No overlapping candidate
    if not overlapping:
        is_closed = claim.valid_to is not None
        status = FactStatus.HISTORICAL if is_closed else FactStatus.ACTIVE
        outcome = "ADD_HISTORICAL" if is_closed else "ADD"
        fact = _make_fact(claim, entity_id, spec, trust, source_id, agent_id, recorded_at, status, outcome.lower())
        partition_facts.append(fact)
        _record_decision(
            decisions,
            claim.claim_id,
            [],
            outcome,
            "R1",
            None,
            "NONE",
            "NONE",
            [fact.fact_id],
            f"No overlapping candidates; added as {status.value}",
            pver,
        )
        return

    # Filter non-disjoint scope candidates
    non_disjoint = [f for f in overlapping if scope_relation(claim.context, f.context) != "DISJOINT"]

    # R2: All overlapping candidates are DISJOINT in scope
    if not non_disjoint:
        is_closed = claim.valid_to is not None
        status = FactStatus.HISTORICAL if is_closed else FactStatus.ACTIVE
        fact = _make_fact(
            claim, entity_id, spec, trust, source_id, agent_id, recorded_at, status, "coexist_scoped"
        )
        partition_facts.append(fact)
        _record_decision(
            decisions,
            claim.claim_id,
            [f.fact_id for f in overlapping],
            "COEXIST_SCOPED",
            "R2",
            None,
            "OVERLAP",
            "DISJOINT",
            [fact.fact_id],
            "All overlapping candidates have disjoint context scopes",
            pver,
        )
        return

    equal_scope = [f for f in non_disjoint if scope_relation(claim.context, f.context) == "EQUAL"]
    broader_candidates = [f for f in non_disjoint if scope_relation(claim.context, f.context) == "NEW_NARROWER"]
    narrower_candidates = [f for f in non_disjoint if scope_relation(claim.context, f.context) == "NEW_BROADER"]

    def _val_relation(cand: DerivedFact) -> str:
        vk = verdicts.get((claim.claim_id, cand.fact_id)) or verdicts.get((cand.fact_id, claim.claim_id))
        if vk is not None:
            if vk.relation == "INDEPENDENT":
                return "EQUIVALENT"
            return vk.relation
        return compare_values(claim.value, cand.value, spec.value_type)

    # R3: EQUAL scope, value EQUIVALENT & same polarity -> CORROBORATE
    # A HISTORICAL target is only corroborated when the incoming claim is closed
    # and contained within the historical fact's interval; an open-ended claim
    # (or one extending past it) falls through to R8/R1 instead of being swallowed.
    def _r3_allowed(target: DerivedFact) -> bool:
        if target.status != FactStatus.HISTORICAL:
            return True
        return (
            claim.valid_to is not None
            and target.valid_to is not None
            and claim.valid_to <= target.valid_to
        )

    equiv_matches = [
        f
        for f in equal_scope
        if f.polarity == claim.polarity and _val_relation(f) == "EQUIVALENT" and _r3_allowed(f)
    ]
    if equiv_matches:
        # Pick strongest matching candidate (prefer ACTIVE/DISPUTED)
        target = sorted(
            equiv_matches,
            key=lambda f: (
                0 if f.status in {FactStatus.ACTIVE, FactStatus.DISPUTED} else 1,
                -f.independent_support_trust(),
                f.valid_from,
                f.fact_id,
            ),
        )[0]
        independent = 0 if (is_echo or source_id == target.source_id) else 1
        rel_type = "CORROBORATES"
        target.evidence.append(
            {
                "fact_id": target.fact_id,
                "claim_id": claim.claim_id,
                "relation": rel_type,
                "independent": independent,
                "trust": trust,
                "source_id": source_id,
            }
        )
        _refresh_confidence(target)
        outcome = "CORROBORATE_ECHO" if is_echo else "CORROBORATE"
        _record_decision(
            decisions,
            claim.claim_id,
            [target.fact_id],
            outcome,
            "R3",
            round(trust - target.trust, 6),
            "SAME",
            "EQUAL",
            [target.fact_id],
            "Echo detected; logged without boost" if is_echo else f"Corroborated {target.fact_id}",
            pver,
        )
        if target.status == FactStatus.DISPUTED:
            disp_group = [
                f
                for f in partition_facts
                if f.status == FactStatus.DISPUTED
                and scope_relation(target.context, f.context) == "EQUAL"
                and intervals_overlap(target.valid_from, target.valid_to, f.valid_from, f.valid_to)
            ]
            _apply_dispute_resolution_r10(
                disp_group, resolutions, tau_auth, edges, decisions, claim.claim_id, pver
            )
        return

    # R4: NEW_NARROWER scope (when no equal-scope match exists) -> REFINE_SCOPED
    # Multi-valued predicates skip R4 entirely: distinct values coexist via R7 ADD
    # rather than creating EXCEPTION_OF edges or hitting R4's trust gate.
    if broader_candidates and not equal_scope and spec.cardinality != "multi":
        # Prefer an equivalent-value broader candidate (when _r3_allowed holds) so a
        # narrower corroboration of one side of a broader DISPUTED cluster finds its
        # matching side instead of arbitrarily picking the other disputed value.
        equiv_broader = [
            f
            for f in broader_candidates
            if f.polarity == claim.polarity and _val_relation(f) == "EQUIVALENT" and _r3_allowed(f)
        ]
        if equiv_broader:
            c_base = sorted(
                equiv_broader,
                key=lambda f: (
                    0 if f.status in {FactStatus.ACTIVE, FactStatus.DISPUTED, FactStatus.SUSPECT} else 1,
                    -f.independent_support_trust(),
                    -f.scope_specificity,
                    f.valid_from,
                    f.fact_id,
                ),
            )[0]
        else:
            c_base = sorted(
                broader_candidates,
                key=lambda f: (
                    0 if f.status in {FactStatus.ACTIVE, FactStatus.DISPUTED, FactStatus.SUSPECT} else 1,
                    -f.independent_support_trust(),
                    -f.scope_specificity,
                    f.valid_from,
                    f.fact_id,
                ),
            )[0]
        # A narrower claim with the same polarity and an EQUIVALENT value corroborates
        # the base fact instead of creating a scoped exception (when _r3_allowed holds).
        if c_base.polarity == claim.polarity and _val_relation(c_base) == "EQUIVALENT" and _r3_allowed(c_base):
            independent = 0 if (is_echo or source_id == c_base.source_id) else 1
            c_base.evidence.append(
                {
                    "fact_id": c_base.fact_id,
                    "claim_id": claim.claim_id,
                    "relation": "CORROBORATES",
                    "independent": independent,
                    "trust": trust,
                    "source_id": source_id,
                }
            )
            _refresh_confidence(c_base)
            outcome = "CORROBORATE_ECHO" if is_echo else "CORROBORATE"
            _record_decision(
                decisions,
                claim.claim_id,
                [c_base.fact_id],
                outcome,
                "R4",
                round(trust - c_base.trust, 6),
                "SAME",
                "NEW_NARROWER",
                [c_base.fact_id],
                "Echo detected; logged without boost"
                if is_echo
                else f"Narrower-scope claim with equivalent value corroborates {c_base.fact_id}",
                pver,
            )
            if c_base.status == FactStatus.DISPUTED:
                disp_group = [
                    f
                    for f in partition_facts
                    if f.status == FactStatus.DISPUTED
                    and scope_relation(c_base.context, f.context) == "EQUAL"
                    and intervals_overlap(c_base.valid_from, c_base.valid_to, f.valid_from, f.valid_to)
                ]
                _apply_dispute_resolution_r10(
                    disp_group, resolutions, tau_auth, edges, decisions, claim.claim_id, pver
                )
            return
        delta = round(trust - c_base.independent_support_trust(), 6)
        # R4 trust gate: block untrusted/low-trust scoped exceptions while allowing
        # AUTHORITATIVE_USER (0.80) to add a non-destructive scoped exception over SoR (1.00).
        scoped_reject_threshold = max(tau, 0.25)
        if delta <= -scoped_reject_threshold:
            rej = _make_fact(
                claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
                FactStatus.REJECTED, f"rejected_scoped_by:{c_base.fact_id}",
            )
            partition_facts.append(rej)
            c_base.evidence.append(
                {
                    "fact_id": c_base.fact_id,
                    "claim_id": claim.claim_id,
                    "relation": "CONTRADICTS",
                    "independent": 1,
                    "trust": trust,
                    "source_id": source_id,
                }
            )
            edges.append(
                {
                    "from_id": rej.fact_id,
                    "to_id": c_base.fact_id,
                    "type": "CONTRADICTS",
                    "meta": {"rule": "R4_TRUST_GATE"},
                }
            )
            _record_decision(
                decisions,
                claim.claim_id,
                [c_base.fact_id],
                "REJECT",
                "R4",
                delta,
                "OVERLAP",
                "NEW_NARROWER",
                [rej.fact_id],
                f"Scoped exception rejected: trust delta {delta} <= -{scoped_reject_threshold}",
                pver,
            )
            return

        exc = _make_fact(
            claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
            FactStatus.HISTORICAL if claim.valid_to is not None else FactStatus.ACTIVE,
            f"exception_of:{c_base.fact_id}",
        )
        partition_facts.append(exc)
        edges.append(
            {
                "from_id": exc.fact_id,
                "to_id": c_base.fact_id,
                "type": "EXCEPTION_OF",
                "meta": {"context": claim.context},
            }
        )
        _record_decision(
            decisions,
            claim.claim_id,
            [c_base.fact_id],
            "REFINE_SCOPED",
            "R4",
            delta,
            "OVERLAP",
            "NEW_NARROWER",
            [exc.fact_id],
            f"Added scoped exception for {claim.context} preserving base fact {c_base.fact_id}",
            pver,
        )
        return

    # R5: NEW_BROADER scope vs narrower candidates (when no equal-scope candidates exist)
    if narrower_candidates and not equal_scope:
        broader = _make_fact(
            claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
            FactStatus.HISTORICAL if claim.valid_to is not None else FactStatus.ACTIVE,
            "broader_scope_with_narrower_overrides",
        )
        partition_facts.append(broader)
        _record_decision(
            decisions,
            claim.claim_id,
            [f.fact_id for f in narrower_candidates],
            "ADD",
            "R5",
            None,
            "OVERLAP",
            "NEW_BROADER",
            [broader.fact_id],
            "Added broader-scope fact; existing narrower facts retain retrieval specificity",
            pver,
        )
        return

    # R6: EQUAL scope, REFINEMENT of candidate (e.g. 3.12 -> 3.12.4)
    refine_matches = [
        f
        for f in equal_scope
        if f.polarity == claim.polarity and _val_relation(f) == "REFINEMENT"
    ]
    if refine_matches:
        target = sorted(
            refine_matches,
            key=lambda f: (-f.independent_support_trust(), f.valid_from, f.fact_id),
        )[0]
        delta = round(trust - target.independent_support_trust(), 6)
        if delta >= 0:
            if target.valid_from < claim.valid_from:
                target.status = FactStatus.HISTORICAL
                target.valid_to = claim.valid_from
            else:
                target.status = FactStatus.RETRACTED
            target.expired_at = recorded_at
            target.status_reason = f"modified_by:{claim.claim_id}"
            new_fact = _make_fact(
                claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
                FactStatus.HISTORICAL if claim.valid_to is not None else FactStatus.ACTIVE,
                f"modifies:{target.fact_id}",
            )
            partition_facts.append(new_fact)
            edges.append(
                {
                    "from_id": new_fact.fact_id,
                    "to_id": target.fact_id,
                    "type": "MODIFIES",
                    "meta": {"from_value": target.value, "to_value": claim.value},
                }
            )
            _record_decision(
                decisions,
                claim.claim_id,
                [target.fact_id],
                "MODIFY",
                "R6",
                delta,
                "FORWARD",
                "EQUAL",
                [target.fact_id, new_fact.fact_id],
                f"Refined {target.value} -> {claim.value} without breaking compatible dependencies",
                pver,
            )
        else:
            target.evidence.append(
                {
                    "fact_id": target.fact_id,
                    "claim_id": claim.claim_id,
                    "relation": "DETAIL",
                    "independent": 0 if is_echo else 1,
                    "trust": trust,
                    "source_id": source_id,
                }
            )
            _record_decision(
                decisions,
                claim.claim_id,
                [target.fact_id],
                "CORROBORATE",
                "R6_DETAIL",
                delta,
                "SAME",
                "EQUAL",
                [target.fact_id],
                "Lower-trust refinement attached as DETAIL without replacing target",
                pver,
            )
        return

    # R7 vs R9: Multi-valued predicate
    if spec.cardinality == "multi":
        def _strip_verb_prefix(v: str) -> str:
            return re.sub(r"^(?:uses?|has|have|supports?|runs?|uses\s+the)\s+", "", v.strip().lower())

        claim_vn = normalize_value(claim.value, spec.value_type)
        claim_vn_stripped = _strip_verb_prefix(claim_vn)
        polarity_flips = [
            f
            for f in equal_scope
            if f.polarity != claim.polarity
            and (
                f.value_norm == claim_vn
                or _strip_verb_prefix(f.value_norm) == claim_vn_stripped
            )
        ]
        if not polarity_flips:
            fact = _make_fact(
                claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
                FactStatus.HISTORICAL if claim.valid_to is not None else FactStatus.ACTIVE,
                "multi_valued_add",
            )
            partition_facts.append(fact)
            _record_decision(
                decisions,
                claim.claim_id,
                [f.fact_id for f in equal_scope],
                "ADD",
                "R7",
                None,
                "OVERLAP",
                "EQUAL",
                [fact.fact_id],
                "Multi-valued predicate with distinct value; coexists without conflict",
                pver,
            )
            return
        conflict_pool = polarity_flips
        rule_prefix = "R9"
    else:
        # Single-valued R8 conflict pool:
        # - Two negated claims (polarity=False) do NOT conflict.
        # - A negated claim and a positive claim with different values do NOT conflict.
        # - Exclude HISTORICAL same-value/same-polarity facts that R3 intentionally skipped
        #   (when _r3_allowed(f) is False) so an open-ended claim does not mutate/dispute/reject
        #   against a closed historical fact.
        conflict_pool = [
            f
            for f in equal_scope
            if (
                (f.polarity and claim.polarity)
                or (f.polarity != claim.polarity and _val_relation(f) == "EQUIVALENT")
                or (
                    not f.polarity
                    and claim.polarity
                    and f.value_norm in {"yes", "true", "1", "enabled", "active"}
                )
            )
            and not (
                f.status == FactStatus.HISTORICAL
                and f.polarity == claim.polarity
                and _val_relation(f) == "EQUIVALENT"
                and not _r3_allowed(f)
            )
        ]
        rule_prefix = "R8"

    if not conflict_pool:
        fact = _make_fact(
            claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
            FactStatus.HISTORICAL if claim.valid_to is not None else FactStatus.ACTIVE,
            "add_non_conflicting",
        )
        partition_facts.append(fact)
        _record_decision(
            decisions,
            claim.claim_id,
            [f.fact_id for f in non_disjoint],
            "ADD",
            "R8",
            None,
            "OVERLAP",
            "PARTIAL_OVERLAP",
            [fact.fact_id],
            "No direct equal-scope conflict",
            pver,
        )
        return

    # R8 / R9: Equal scope, EXCLUSIVE value (or polarity flip)
    # Prefer ACTIVE/DISPUTED/SUSPECT over already-HISTORICAL
    c_star = sorted(
        conflict_pool,
        key=lambda f: (
            0 if f.status in {FactStatus.ACTIVE, FactStatus.DISPUTED, FactStatus.SUSPECT} else 1,
            -f.independent_support_trust(),
            -f.valid_from.timestamp(),
            f.fact_id,
        ),
    )[0]
    delta = round(trust - c_star.independent_support_trust(), 6)
    t_rel = temporal_relation(
        claim.valid_from, claim.valid_from_explicit, c_star.valid_from, c_star.valid_from_inferred, eps_h
    )
    is_correction = claim.event_type == EventType.CORRECTION
    is_state = claim.event_type == EventType.STATE
    diff_sec = abs((claim.valid_from - c_star.valid_from).total_seconds())
    distinct_independent = source_id != c_star.source_id or agent_id != c_star.agent_id
    if (
        is_state
        and diff_sec <= eps_h * 3600.0
        and delta == 0
        and distinct_independent
        and c_star.status in {FactStatus.ACTIVE, FactStatus.DISPUTED, FactStatus.SUSPECT}
    ):
        t_rel = "SAME"

    # Decide branch per PRD §7.4 R8
    if is_correction:
        if delta > 0 or (delta == 0 and source_id == c_star.source_id):
            branch = "REPLACE_CORRECTION"
        elif -tau < delta <= 0:
            branch = "DISPUTE"
        else:
            branch = "REJECT"
    elif t_rel == "FORWARD":
        if delta >= 0:
            branch = "REPLACE_UPDATE"
        elif -tau < delta < 0:
            branch = "DISPUTE"
        else:
            branch = "REJECT"
    elif t_rel == "BACKDATED" and not is_correction:
        newer_active = [
            f
            for f in conflict_pool
            if f.status == FactStatus.ACTIVE and f.valid_from > claim.valid_from
        ]
        if newer_active:
            min_newer_vf = min(f.valid_from for f in newer_active)
            effective_vt = (
                claim.valid_to
                if (claim.valid_to is not None and claim.valid_to <= min_newer_vf)
                else min_newer_vf
            )
            backdated_fact = _make_fact(
                claim,
                entity_id,
                spec,
                trust,
                source_id,
                agent_id,
                recorded_at,
                FactStatus.HISTORICAL,
                f"backdated_before:{c_star.fact_id}",
                valid_to=effective_vt,
            )
            partition_facts.append(backdated_fact)
            _record_decision(
                decisions,
                claim.claim_id,
                [f.fact_id for f in newer_active],
                "ADD_HISTORICAL",
                rule_prefix,
                delta,
                t_rel,
                "EQUAL",
                [backdated_fact.fact_id],
                f"Backdated claim stored as HISTORICAL ending at {min_newer_vf.isoformat()} preserving newer ACTIVE fact",
                pver,
            )
            return
        if delta >= tau:
            branch = "REPLACE_CORRECTION"
        elif abs(delta) < tau:
            branch = "DISPUTE"
        else:
            branch = "REJECT"
    else:  # SAME, not CORRECTION
        if delta >= tau:
            branch = "REPLACE_CORRECTION"
        elif abs(delta) < tau:
            branch = "DISPUTE"
        else:
            branch = "REJECT"

    # Check if an explicit RESOLUTION event overrides this conflict pair
    forced_res: ResolutionPayload | None = None
    for res in resolutions:
        if res.winner_claim_id == claim.claim_id and any(f.fact_id in res.loser_claim_ids for f in conflict_pool):
            branch = "REPLACE_CORRECTION"
            forced_res = res
        elif res.winner_claim_id in {f.fact_id for f in conflict_pool} and claim.claim_id in res.loser_claim_ids:
            branch = "RESOLUTION_LOSE"
            forced_res = res

    if branch == "RESOLUTION_LOSE" and forced_res is not None:
        winner_f = next(f for f in conflict_pool if f.fact_id == forced_res.winner_claim_id)
        lost_f = _make_fact(
            claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
            FactStatus.RETRACTED, f"lost_resolution:{forced_res.resolution_id}",
        )
        lost_f.expired_at = forced_res.resolved_at
        partition_facts.append(lost_f)
        edges.append(
            {
                "from_id": winner_f.fact_id,
                "to_id": lost_f.fact_id,
                "type": "SUPERSEDES",
                "meta": {"resolution_id": forced_res.resolution_id, "reason": forced_res.reason},
            }
        )
        _record_decision(
            decisions,
            claim.claim_id,
            [winner_f.fact_id],
            "DISPUTE_RESOLVED",
            "R10_RESOLUTION",
            delta,
            t_rel,
            "EQUAL",
            [winner_f.fact_id, lost_f.fact_id],
            f"Resolved by {forced_res.resolver}: {forced_res.reason}",
            pver,
        )
        return

    if branch == "REJECT":
        rej = _make_fact(
            claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
            FactStatus.REJECTED, f"rejected_by:{c_star.fact_id}",
        )
        partition_facts.append(rej)
        c_star.evidence.append(
            {
                "fact_id": c_star.fact_id,
                "claim_id": claim.claim_id,
                "relation": "CONTRADICTS",
                "independent": 1,
                "trust": trust,
                "source_id": source_id,
            }
        )
        edges.append(
            {
                "from_id": rej.fact_id,
                "to_id": c_star.fact_id,
                "type": "CONTRADICTS",
                "meta": {"rule": rule_prefix, "trust_delta": delta},
            }
        )
        _record_decision(
            decisions,
            claim.claim_id,
            [c_star.fact_id],
            "REJECT",
            rule_prefix,
            delta,
            t_rel,
            "EQUAL",
            [rej.fact_id],
            f"Rejected: trust delta {delta} <= -{tau} against {c_star.fact_id}",
            pver,
        )
        return

    if branch == "DISPUTE":
        new_fact = _make_fact(
            claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
            FactStatus.DISPUTED, "disputed_conflict",
        )
        partition_facts.append(new_fact)
        affected = [new_fact.fact_id]
        # Treat DISPUTED group as a unit
        targets = [
            f
            for f in conflict_pool
            if f.status in {FactStatus.ACTIVE, FactStatus.DISPUTED, FactStatus.SUSPECT}
        ] or [c_star]
        for old_f in targets:
            old_f.status = FactStatus.DISPUTED
            old_f.status_reason = f"disputed_with:{new_fact.fact_id}"
            old_f.evidence.append(
                {
                    "fact_id": old_f.fact_id,
                    "claim_id": new_fact.fact_id,
                    "relation": "CONTRADICTS",
                    "independent": 1,
                    "trust": trust,
                    "source_id": source_id,
                }
            )
            new_fact.evidence.append(
                {
                    "fact_id": new_fact.fact_id,
                    "claim_id": old_f.fact_id,
                    "relation": "CONTRADICTS",
                    "independent": 1,
                    "trust": old_f.trust,
                    "source_id": old_f.source_id,
                }
            )
            edges.append(
                {
                    "from_id": new_fact.fact_id,
                    "to_id": old_f.fact_id,
                    "type": "CONTRADICTS",
                    "meta": {"rule": rule_prefix, "trust_delta": delta},
                }
            )
            _refresh_confidence(old_f)
            affected.append(old_f.fact_id)
        _refresh_confidence(new_fact)
        _record_decision(
            decisions,
            claim.claim_id,
            [f.fact_id for f in targets],
            "DISPUTE",
            rule_prefix,
            delta,
            t_rel,
            "EQUAL",
            affected,
            f"Near-trust conflict (delta={delta}, |delta|<{tau}); marked DISPUTED",
            pver,
        )
        return

    # REPLACE_UPDATE or REPLACE_CORRECTION
    new_fact = _make_fact(
        claim, entity_id, spec, trust, source_id, agent_id, recorded_at,
        FactStatus.HISTORICAL if claim.valid_to is not None else FactStatus.ACTIVE,
        f"replaced_previous:{c_star.fact_id}",
    )
    partition_facts.append(new_fact)
    affected = [new_fact.fact_id]
    targets = [
        f
        for f in conflict_pool
        if f.status in {FactStatus.ACTIVE, FactStatus.DISPUTED, FactStatus.SUSPECT}
    ] or [c_star]
    for old_f in targets:
        if branch == "REPLACE_UPDATE":
            if old_f.valid_from < claim.valid_from:
                old_f.status = FactStatus.HISTORICAL
                old_f.valid_to = claim.valid_from
            else:
                old_f.status = FactStatus.RETRACTED
            old_f.expired_at = recorded_at
            old_f.status_reason = f"superseded_by:{new_fact.fact_id}"
        else:
            old_f.status = FactStatus.RETRACTED
            old_f.expired_at = recorded_at
            old_f.status_reason = f"corrected_by:{new_fact.fact_id}"
        edges.append(
            {
                "from_id": new_fact.fact_id,
                "to_id": old_f.fact_id,
                "type": "SUPERSEDES",
                "meta": {"rule": rule_prefix, "branch": branch, "trust_delta": delta},
            }
        )
        affected.append(old_f.fact_id)

    _record_decision(
        decisions,
        claim.claim_id,
        [f.fact_id for f in targets],
        branch,
        rule_prefix,
        delta,
        t_rel,
        "EQUAL",
        affected,
        f"{branch}: trust delta={delta}, temporal={t_rel}",
        pver,
    )


def reconcile_late_corroborations(
    partition_facts: list[DerivedFact],
    value_type: str,
) -> None:
    """Attach REJECTED claims whose value matches the final valid fact as LATE_CORROBORATION (PRD §7.7)."""
    rejected = [f for f in partition_facts if f.status == FactStatus.REJECTED]
    valid = [f for f in partition_facts if f.status in {FactStatus.ACTIVE, FactStatus.HISTORICAL}]
    for rej in rejected:
        for cand in valid:
            if (
                scope_relation(rej.context, cand.context) == "EQUAL"
                and rej.polarity == cand.polarity
                and intervals_overlap(rej.valid_from, rej.valid_to, cand.valid_from, cand.valid_to)
                and compare_values(rej.value, cand.value, value_type) == "EQUIVALENT"
            ):
                already = any(
                    ev["claim_id"] == rej.fact_id and ev["relation"] == "LATE_CORROBORATION"
                    for ev in cand.evidence
                )
                if not already:
                    cand.evidence.append(
                        {
                            "fact_id": cand.fact_id,
                            "claim_id": rej.fact_id,
                            "relation": "LATE_CORROBORATION",
                            "independent": 0,
                            "trust": rej.trust,
                            "source_id": rej.source_id,
                        }
                    )
                break
