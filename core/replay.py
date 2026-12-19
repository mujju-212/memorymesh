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
    SourceClass,
    TombstonePayload,
    VerdictPayload,
    ensure_utc,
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
from memorymesh.scope import parse_subject


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split())


def _quote_in_episode(quote: str, raw_text: str) -> bool:
    if not quote or not raw_text:
        return False
    return _normalize_whitespace(quote) in _normalize_whitespace(raw_text)


def _build_fts_rows(
    facts_by_id: dict[str, DerivedFact],
    quotes_by_claim_id: dict[str, str],
    tombstoned_episodes: set[str],
    cfg: PolicyConfig,
    predicate_registry: PredicateRegistry,
) -> list[tuple[str, str]]:
    entities_cfg = cfg.aliases.get("entities", {}) or {}
    rows: list[tuple[str, str]] = []
    for f in sorted(facts_by_id.values(), key=lambda x: x.fact_id):
        if f.status in {FactStatus.QUARANTINED, FactStatus.RETRACTED} or f.episode_id in tombstoned_episodes:
            continue
        ent_meta = entities_cfg.get(f.entity_id, {}) or {}
        if not ent_meta:
            parsed_ent = parse_subject(f.entity_id)
            if parsed_ent is not None and parsed_ent.local:
                ent_meta = entities_cfg.get(parsed_ent.local, {}) or {}
        ent_aliases = [str(a) for a in (ent_meta.get("aliases") or [])]
        spec = predicate_registry.get(f.predicate)
        pred_aliases = list(spec.aliases)
        ctx_parts = [f"{k} {v}" for k, v in sorted(f.context.items())]
        quote = quotes_by_claim_id.get(f.fact_id, "")
        parts = [f.entity_id, *ent_aliases, f.predicate, *pred_aliases, f.value, *ctx_parts, quote]
        text = " ".join(p for p in parts if p)
        rows.append((f.fact_id, text))
    return rows


