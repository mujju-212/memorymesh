"""Deterministic event-sourced replay engine (PRD §4.1, §5.2, §7.3, §7.7, §8.2)."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from memorymesh.core.cascade import evaluate_dependencies
from memorymesh.core.config_loader import PolicyConfig
from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import (
    ClaimPayload,
    EpisodePayload,
    EventEnvelope,
    EventKind,
    ExtractionLabel,
    FactStatus,
    ResolutionPayload,
    RetractionPayload,
    TombstonePayload,
    VerdictPayload,
    iso_utc,
)
from memorymesh.core.hashing import sha256_hex
from memorymesh.core.normalize import normalize_value
from memorymesh.core.policy import (
    DerivedFact,
    apply_claim_to_partition,
    reconcile_late_corroborations,
)
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.core.store import MemoryStore
from memorymesh.core.trust import TrustEngine


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _quote_in_episode(quote: str, raw_text: str) -> bool:
    if not quote or not raw_text:
        return False
    return _normalize_whitespace(quote) in _normalize_whitespace(raw_text)


def replay_store(
    store: MemoryStore,
    cfg: PolicyConfig,
    known_at: datetime | str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Deterministically replay the immutable event log into derived state.

    When known_at is specified, only events with recorded_at <= known_at are replayed
    (and persist=False is recommended for non-destructive read-only bi-temporal queries).
    """
    events = store.get_events(known_at=known_at)
    trust_engine = TrustEngine(cfg)
    entity_resolver = EntityResolver(cfg.aliases)
    predicate_registry = PredicateRegistry(cfg.predicates)

    episodes: dict[str, EpisodePayload] = {}
    claims: list[tuple[ClaimPayload, EventEnvelope]] = []
    resolutions: list[ResolutionPayload] = []
    retracted_episodes: set[str] = set()
    retracted_claims: set[str] = set()
    retracted_agents: set[str] = set()
    tombstoned_episodes: set[str] = set()
    verdicts: dict[tuple[str, str], VerdictPayload] = {}

    for ev in events:
        if ev.kind == EventKind.EPISODE:
            ep = EpisodePayload.model_validate(ev.payload)
            episodes[ep.episode_id] = ep
        elif ev.kind == EventKind.CLAIM:
            cl = ClaimPayload.model_validate(ev.payload)
            claims.append((cl, ev))
        elif ev.kind == EventKind.RESOLUTION:
            resolutions.append(ResolutionPayload.model_validate(ev.payload))
        elif ev.kind == EventKind.RETRACTION:
            ret = RetractionPayload.model_validate(ev.payload)
            if ret.target_kind == "EPISODE":
                retracted_episodes.add(ret.target_id)
            elif ret.target_kind == "CLAIM":
                retracted_claims.add(ret.target_id)
            elif ret.target_kind == "AGENT":
                retracted_agents.add(ret.target_id)
        elif ev.kind == EventKind.TOMBSTONE:
            tomb = TombstonePayload.model_validate(ev.payload)
            tombstoned_episodes.add(tomb.episode_id)
        elif ev.kind == EventKind.VERDICT:
            v = VerdictPayload.model_validate(ev.payload)
            verdicts[(v.new_claim_id, v.candidate_claim_id)] = v

    review_queue: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    facts_by_id: dict[str, DerivedFact] = {}
    partitions: dict[tuple[str, str], list[DerivedFact]] = {}
    partition_types: dict[tuple[str, str], str] = {}

    # Pre-ladder gates + partition grouping
    for cl, ev in claims:
        ep = episodes.get(cl.episode_id)
        if ep is None:
            review_queue.append(
                {
                    "item_id": f"missing_ep:{cl.claim_id}",
                    "kind": "BROKEN_QUOTE",
                    "claim_id": cl.claim_id,
                    "detail": {"reason": "missing_episode", "episode_id": cl.episode_id},
                }
            )
            continue

        # Gate 1: Episode/Claim/Agent retracted or episode tombstoned -> skip claim
        if (
            cl.episode_id in retracted_episodes
            or cl.claim_id in retracted_claims
            or ep.agent_id in retracted_agents
            or ev.agent_id in retracted_agents
            or cl.episode_id in tombstoned_episodes
        ):
            continue

        # Gate 2: Quote verification
        if not _quote_in_episode(cl.quote, ep.raw_text):
            review_queue.append(
                {
                    "item_id": f"quote:{cl.claim_id}",
                    "kind": "BROKEN_QUOTE",
                    "claim_id": cl.claim_id,
                    "detail": {"quote": cl.quote, "episode_id": cl.episode_id},
                }
            )
            continue

        # Gate 3: AMBIGUOUS extraction -> review queue only
        if cl.extraction_label == ExtractionLabel.AMBIGUOUS:
            review_queue.append(
                {
                    "item_id": f"amb:{cl.claim_id}",
                    "kind": "AMBIGUOUS",
                    "claim_id": cl.claim_id,
                    "detail": {"subject": cl.subject, "predicate": cl.predicate, "value": cl.value},
                }
            )
            continue

        # Resolve entity & predicate
        ent_res = entity_resolver.resolve(cl.subject)
        if ent_res.ambiguous_candidates:
            review_queue.append(
                {
                    "item_id": f"amb_ent:{cl.claim_id}",
                    "kind": "NEW_ENTITY",
                    "claim_id": cl.claim_id,
                    "detail": {
                        "subject": cl.subject,
                        "ambiguous_candidates": list(ent_res.ambiguous_candidates),
                    },
                }
            )
        elif ent_res.is_new:
            review_queue.append(
                {
                    "item_id": f"new_ent:{cl.claim_id}",
                    "kind": "NEW_ENTITY",
                    "claim_id": cl.claim_id,
                    "detail": {"subject": cl.subject},
                }
            )

        spec = predicate_registry.resolve(cl.predicate)
        source_id = cl.source_id or ep.source_id
        source_class = cl.source_class or ep.source_class
        writer_agent = cl.agent_id or ep.agent_id

        trust_res = trust_engine.effective_trust(
            source_id=source_id,
            source_class=source_class,
            agent_id=writer_agent,
            role=ep.role,
        )

        # Gate 4: Quarantined source -> QUARANTINED fact, stop
        if trust_res.quarantined:
            from memorymesh.core.policy import _make_fact

            q_fact = _make_fact(
                cl,
                ent_res.entity_id,
                spec,
                trust_res.trust,
                source_id,
                writer_agent,
                ev.recorded_at,
                FactStatus.QUARANTINED,
                trust_res.quarantine_reason or "quarantined",
            )
            facts_by_id[q_fact.fact_id] = q_fact
            continue

        # Gate 5: Unmapped predicate -> multi-valued ADD + review_queue, stop
        if not spec.mapped:
            from memorymesh.core.policy import _make_fact, _record_decision

            u_fact = _make_fact(
                cl,
                ent_res.entity_id,
                spec,
                trust_res.trust,
                source_id,
                writer_agent,
                ev.recorded_at,
                FactStatus.HISTORICAL if cl.valid_to is not None else FactStatus.ACTIVE,
                "unmapped_predicate",
            )
            facts_by_id[u_fact.fact_id] = u_fact
            review_queue.append(
                {
                    "item_id": f"unmapped:{cl.claim_id}",
                    "kind": "UNMAPPED_PREDICATE",
                    "claim_id": cl.claim_id,
                    "detail": {"raw_predicate": cl.predicate, "mapped_to": spec.name},
                }
            )
            _record_decision(
                decisions,
                cl.claim_id,
                [],
                "ADD",
                "PRE_UNMAPPED",
                None,
                "NONE",
                "NONE",
                [u_fact.fact_id],
                f"Unmapped predicate {cl.predicate!r} stored without conflict logic",
                cfg.policy_version,
            )
            continue

        key = (ent_res.entity_id, spec.name)
        partitions.setdefault(key, [])
        partition_types[key] = spec.value_type
        # Store tuple temporarily for deterministic partition sorting
        partitions[key].append((cl, ev, ent_res.entity_id, spec, trust_res.trust, source_id, writer_agent))  # type: ignore[arg-type]

    _EVENT_TYPE_RANK = {"STATE": 0, "UPDATE": 1, "CORRECTION": 2}

    # Deterministic partitioned replay sorted by (valid_from, event_type_rank, claim_id)
    for key in sorted(partitions.keys()):
        raw_items = partitions[key]
        raw_items.sort(
            key=lambda item: (
                item[0].valid_from,  # type: ignore[index]
                _EVENT_TYPE_RANK.get(item[0].event_type.value, 0),  # type: ignore[index]
                item[0].claim_id,  # type: ignore[index]
            )
        )
        part_facts: list[DerivedFact] = []
        for cl, ev, ent_id, spec, eff_trust, src_id, w_agent in raw_items:  # type: ignore[misc]
            # Echo detection: only mark echo when a recently-recalled fact is the same belief,
            # i.e. it matches the claim's context (exact dict equality) and normalized value.
            is_echo = False
            if cl.evidence_basis.value == "FROM_MEMORY_RECALL":
                is_echo = True
            elif cl.evidence_basis.value not in {"OBSERVED", "USER_STATED"}:
                claim_value_norm = normalize_value(cl.value, spec.value_type)
                for cand in part_facts:
                    if cand.context != cl.context or cand.value_norm != claim_value_norm:
                        continue
                    if store.was_recently_recalled(w_agent, cand.fact_id, ev.recorded_at, cfg.echo_window_hours):
                        is_echo = True
                        break

            apply_claim_to_partition(
                claim=cl,
                entity_id=ent_id,
                spec=spec,
                trust=eff_trust,
                source_id=src_id,
                agent_id=w_agent,
                recorded_at=ev.recorded_at,
                is_echo=is_echo,
                partition_facts=part_facts,
                edges=edges,
                decisions=decisions,
                verdicts=verdicts,
                resolutions=resolutions,
                cfg=cfg,
            )

        reconcile_late_corroborations(part_facts, partition_types[key])
        for f in part_facts:
            facts_by_id[f.fact_id] = f

    # Post-replay topological dependency evaluation pass (PRD §8.2)
    evaluate_dependencies(facts_by_id, entity_resolver, predicate_registry, edges, review_queue)

    # Deduplicate edges deterministically
    unique_edges: dict[tuple[str, str, str], dict[str, Any]] = {}
    for e in edges:
        unique_edges[(e["from_id"], e["to_id"], e["type"])] = e
    final_edges = sorted(unique_edges.values(), key=lambda e: (e["from_id"], e["to_id"], e["type"]))
    review_queue.sort(key=lambda item: item["item_id"])
    decisions.sort(key=lambda d: d["decision_id"])

    if persist:
        _persist_derived_state(store, facts_by_id, final_edges, decisions, review_queue)

    return {
        "facts": facts_by_id,
        "edges": final_edges,
        "decisions": decisions,
        "review_queue": review_queue,
        "tombstoned_episodes": tombstoned_episodes,
    }