def _run_gates_and_partitions(
    store: MemoryStore,
    cfg: PolicyConfig,
    claims: list[tuple[ClaimPayload, EventEnvelope]],
    episodes: dict[str, EpisodePayload],
    resolutions: list[ResolutionPayload],
    retracted_episodes: set[str],
    retracted_claims: set[str],
    retracted_agents: set[str],
    tombstoned_episodes: set[str],
    verdicts: dict[tuple[str, str], VerdictPayload],
    trust_engine: TrustEngine,
    entity_resolver: EntityResolver,
    predicate_registry: PredicateRegistry,
) -> tuple[
    dict[str, DerivedFact],
    list[dict[str, Any]],
    list[dict[str, Any]],
    list[dict[str, Any]],
    dict[str, str],
]:
    review_queue: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    decisions: list[dict[str, Any]] = []
    facts_by_id: dict[str, DerivedFact] = {}
    partitions: dict[tuple[str, str], list[Any]] = {}
    partition_types: dict[tuple[str, str], str] = {}
    quotes_by_claim_id: dict[str, str] = {}

    needed_hashes: list[str] = []
    for cl, _ in claims:
        ep = episodes.get(cl.episode_id)
        if ep is not None and ep.raw_text is None and ep.content_sha256:
            needed_hashes.append(ep.content_sha256)
        if cl.quote is None and cl.quote_sha256:
            needed_hashes.append(cl.quote_sha256)
        if cl.value is None and cl.value_sha256:
            needed_hashes.append(cl.value_sha256)
        if not cl.context and cl.context_sha256:
            needed_hashes.append(cl.context_sha256)
    blob_cache = store.get_blobs_by_hashes(needed_hashes) if hasattr(store, "get_blobs_by_hashes") else {}

    for cl, ev in claims:
        ep = episodes.get(cl.episode_id)

        # Gate 1: Episode/Claim/Agent retracted or episode tombstoned -> skip claim
        # Runs BEFORE quote verification so tombstoned episodes with deleted blobs
        # are cleanly skipped without creating BROKEN_QUOTE review items.
        is_retracted = (
            cl.episode_id in retracted_episodes
            or cl.claim_id in retracted_claims
            or ev.agent_id in retracted_agents
            or (ep is not None and ep.agent_id in retracted_agents)
        )
        if cl.episode_id in tombstoned_episodes:
            continue
        if not cl.context and cl.context_sha256:
            raw_ctx = blob_cache.get(cl.context_sha256)
            if raw_ctx is not None:
                try:
                    parsed_ctx = json.loads(raw_ctx)
                    if isinstance(parsed_ctx, dict):
                        cl = cl.model_copy(update={"context": parsed_ctx})
                except Exception:
                    pass
        if cl.value is None:
            resolved_val = blob_cache.get(cl.value_sha256) if cl.value_sha256 else None
            if resolved_val is None and not is_retracted:
                review_queue.append(
                    {
                        "item_id": f"value:{cl.claim_id}",
                        "kind": "BROKEN_QUOTE",
                        "claim_id": cl.claim_id,
                        "detail": {
                            "value_sha256": cl.value_sha256,
                            "episode_id": cl.episode_id,
                        },
                    }
                )
                continue
            cl = cl.model_copy(update={"value": resolved_val if resolved_val is not None else "[REDACTED BY TOMBSTONE]"})
        if is_retracted:
            from memorymesh.core.policy import _make_fact

            ent_res_r = entity_resolver.resolve(cl.subject)
            spec_r = predicate_registry.resolve(cl.predicate)
            src_id_r = cl.source_id or (ep.source_id if ep is not None else "unknown")
            writer_r = cl.agent_id or (ep.agent_id if ep is not None else ev.agent_id)
            r_fact = _make_fact(
                cl,
                ent_res_r.entity_id,
                spec_r,
                0.0,
                src_id_r,
                writer_r,
                ev.recorded_at,
                FactStatus.RETRACTED,
                "retracted",
            )
            facts_by_id[r_fact.fact_id] = r_fact
            continue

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

        # Gate 2: Quote verification (resolve inline text or blobs table)
        ep_raw_text = (
            ep.raw_text
            if ep.raw_text is not None
            else (blob_cache.get(ep.content_sha256) if ep.content_sha256 else None)
        )
        cl_quote = (
            cl.quote
            if cl.quote is not None
            else (blob_cache.get(cl.quote_sha256) if cl.quote_sha256 else None)
        )
        if ep_raw_text is None or cl_quote is None or not _quote_in_episode(cl_quote, ep_raw_text):
            review_queue.append(
                {
                    "item_id": f"quote:{cl.claim_id}",
                    "kind": "BROKEN_QUOTE",
                    "claim_id": cl.claim_id,
                    "detail": {
                        "quote": cl_quote,
                        "quote_sha256": cl.quote_sha256,
                        "episode_id": cl.episode_id,
                    },
                }
            )
            continue

        quotes_by_claim_id[cl.claim_id] = cl_quote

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
        writer_agent = cl.agent_id or ep.agent_id
        ent_res = entity_resolver.resolve(cl.subject)
        source_id = cl.source_id or ep.source_id
        source_class = cl.source_class or ep.source_class
        is_scoped_entity = cl.subject.strip().lower().startswith(
            ("project:", "workspace:", "code:", "doc:", "config:", "pkg:")
        )
        if writer_agent != "scanner@memorymesh":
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
            elif ent_res.is_new and not is_scoped_entity and source_class in {
                SourceClass.EXTERNAL_UNTRUSTED,
                SourceClass.UNVERIFIED_CHAT,
            }:
                review_queue.append(
                    {
                        "item_id": f"new_ent:{cl.claim_id}",
                        "kind": "NEW_ENTITY",
                        "claim_id": cl.claim_id,
                        "detail": {"subject": cl.subject},
                    }
                )

        spec = predicate_registry.resolve(cl.predicate)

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

        # Gate 5: Unmapped predicate -> log for schema review (flagged as strict/non-strict in detail)
        if not spec.mapped:
            review_queue.append(
                {
                    "item_id": f"unmapped:{cl.claim_id}",
                    "kind": "UNMAPPED_PREDICATE",
                    "claim_id": cl.claim_id,
                    "detail": {
                        "raw_predicate": cl.predicate,
                        "mapped_to": spec.name,
                        "inferred_type": spec.value_type,
                        "strict": bool(cfg.strict_predicates),
                    },
                }
            )

        key = (ent_res.entity_id, spec.name)
        partitions.setdefault(key, [])
        partition_types[key] = spec.value_type
        partitions[key].append((cl, ev, ent_res.entity_id, spec, trust_res.trust, source_id, writer_agent))

    _EVENT_TYPE_RANK = {"STATE": 0, "UPDATE": 1, "CORRECTION": 2}

    # Deterministic partitioned replay sorted by (valid_from, event_type_rank, claim_id)
    for key in sorted(partitions.keys()):
        raw_items = partitions[key]
        raw_items.sort(
            key=lambda item: (
                item[0].valid_from,
                _EVENT_TYPE_RANK.get(item[0].event_type.value, 0),
                item[4],  # eff_trust ascending: lower-trust claims replay before higher-trust at identical valid_from
                item[0].claim_id,
            )
        )
        part_facts: list[DerivedFact] = []
        for cl, ev, ent_id, spec, eff_trust, src_id, w_agent in raw_items:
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

    return facts_by_id, edges, decisions, review_queue, quotes_by_claim_id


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

    facts_by_id, edges, decisions, review_queue, quotes_by_claim_id = _run_gates_and_partitions(
        store=store,
        cfg=cfg,
        claims=claims,
        episodes=episodes,
        resolutions=resolutions,
        retracted_episodes=retracted_episodes,
        retracted_claims=retracted_claims,
        retracted_agents=retracted_agents,
        tombstoned_episodes=tombstoned_episodes,
        verdicts=verdicts,
        trust_engine=trust_engine,
        entity_resolver=entity_resolver,
        predicate_registry=predicate_registry,
    )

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
        fts_rows = _build_fts_rows(facts_by_id, quotes_by_claim_id, tombstoned_episodes, cfg, predicate_registry)
        cp_rows: list[tuple[str, str, str]] = []
        max_claim_seq = 0
        for cl, ev in claims:
            if ev.seq is not None and ev.seq > max_claim_seq:
                max_claim_seq = ev.seq
            ent_id = entity_resolver.resolve(cl.subject).entity_id
            pred_name = predicate_registry.resolve(cl.predicate).name
            pk_str = f"{ent_id}\x00{pred_name}"
            dep_list = [
                [
                    entity_resolver.resolve(cond.entity).entity_id,
                    predicate_registry.resolve(cond.predicate).name,
                ]
                for cond in cl.depends_on
            ]
            cp_rows.append((cl.claim_id, pk_str, json.dumps(dep_list)))
        _persist_derived_state(
            store,
            facts_by_id,
            final_edges,
            decisions,
            review_queue,
            fts_rows=fts_rows,
            config_hash=cfg.policy_version,
            claim_partition_rows=cp_rows,
            indexed_claim_seq=max_claim_seq,
        )

    return {
        "facts": facts_by_id,
        "edges": final_edges,
        "decisions": decisions,
        "review_queue": review_queue,
        "tombstoned_episodes": tombstoned_episodes,
    }


def _fact_row_to_readonly_derived(row: dict[str, Any]) -> DerivedFact:
    return DerivedFact(
        fact_id=row["fact_id"],
        entity_id=row["entity_id"],
        predicate=row["predicate"],
        value=row["value"],
        value_norm=row["value_norm"],
        polarity=bool(row["polarity"]),
        context=dict(row["context"]),
        scope_specificity=int(row["scope_specificity"]),
        valid_from=ensure_utc(row["valid_from"]),
        valid_to=ensure_utc(row["valid_to"]) if row["valid_to"] else None,
        valid_from_inferred=bool(row["valid_from_inferred"]),
        recorded_at=ensure_utc(row["recorded_at"]),
        expired_at=ensure_utc(row["expired_at"]) if row["expired_at"] else None,
        status=FactStatus(row["status"]),
        status_reason=row["status_reason"] or "",
        episode_id=row["episode_id"],
        source_id="",
        agent_id="",
        trust=float(row["trust"]),
        extraction_label=ExtractionLabel.EXTRACTED,
        extraction_score=float(row["extraction_score"]),
        confidence=float(row["confidence"]),
        depends_on=[],
        evidence=[],
    )


def replay_incremental(
    store: MemoryStore,
    cfg: PolicyConfig,
    touched_partitions: set[tuple[str, str]],
) -> dict[str, Any]:
    """Incrementally replay only touched partitions and their transitive dependents."""
    with store._write_lock:
        stored_hash = store.get_config_hash()
        if stored_hash != cfg.policy_version:
            return replay_store(store, cfg, persist=True)

        if not touched_partitions:
            return {
                "facts": {},
                "edges": [],
                "decisions": [],
                "review_queue": [],
                "tombstoned_episodes": set(),
            }

        trust_engine = TrustEngine(cfg)
        entity_resolver = EntityResolver(cfg.aliases)
        predicate_registry = PredicateRegistry(cfg.predicates)

        # Fast path: only query meta events if any exist in the log
        resolutions: list[ResolutionPayload] = []
        retracted_episodes: set[str] = set()
        retracted_claims: set[str] = set()
        retracted_agents: set[str] = set()
        tombstoned_episodes: set[str] = set()
        verdicts: dict[tuple[str, str], VerdictPayload] = {}

        if store.conn.execute(
            "SELECT 1 FROM events WHERE kind IN ('RESOLUTION', 'RETRACTION', 'TOMBSTONE', 'VERDICT') LIMIT 1"
        ).fetchone():
            meta_events = store.get_events(
                kinds=[EventKind.RESOLUTION, EventKind.RETRACTION, EventKind.TOMBSTONE, EventKind.VERDICT]
            )
            for ev in meta_events:
                if ev.kind == EventKind.RESOLUTION:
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

        last_seq = store.get_indexed_claim_seq()
        unindexed_rows = store.conn.execute(
            "SELECT event_id, payload, seq FROM events WHERE kind = ? AND seq > ?",
            (EventKind.CLAIM.value, last_seq),
        ).fetchall()
        max_claim_seq = last_seq
        new_cp_rows: list[tuple[str, str, str]] = []
        for r in unindexed_rows:
            if int(r["seq"]) > max_claim_seq:
                max_claim_seq = int(r["seq"])
            p = json.loads(r["payload"])
            cid = r["event_id"]
            ent_id = entity_resolver.resolve(str(p.get("subject", ""))).entity_id
            pred_name = predicate_registry.resolve(str(p.get("predicate", ""))).name
            pk_str = f"{ent_id}\x00{pred_name}"
            dep_list = [
                [
                    entity_resolver.resolve(str(cond.get("entity", ""))).entity_id,
                    predicate_registry.resolve(str(cond.get("predicate", ""))).name,
                ]
                for cond in (p.get("depends_on") or [])
            ]
            new_cp_rows.append((cid, pk_str, json.dumps(dep_list)))

        # Transitive closure of dependent partitions via DEPENDS_ON edges and claim_partitions.dep_partitions
        dep_edges = store.list_edges(edge_type="DEPENDS_ON") if store.conn.execute("SELECT 1 FROM edges WHERE type = 'DEPENDS_ON' LIMIT 1").fetchone() else []
        fact_partition_map: dict[str, tuple[str, str]] = {}
        if dep_edges:
            fact_partition_map = {
                r["fact_id"]: (r["entity_id"], r["predicate"])
                for r in store.list_facts()
            }

        claim_dep_partitions: dict[str, tuple[tuple[str, str], set[tuple[str, str]]]] = {}
        if store.conn.execute("SELECT 1 FROM claim_partitions WHERE dep_partitions != '[]' LIMIT 1").fetchone():
            for r in store.conn.execute(
                "SELECT claim_id, partition_key, dep_partitions FROM claim_partitions WHERE dep_partitions != '[]'"
            ).fetchall():
                ent_s, pred_s = str(r["partition_key"]).split("\x00", 1)
                deps = {(d[0], d[1]) for d in json.loads(r["dep_partitions"])}
                claim_dep_partitions[r["claim_id"]] = ((ent_s, pred_s), deps)
        for cid, pk_str, dep_json in new_cp_rows:
            if dep_json != "[]":
                ent_s, pred_s = pk_str.split("\x00", 1)
                deps = {(d[0], d[1]) for d in json.loads(dep_json)}
                claim_dep_partitions[cid] = ((ent_s, pred_s), deps)

        affected_partitions: set[tuple[str, str]] = set(touched_partitions)
        if dep_edges or claim_dep_partitions:
            changed = True
            while changed:
                changed = False
                for e in dep_edges:
                    to_pk = fact_partition_map.get(e["to_id"])
                    from_pk = fact_partition_map.get(e["from_id"])
                    if to_pk in affected_partitions and from_pk is not None and from_pk not in affected_partitions:
                        affected_partitions.add(from_pk)
                        changed = True
                for cid, (cpk, dep_pks) in claim_dep_partitions.items():
                    if dep_pks & affected_partitions and cpk not in affected_partitions:
                        affected_partitions.add(cpk)
                        changed = True

        affected_pk_strs = [f"{ent}\x00{pred}" for ent, pred in sorted(affected_partitions)]
        partition_claim_ids: dict[tuple[str, str], set[str]] = {}
        existing_partition_cids: set[str] = set()
        affected_claim_ids: list[str] = []
        if affected_pk_strs:
            ph = ",".join("?" for _ in affected_pk_strs)
            for r in store.conn.execute(
                f"SELECT claim_id, partition_key FROM claim_partitions WHERE partition_key IN ({ph})",
                affected_pk_strs,
            ).fetchall():
                ent_s, pred_s = str(r["partition_key"]).split("\x00", 1)
                partition_claim_ids.setdefault((ent_s, pred_s), set()).add(r["claim_id"])
                existing_partition_cids.add(r["claim_id"])
                affected_claim_ids.append(r["claim_id"])
        for cid, pk_str, _ in new_cp_rows:
            ent_s, pred_s = pk_str.split("\x00", 1)
            if (ent_s, pred_s) in affected_partitions:
                partition_claim_ids.setdefault((ent_s, pred_s), set()).add(cid)
                affected_claim_ids.append(cid)

        # Fetch affected CLAIMs and their EPISODEs in one SQL query
        affected_claims: list[tuple[ClaimPayload, EventEnvelope]] = []
        episodes: dict[str, EpisodePayload] = {}
        if affected_claim_ids:
            claim_evs = store.get_events_by_ids(affected_claim_ids)
            needed_ep_ids: list[str] = []
            for ev in claim_evs.values():
                if ev.kind == EventKind.CLAIM:
                    cl = ClaimPayload.model_validate(ev.payload)
                    affected_claims.append((cl, ev))
                    needed_ep_ids.append(cl.episode_id)
            for ep_ev in store.get_events_by_ids(needed_ep_ids).values():
                if ep_ev.kind == EventKind.EPISODE:
                    ep = EpisodePayload.model_validate(ep_ev.payload)
                    episodes[ep.episode_id] = ep

        facts_by_id, edges, decisions, review_queue, quotes_by_claim_id = _run_gates_and_partitions(
            store=store,
            cfg=cfg,
            claims=affected_claims,
            episodes=episodes,
            resolutions=resolutions,
            retracted_episodes=retracted_episodes,
            retracted_claims=retracted_claims,
            retracted_agents=retracted_agents,
            tombstoned_episodes=tombstoned_episodes,
            verdicts=verdicts,
            trust_engine=trust_engine,
            entity_resolver=entity_resolver,
            predicate_registry=predicate_registry,
        )

        # Load read-only external premise facts needed by affected dependents
        external_premise_partitions: set[tuple[str, str]] = set()
        for f in facts_by_id.values():
            for cond in f.depends_on:
                p_ent = entity_resolver.resolve(cond["entity"]).entity_id
                p_pred = predicate_registry.resolve(cond["predicate"]).name
                if (p_ent, p_pred) not in affected_partitions:
                    external_premise_partitions.add((p_ent, p_pred))

        if external_premise_partitions or any(f.depends_on for f in facts_by_id.values()):
            eval_facts_by_id: dict[str, DerivedFact] = dict(facts_by_id)
            for p_ent, p_pred in sorted(external_premise_partitions):
                for row in store.list_facts(entity_id=p_ent, predicate=p_pred):
                    if row["fact_id"] not in eval_facts_by_id:
                        eval_facts_by_id[row["fact_id"]] = _fact_row_to_readonly_derived(row)
            evaluate_dependencies(eval_facts_by_id, entity_resolver, predicate_registry, edges, review_queue)

        unique_edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        for e in edges:
            unique_edges[(e["from_id"], e["to_id"], e["type"])] = e
        final_edges = sorted(unique_edges.values(), key=lambda e: (e["from_id"], e["to_id"], e["type"]))
        review_queue.sort(key=lambda item: item["item_id"])
        decisions.sort(key=lambda d: d["decision_id"])

        fts_rows = _build_fts_rows(facts_by_id, quotes_by_claim_id, tombstoned_episodes, cfg, predicate_registry)
        fts_cids = {cid for cid, _ in fts_rows}
        # Rewrite FTS rows whenever tombstones/retractions exist or any claim became RETRACTED/QUARANTINED
        has_removals = bool(
            tombstoned_episodes
            or retracted_episodes
            or retracted_claims
            or retracted_agents
            or any(cid not in fts_cids for cid in existing_partition_cids)
            or any(f.status in {FactStatus.RETRACTED, FactStatus.QUARANTINED} for f in facts_by_id.values())
        )

        owns_tx = not store.conn.in_transaction
        if owns_tx:
            store.conn.execute("BEGIN IMMEDIATE")
        try:
            for ent_id, pred_name in sorted(affected_partitions):
                store._clear_partition_locked(
                    ent_id,
                    pred_name,
                    extra_claim_ids=partition_claim_ids.get((ent_id, pred_name)),
                    clear_fts=has_removals,
                )
            _insert_derived_rows_locked(
                store,
                facts_by_id,
                final_edges,
                decisions,
                review_queue,
                fts_rows=fts_rows if has_removals else None,
                fts_diff_rows=None if has_removals else (fts_rows, existing_partition_cids),
                config_hash=cfg.policy_version,
                claim_partition_rows=new_cp_rows,
                indexed_claim_seq=max_claim_seq if new_cp_rows else None,
            )
            if owns_tx:
                store.conn.commit()
        except Exception:
            if owns_tx and store.conn.in_transaction:
                store.conn.rollback()
            raise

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
    fts_rows: list[tuple[str, str]] | None = None,
    config_hash: str | None = None,
    claim_partition_rows: list[tuple[str, str, str]] | None = None,
    indexed_claim_seq: int | None = None,
) -> None:
    # Persist atomically: derived tables are cleared and rewritten inside a single
    # transaction so readers never observe them half-written. The store write lock
    # serializes this against append_event on the shared connection.
    with store._write_lock:
        # RLock is re-entrant, so a caller already holding an open transaction
        # (e.g. engine.remember's append+replay under one lock) must not BEGIN again.
        owns_tx = not store.conn.in_transaction
        if owns_tx:
            store.conn.execute("BEGIN IMMEDIATE")
        try:
            _persist_derived_state_locked(
                store,
                facts_by_id,
                edges,
                decisions,
                review_queue,
                fts_rows=fts_rows,
                config_hash=config_hash,
                claim_partition_rows=claim_partition_rows,
                indexed_claim_seq=indexed_claim_seq,
            )
            if owns_tx:
                store.conn.commit()
        except Exception:
            if owns_tx and store.conn.in_transaction:
                store.conn.rollback()
            raise