def _persist_derived_state(
    store: MemoryStore,
    facts_by_id: dict[str, DerivedFact],
    edges: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    review_queue: list[dict[str, Any]],
) -> None:
    # Persist atomically: derived tables are cleared and rewritten inside a single
    # transaction so readers never observe them half-written. The store write lock
    # serializes this against append_event on the shared connection.
    with store._write_lock:
        store.conn.execute("BEGIN IMMEDIATE")
        try:
            _persist_derived_state_locked(store, facts_by_id, edges, decisions, review_queue)
            store.conn.commit()
        except Exception:
            store.conn.rollback()
            raise


def _persist_derived_state_locked(
    store: MemoryStore,
    facts_by_id: dict[str, DerivedFact],
    edges: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    review_queue: list[dict[str, Any]],
) -> None:
    """Transaction body of _persist_derived_state; caller must hold an open transaction."""
    store._clear_derived_tables()
    cur = store.conn.cursor()

    for f in sorted(facts_by_id.values(), key=lambda x: (iso_utc(x.valid_from), x.fact_id)):
        cur.execute(
            """
            INSERT INTO facts(
              fact_id, entity_id, predicate, value, value_norm, polarity,
              context, scope_specificity, valid_from, valid_to, valid_from_inferred,
              recorded_at, expired_at, status, status_reason, episode_id,
              trust, extraction_score, confidence
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f.fact_id,
                f.entity_id,
                f.predicate,
                f.value,
                f.value_norm,
                1 if f.polarity else 0,
                json.dumps(f.context, sort_keys=True),
                f.scope_specificity,
                iso_utc(f.valid_from),
                iso_utc(f.valid_to) if f.valid_to is not None else None,
                1 if f.valid_from_inferred else 0,
                iso_utc(f.recorded_at),
                iso_utc(f.expired_at) if f.expired_at is not None else None,
                f.status.value,
                f.status_reason,
                f.episode_id,
                f.trust,
                f.extraction_score,
                f.confidence,
            ),
        )
        seen_ev: set[tuple[str, str, str]] = set()
        for ev in f.evidence:
            k = (ev["fact_id"], ev["claim_id"], ev["relation"])
            if k in seen_ev:
                continue
            seen_ev.add(k)
            cur.execute(
                """
                INSERT INTO fact_evidence(fact_id, claim_id, relation, independent, trust)
                VALUES (?, ?, ?, ?, ?)
                """,
                (ev["fact_id"], ev["claim_id"], ev["relation"], int(ev["independent"]), float(ev["trust"])),
            )

    for e in edges:
        cur.execute(
            "INSERT OR IGNORE INTO edges(from_id, to_id, type, meta) VALUES (?, ?, ?, ?)",
            (e["from_id"], e["to_id"], e["type"], json.dumps(e.get("meta", {}), sort_keys=True)),
        )

    for d in decisions:
        cur.execute(
            """
            INSERT OR IGNORE INTO decisions(
              decision_id, claim_id, candidate_ids, outcome, rule_id,
              trust_delta, temporal_relation, scope_relation, affected_ids,
              rationale, policy_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                d["decision_id"],
                d["claim_id"],
                json.dumps(d["candidate_ids"]),
                d["outcome"],
                d["rule_id"],
                d["trust_delta"],
                d["temporal_relation"],
                d["scope_relation"],
                json.dumps(d["affected_ids"]),
                d["rationale"],
                d["policy_version"],
            ),
        )

    for item in review_queue:
        cur.execute(
            "INSERT OR IGNORE INTO review_queue(item_id, kind, claim_id, detail) VALUES (?, ?, ?, ?)",
            (item["item_id"], item["kind"], item["claim_id"], json.dumps(item["detail"], sort_keys=True)),
        )


def state_hash_from_replay(replayed: dict[str, Any]) -> str:
    """Compute canonical hash directly from an in-memory replay result."""
    facts_list = sorted(
        (
            {
                "fact_id": f.fact_id,
                "entity_id": f.entity_id,
                "predicate": f.predicate,
                "value": f.value,
                "value_norm": f.value_norm,
                "polarity": f.polarity,
                "context": f.context,
                "valid_from": iso_utc(f.valid_from),
                "valid_to": iso_utc(f.valid_to) if f.valid_to else None,
                "status": f.status.value,
                "status_reason": f.status_reason,
                "confidence": f.confidence,
            }
            for f in replayed["facts"].values()
        ),
        key=lambda d: (d["valid_from"], d["fact_id"]),
    )
    return sha256_hex(
        {
            "facts": facts_list,
            "edges": replayed["edges"],
            "decisions": replayed["decisions"],
            "review_queue": replayed["review_queue"],
        }
    )