def _insert_derived_rows_locked(
    store: MemoryStore,
    facts_by_id: dict[str, DerivedFact],
    edges: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    review_queue: list[dict[str, Any]],
    fts_rows: list[tuple[str, str]] | None = None,
    fts_diff_rows: tuple[list[tuple[str, str]], set[str]] | None = None,
    config_hash: str | None = None,
    claim_partition_rows: list[tuple[str, str, str]] | None = None,
    indexed_claim_seq: int | None = None,
) -> None:
    cur = store.conn.cursor()

    fact_rows = [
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
        )
        for f in sorted(facts_by_id.values(), key=lambda x: (iso_utc(x.valid_from), x.fact_id))
    ]
    ev_rows: list[tuple[str, str, str, int, float]] = []
    seen_ev: set[tuple[str, str, str]] = set()
    for f in facts_by_id.values():
        for ev in f.evidence:
            k = (ev["fact_id"], ev["claim_id"], ev["relation"])
            if k in seen_ev:
                continue
            seen_ev.add(k)
            ev_rows.append((ev["fact_id"], ev["claim_id"], ev["relation"], int(ev["independent"]), float(ev["trust"])))

    if fact_rows:
        cur.executemany(
            """
            INSERT INTO facts(
              fact_id, entity_id, predicate, value, value_norm, polarity,
              context, scope_specificity, valid_from, valid_to, valid_from_inferred,
              recorded_at, expired_at, status, status_reason, episode_id,
              trust, extraction_score, confidence
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            fact_rows,
        )
    if ev_rows:
        cur.executemany(
            """
            INSERT INTO fact_evidence(fact_id, claim_id, relation, independent, trust)
            VALUES (?, ?, ?, ?, ?)
            """,
            ev_rows,
        )

    if edges:
        cur.executemany(
            "INSERT OR IGNORE INTO edges(from_id, to_id, type, meta) VALUES (?, ?, ?, ?)",
            [(e["from_id"], e["to_id"], e["type"], json.dumps(e.get("meta", {}), sort_keys=True)) for e in edges],
        )

    if decisions:
        cur.executemany(
            """
            INSERT OR IGNORE INTO decisions(
              decision_id, claim_id, candidate_ids, outcome, rule_id,
              trust_delta, temporal_relation, scope_relation, affected_ids,
              rationale, policy_version
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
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
                )
                for d in decisions
            ],
        )

    if review_queue:
        cur.executemany(
            "INSERT OR IGNORE INTO review_queue(item_id, kind, claim_id, detail) VALUES (?, ?, ?, ?)",
            [(item["item_id"], item["kind"], item["claim_id"], json.dumps(item["detail"], sort_keys=True)) for item in review_queue],
        )

    if fts_rows:
        store._upsert_fts_locked(fts_rows)
    elif fts_diff_rows is not None:
        store._upsert_fts_diff_locked(fts_diff_rows[0], fts_diff_rows[1])
    if claim_partition_rows:
        cur.executemany(
            "INSERT OR REPLACE INTO claim_partitions(claim_id, partition_key, dep_partitions) VALUES (?, ?, ?)",
            claim_partition_rows,
        )
    if config_hash is not None:
        store._set_config_hash_locked(config_hash)
    if indexed_claim_seq is not None:
        store._set_indexed_claim_seq_locked(indexed_claim_seq)


def _persist_derived_state_locked(
    store: MemoryStore,
    facts_by_id: dict[str, DerivedFact],
    edges: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    review_queue: list[dict[str, Any]],
    fts_rows: list[tuple[str, str]] | None = None,
    config_hash: str | None = None,
    claim_partition_rows: list[tuple[str, str, str]] | None = None,
    indexed_claim_seq: int | None = None,
) -> None:
    """Transaction body of _persist_derived_state; caller must hold an open transaction."""
    store._clear_derived_tables()
    _insert_derived_rows_locked(
        store,
        facts_by_id,
        edges,
        decisions,
        review_queue,
        fts_rows=fts_rows,
        config_hash=config_hash,
        claim_partition_rows=claim_partition_rows,
        indexed_claim_seq=indexed_claim_seq,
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
