"""Context-aware, bi-temporal retrieval and 4-block Post-Retrieval Assembly (PRD §10)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

from memorymesh.core.config_loader import PolicyConfig
from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import EpisodePayload, EventKind, FactStatus, ensure_utc, iso_utc
from memorymesh.core.policy import DerivedFact, scope_relation
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.core.replay import replay_store
from memorymesh.core.store import MemoryStore
from memorymesh.core.trust import apply_temporal_decay
from memorymesh.scope import parse_subject
from memorymesh.scope_sql import scope_sql


def _context_value_matches(key: str, left: str, right: str) -> bool:
    # Region and environment are conventional case-insensitive labels. Other
    # dimensions may be case-sensitive identifiers and must remain exact.
    if key in {"region", "env"} and isinstance(left, str) and isinstance(right, str):
        return left.casefold() == right.casefold()
    return left == right


def _context_matches_query(fact_ctx: dict[str, str], query_ctx: dict[str, str]) -> bool:
    """A fact applies if all its context dimensions match query_ctx (missing = wildcard)."""
    for k, v in fact_ctx.items():
        if k not in query_ctx or not _context_value_matches(k, query_ctx[k], v):
            return False
    return True


def _context_matches_query_filter(fact_ctx: dict[str, str], query_ctx: dict[str, str]) -> bool:
    """Filter mode: every query dimension must match the fact; extra fact dims are allowed."""
    for k, v in query_ctx.items():
        if k not in fact_ctx or not _context_value_matches(k, fact_ctx[k], v):
            return False
    return True


def _interval_contains(vf: datetime, vt: datetime | None, t: datetime) -> bool:
    return vf <= t and (vt is None or t < vt)


def _norm_ws(s: str) -> str:
    return " ".join(s.split())


def is_fact_expired(fact: dict[str, Any], now: datetime | None = None) -> bool:
    """Return True if fact context.expires_at is a valid UTC ISO-8601 timestamp <= now."""
    ctx = fact.get("context") or {}
    if not isinstance(ctx, dict):
        return False
    raw = ctx.get("expires_at")
    if not raw or not isinstance(raw, str):
        return False
    try:
        parsed = ensure_utc(raw)
    except (TypeError, ValueError):
        return False
    ref = ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    return parsed <= ref


_QUERY_STOPWORDS: frozenset[str] = frozenset(
    {
        "what", "does", "do", "is", "are", "the", "for", "in", "on", "to",
        "of", "a", "an", "use", "using", "about", "its", "our", "my", "we",
        "me", "all", "show", "which", "how",
    }
)


def _stem_token(tok: str) -> str:
    """Lightweight deterministic stemmer for natural-language recall queries."""
    if len(tok) > 5 and tok.endswith("ing"):
        return tok[:-3]
    if len(tok) > 4 and tok.endswith("ed"):
        return tok[:-2]
    if len(tok) > 4 and tok.endswith("es"):
        return tok[:-2]
    if len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        return tok[:-1]
    return tok


def _replay_partition_known_at(
    store: MemoryStore,
    cfg: PolicyConfig,
    known_at: datetime | str,
    entity_id: str | None,
    predicate: str | None,
) -> dict[str, Any]:
    """Fast partition-scoped bi-temporal replay using claim_partitions index."""
    from memorymesh.core.events import (
        ClaimPayload,
        ResolutionPayload,
        RetractionPayload,
        TombstonePayload,
        VerdictPayload,
    )
    from memorymesh.core.replay import _run_gates_and_partitions
    from memorymesh.core.trust import TrustEngine

    known_dt = ensure_utc(known_at)
    known_iso = iso_utc(known_dt)
    if entity_id is not None and predicate is not None:
        cp_rows = store.conn.execute(
            "SELECT claim_id FROM claim_partitions WHERE partition_key = ?",
            (f"{entity_id}\x00{predicate}",),
        ).fetchall()
    elif entity_id is not None:
        cp_rows = store.conn.execute(
            "SELECT claim_id FROM claim_partitions WHERE partition_key LIKE ?",
            (f"{entity_id}\x00%",),
        ).fetchall()
    else:
        cp_rows = store.conn.execute(
            "SELECT claim_id FROM claim_partitions WHERE partition_key LIKE ?",
            (f"%\x00{predicate}",),
        ).fetchall()

    claim_ids = [r["claim_id"] for r in cp_rows]
    claims: list[tuple[ClaimPayload, Any]] = []
    episodes: dict[str, EpisodePayload] = {}
    if claim_ids:
        ev_map = store.get_events_by_ids(claim_ids)
        ep_ids: list[str] = []
        for ev in ev_map.values():
            if ev.kind == EventKind.CLAIM and ev.recorded_at <= known_dt:
                cl = ClaimPayload.model_validate(ev.payload)
                claims.append((cl, ev))
                ep_ids.append(cl.episode_id)
        if ep_ids:
            ep_map = store.get_events_by_ids(ep_ids)
            for ev in ep_map.values():
                if ev.kind == EventKind.EPISODE and ev.recorded_at <= known_dt:
                    ep = EpisodePayload.model_validate(ev.payload)
                    episodes[ep.episode_id] = ep

    resolutions: list[ResolutionPayload] = []
    retracted_episodes: set[str] = set()
    retracted_claims: set[str] = set()
    retracted_agents: set[str] = set()
    tombstoned_episodes: set[str] = set()
    verdicts: dict[tuple[str, str], VerdictPayload] = {}

    if store.conn.execute(
        "SELECT 1 FROM events WHERE kind IN ('RESOLUTION', 'RETRACTION', 'TOMBSTONE', 'VERDICT') AND recorded_at <= ? LIMIT 1",
        (known_iso,),
    ).fetchone():
        meta_events = store.get_events(
            known_at=known_dt,
            kinds=[EventKind.RESOLUTION, EventKind.RETRACTION, EventKind.TOMBSTONE, EventKind.VERDICT],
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

    facts_by_id, edges, decisions, review_queue, _ = _run_gates_and_partitions(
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
        trust_engine=TrustEngine(cfg),
        entity_resolver=EntityResolver(cfg.aliases),
        predicate_registry=PredicateRegistry(cfg.predicates),
    )
    return {
        "facts": facts_by_id,
        "edges": edges,
        "decisions": decisions,
        "review_queue": review_queue,
        "tombstoned_episodes": tombstoned_episodes,
    }


def _build_derived_view(
    store: MemoryStore,
    cfg: PolicyConfig,
    known_at: datetime | str | None,
    entity_id: str | None = None,
    predicate: str | None = None,
    intent: str = "current",
) -> dict[str, Any]:
    """Use persisted state when known_at is None, or non-destructive replay prefix when known_at is set."""
    if known_at is not None:
        if intent != "impact" and (entity_id is not None or predicate is not None) and hasattr(store, "conn"):
            try:
                replayed = _replay_partition_known_at(store, cfg, known_at, entity_id, predicate)
            except Exception:
                replayed = replay_store(store, cfg, known_at=known_at, persist=False)
        else:
            replayed = replay_store(store, cfg, known_at=known_at, persist=False)
        facts: list[dict[str, Any]] = []
        for f in replayed["facts"].values():
            facts.append(
                {
                    "fact_id": f.fact_id,
                    "entity_id": f.entity_id,
                    "predicate": f.predicate,
                    "value": f.value,
                    "value_norm": f.value_norm,
                    "polarity": 1 if f.polarity else 0,
                    "context": dict(f.context),
                    "scope_specificity": f.scope_specificity,
                    "valid_from": iso_utc(f.valid_from),
                    "valid_to": iso_utc(f.valid_to) if f.valid_to else None,
                    "valid_from_inferred": 1 if f.valid_from_inferred else 0,
                    "recorded_at": iso_utc(f.recorded_at),
                    "expired_at": iso_utc(f.expired_at) if f.expired_at else None,
                    "status": f.status.value,
                    "status_reason": f.status_reason,
                    "episode_id": f.episode_id,
                    "trust": f.trust,
                    "extraction_score": f.extraction_score,
                    "confidence": f.confidence,
                }
            )
        evidence = [ev for f in replayed["facts"].values() for ev in f.evidence]
        return {
            "facts": facts,
            "evidence": evidence,
            "edges": replayed["edges"],
            "decisions": replayed["decisions"],
            "review_queue": replayed["review_queue"],
            "tombstoned_episodes": replayed["tombstoned_episodes"],
        }

    tombstoned = {
        ev.payload.get("episode_id")
        for ev in store.get_events(kinds=[EventKind.TOMBSTONE])
    }
    if intent != "impact" and (entity_id is not None or predicate is not None):
        facts = store.list_facts(entity_id=entity_id, predicate=predicate)
        fact_ids = [f["fact_id"] for f in facts]
        evidence = (
            store.list_evidence_for_facts(fact_ids)
            if hasattr(store, "list_evidence_for_facts")
            else store.list_evidence()
        )
        edges: list[dict[str, Any]] = []
    else:
        facts = store.list_facts()
        evidence = store.list_evidence()
        edges = store.list_edges(edge_type="DEPENDS_ON") if intent == "impact" else store.list_edges()
    return {
        "facts": facts,
        "evidence": evidence,
        "edges": edges,
        "decisions": [],
        "review_queue": [],
        "tombstoned_episodes": tombstoned,
    }


def _resolve_episode_text(store: MemoryStore, ep: EpisodePayload | None) -> str | None:
    if ep is None:
        return None
    if ep.raw_text is not None:
        return ep.raw_text
    sha = getattr(ep, "content_sha256", None)
    if sha and hasattr(store, "get_blob"):
        return store.get_blob(sha)
    return None


def _resolve_claim_quote(store: MemoryStore, cl: dict[str, Any]) -> str:
    q = cl.get("quote")
    if q is not None:
        return str(q)
    sha = cl.get("quote_sha256")
    if sha and hasattr(store, "get_blob"):
        blob = store.get_blob(sha)
        if blob is not None:
            return blob
    return ""


def _provenance_for_fact(
    fact: dict[str, Any],
    episodes_by_id: dict[str, EpisodePayload],
    claims_by_id: dict[str, dict[str, Any]],
    evidence_rows: list[dict[str, Any]],
    tombstoned_episodes: set[str],
    store: MemoryStore | None = None,
) -> dict[str, Any]:
    ep_id = fact["episode_id"]
    ep = episodes_by_id.get(ep_id)
    cl = claims_by_id.get(fact["fact_id"], {})
    quote = _resolve_claim_quote(store, cl) if store is not None else (cl.get("quote") or "")

    if ep_id in tombstoned_episodes or ep is None:
        source_display = "source redacted"
        quote_verified = False
        occurred_at = None
        source_class = None
    else:
        source_display = ep.source_id
        occurred_at = iso_utc(ep.occurred_at)
        source_class = ep.source_class.value
        ep_text = _resolve_episode_text(store, ep) if store is not None else ep.raw_text
        quote_verified = bool(quote and ep_text and _norm_ws(quote) in _norm_ws(ep_text))

    also_seen = []
    contradicted_by = []
    for ev in evidence_rows:
        if ev["fact_id"] != fact["fact_id"]:
            continue
        ref = {
            "claim_id": ev["claim_id"],
            "relation": ev["relation"],
            "independent": bool(ev["independent"]),
            "trust": ev["trust"],
        }
        if ev["relation"] in {"CORROBORATES", "LATE_CORROBORATION", "DETAIL"}:
            also_seen.append(ref)
        elif ev["relation"] == "CONTRADICTS":
            contradicted_by.append(ref)

    return {
        "fact_id": fact["fact_id"],
        "episode_id": ep_id,
        "source": source_display,
        "source_class": source_class,
        "trust": fact["trust"],
        "occurred_at": occurred_at,
        "quote": quote if quote_verified else ("source redacted" if ep_id in tombstoned_episodes else quote),
        "quote_verified": quote_verified,
        "also_seen": also_seen,
        "contradicted_by": contradicted_by,
    }


def execute_recall(
    store: MemoryStore,
    cfg: PolicyConfig,
    subject: str | None = None,
    predicate: str | None = None,
    query: str | None = None,
    intent: str = "current",
    as_of: datetime | str | None = None,
    known_at: datetime | str | None = None,
    context: dict[str, str] | None = None,
    include_rejected: bool = False,
    now: datetime | str | None = None,
    agent_id: str = "caller",
    log_recall: bool = True,
    context_mode: str = "applicable",
    scope_ctx: Any = None,
) -> dict[str, Any]:
    """Execute intent-routed retrieval and return the 4-block assembly bundle (PRD §10.3).

    context_mode: "applicable" (default) keeps a fact only when all its context dims are
    covered by the query; "filter" keeps facts whose dims include every query dim
    (extra fact dims allowed).

    Bi-temporal footgun fix: passing ``as_of`` with the default ``intent="current"``
    previously silently ignored ``as_of`` and returned current beliefs. When ``as_of``
    is set and ``intent`` is still ``"current"``, the intent is inferred as ``"as_of"``
    so the valid-time filter actually applies. ``known_at`` (transaction time) is
    orthogonal and works regardless of intent.
    """
    if context_mode not in {"applicable", "filter"}:
        raise ValueError(f"Invalid context_mode: {context_mode!r}; expected 'applicable' or 'filter'")

    inferred_intent_note: str | None = None
    if as_of is not None and intent == "current":
        intent = "as_of"
        inferred_intent_note = "as_of provided with intent='current'; inferred intent='as_of'"

    now_dt = ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    as_of_dt = ensure_utc(as_of) if as_of is not None else now_dt
    query_ctx = {k.strip().lower(): str(v).strip() for k, v in (context or {}).items() if v is not None}
    ctx_match = _context_matches_query_filter if context_mode == "filter" else _context_matches_query

    entity_resolver = EntityResolver(cfg.aliases)
    predicate_registry = PredicateRegistry(cfg.predicates)

    subject_is_qualified = bool(subject and parse_subject(subject) is not None)
    if subject and (scope_ctx is None or subject_is_qualified):
        target_entity: str | None = entity_resolver.resolve(subject).entity_id
        bare_local_target: str | None = None
    elif subject:
        target_entity = None
        bare_local_target = entity_resolver.resolve(subject).entity_id
    else:
        target_entity = None
        bare_local_target = None
    target_pred: str | None = predicate_registry.resolve(predicate).name if predicate else None

    def _entity_matches(eid: str) -> bool:
        if target_entity is not None:
            return eid == target_entity
        if bare_local_target is not None:
            if eid == bare_local_target:
                return True
            parsed_eid = parse_subject(eid)
            if parsed_eid is not None and parsed_eid.local:
                return entity_resolver.resolve(parsed_eid.local).entity_id == bare_local_target
            return False
        return True

    view = _build_derived_view(
        store,
        cfg,
        known_at=known_at,
        entity_id=target_entity,
        predicate=target_pred,
        intent=intent,
    )
    all_facts: list[dict[str, Any]] = view["facts"]
    all_edges: list[dict[str, Any]] = view["edges"]
    evidence_rows: list[dict[str, Any]] = view["evidence"]
    tombstoned: set[str] = set(view["tombstoned_episodes"])
    # Tombstones are permanent GDPR/privacy deletions: even bi-temporal known_at
    # queries must never surface facts or shared blobs from tombstoned episodes.
    if known_at is not None:
        all_tombstoned = {
            ev.payload.get("episode_id")
            for ev in store.get_events(kinds=[EventKind.TOMBSTONE])
            if ev.payload.get("episode_id")
        }
        if all_tombstoned:
            tombstoned.update(all_tombstoned)
            all_facts = [f for f in all_facts if f["episode_id"] not in all_tombstoned]

    # Filter facts by subject / predicate / keyword query
    matched: list[dict[str, Any]] = []
    raw_q_tokens = re.findall(r"[a-z0-9_]+(?:[.-][a-z0-9_]+)*", (query or "").lower())
    filtered_q_tokens = [t for t in raw_q_tokens if t not in _QUERY_STOPWORDS]
    q_tokens = filtered_q_tokens if filtered_q_tokens else raw_q_tokens
    q_stems = [_stem_token(t) for t in q_tokens]
    fts_query_text = " ".join(q_tokens)
    query_has_no_tokens = bool(query is not None and query.strip() and not raw_q_tokens)
    fts_ids: set[str] | None = None
    if fts_query_text and target_entity is None and bare_local_target is None and target_pred is None and known_at is None and hasattr(store, "search_fts"):
        sw = (
            scope_sql(
                scope_ctx.workspace_id,
                scope_ctx.project_id,
                scope=scope_ctx.scope,
                column="f.entity_id",
            )
            if scope_ctx is not None and scope_ctx.scope != "all"
            else None
        )
        fts_limit = 250
        active_statuses = (FactStatus.ACTIVE.value, FactStatus.DISPUTED.value) if intent == "current" else None
        try:
            if active_statuses is not None:
                raw_fts = (
                    store.search_fts(fts_query_text, limit=fts_limit, scope_where=sw, statuses=active_statuses)
                    if sw is not None
                    else store.search_fts(fts_query_text, limit=fts_limit, statuses=active_statuses)
                )
            else:
                raw_fts = (
                    store.search_fts(fts_query_text, limit=fts_limit, scope_where=sw)
                    if sw is not None
                    else store.search_fts(fts_query_text, limit=fts_limit)
                )
        except TypeError:
            try:
                raw_fts = (
                    store.search_fts(fts_query_text, limit=fts_limit, scope_where=sw)
                    if sw is not None
                    else store.search_fts(fts_query_text, limit=fts_limit)
                )
            except TypeError:
                raw_fts = store.search_fts(fts_query_text, limit=fts_limit)
        if raw_fts:
            fts_ids = set(raw_fts)

    episodes_by_id: dict[str, EpisodePayload] = {}
    claims_by_id: dict[str, dict[str, Any]] = {}

    def _ensure_events_loaded(facts_subset: list[dict[str, Any]]) -> None:
        if not facts_subset:
            return
        needed_ids: list[str] = []
        for f in facts_subset:
            if f["fact_id"] not in claims_by_id:
                needed_ids.append(f["fact_id"])
            if f["episode_id"] not in episodes_by_id:
                needed_ids.append(f["episode_id"])
        if not needed_ids:
            return
        if hasattr(store, "get_events_by_ids"):
            fetched = store.get_events_by_ids(needed_ids)
            for ev in fetched.values():
                if ev.kind == EventKind.EPISODE:
                    ep = EpisodePayload.model_validate(ev.payload)
                    episodes_by_id[ep.episode_id] = ep
                elif ev.kind == EventKind.CLAIM:
                    claims_by_id[ev.event_id] = ev.payload
        else:
            for ev in store.get_events(known_at=known_at, kinds=[EventKind.EPISODE, EventKind.CLAIM]):
                if ev.kind == EventKind.EPISODE:
                    ep = EpisodePayload.model_validate(ev.payload)
                    episodes_by_id[ep.episode_id] = ep
                elif ev.kind == EventKind.CLAIM:
                    claims_by_id[ev.event_id] = ev.payload

    if q_tokens:
        pre_q = [
            f
            for f in all_facts
            if _entity_matches(f["entity_id"])
            and (scope_ctx is None or scope_ctx.matches(f["entity_id"]))
            and (target_pred is None or f["predicate"] == target_pred)
            and (fts_ids is None or f["fact_id"] in fts_ids)
        ]
        _ensure_events_loaded(pre_q)

    hidden_by_scope = 0
    entities_cfg = cfg.aliases.get("entities", {}) or {}

    def _fact_haystack(f: dict[str, Any]) -> str:
        ent_meta = entities_cfg.get(f["entity_id"], {}) or {}
        if not ent_meta:
            parsed_ent = parse_subject(f["entity_id"])
            if parsed_ent is not None and parsed_ent.local:
                ent_meta = entities_cfg.get(parsed_ent.local, {}) or {}
        ent_aliases = " ".join(str(a) for a in (ent_meta.get("aliases") or []))
        pred_spec = predicate_registry.get(f["predicate"])
        pred_aliases = " ".join(getattr(pred_spec, "aliases", ()) or ())
        ctx_str = " ".join(f"{k} {v}" for k, v in (f.get("context") or {}).items())
        quote_str = ""
        if f["episode_id"] not in tombstoned:
            cl = claims_by_id.get(f["fact_id"], {})
            quote_str = _resolve_claim_quote(store, cl)
        return (
            f"{f['entity_id']} {ent_aliases} {f['predicate']} {pred_aliases} "
            f"{f['value']} {ctx_str} {quote_str}"
        ).lower()

    for f in ([] if query_has_no_tokens else all_facts):
        if not _entity_matches(f["entity_id"]):
            continue
        if target_pred is not None and f["predicate"] != target_pred:
            continue
        if fts_ids is not None and f["fact_id"] not in fts_ids:
            continue
        if q_tokens:
            hay = _fact_haystack(f)
            if not all(tok in hay or stem in hay for tok, stem in zip(q_tokens, q_stems)):
                continue
        if scope_ctx is not None and not scope_ctx.matches(f["entity_id"]):
            if intent != "current" or f["status"] in {
                FactStatus.ACTIVE.value,
                FactStatus.SUSPECT.value,
                FactStatus.DISPUTED.value,
            }:
                hidden_by_scope += 1
            continue
        matched.append(f)

    # Ranked partial-match fallback when strict AND returns 0 hits for NL queries
    is_nl_query = (
        len(q_tokens) >= 3
        or len(raw_q_tokens) > len(q_tokens)
        or (query or "").strip().endswith("?")
    )
    if q_tokens and not query_has_no_tokens and not matched and is_nl_query:
        if fts_ids is not None:
            _ensure_events_loaded(
                [
                    f
                    for f in all_facts
                    if _entity_matches(f["entity_id"])
                    and (scope_ctx is None or scope_ctx.matches(f["entity_id"]))
                    and (target_pred is None or f["predicate"] == target_pred)
                ]
            )
        scored: list[tuple[int, float, dict[str, Any]]] = []
        for f in all_facts:
            if not _entity_matches(f["entity_id"]):
                continue
            if target_pred is not None and f["predicate"] != target_pred:
                continue
            if scope_ctx is not None and not scope_ctx.matches(f["entity_id"]):
                continue
            hay = _fact_haystack(f)
            score = sum(1 for tok, stem in zip(q_tokens, q_stems) if tok in hay or stem in hay)
            if score > 0:
                scored.append((score, float(f.get("confidence", 0.0)), f))
        scored.sort(key=lambda item: (-item[0], -item[1], item[2]["fact_id"]))
        matched = [item[2] for item in scored[:50]]

    notes: list[str] = []
    if inferred_intent_note:
        notes.append(inferred_intent_note)
    primary: list[dict[str, Any]] = []
    disputed_facts: list[dict[str, Any]] = []
    cascade_warnings: list[dict[str, Any]] = []

    if intent == "impact":
        # Reverse dependency lookup (1 hop): facts with DEPENDS_ON pointing to matched facts
        impact_sources = (
            [f for f in matched if ctx_match(f["context"], query_ctx)]
            if query_ctx
            else matched
        )
        target_ids = {f["fact_id"] for f in impact_sources}
        facts_map = {f["fact_id"]: f for f in all_facts}
        seen_impact: set[str] = set()
        for e in all_edges:
            if e["type"] == "DEPENDS_ON" and e["to_id"] in target_ids:
                dep = facts_map.get(e["from_id"])
                if dep is not None and dep["fact_id"] not in seen_impact:
                    if scope_ctx is not None and not scope_ctx.matches(dep["entity_id"]):
                        hidden_by_scope += 1
                        continue
                    seen_impact.add(dep["fact_id"])
                    primary.append(dep)
    elif intent == "history":
        for f in matched:
            if query_ctx and not ctx_match(f["context"], query_ctx):
                continue
            if not include_rejected and f["status"] in {FactStatus.QUARANTINED.value, FactStatus.REJECTED.value}:
                continue
            primary.append(f)
        primary.sort(key=lambda x: (x["valid_from"], x["fact_id"]))
    elif intent == "disputes":
        disputed_facts = [
            f
            for f in matched
            if f["status"] == FactStatus.DISPUTED.value
            and not is_fact_expired(f, now_dt)
            and (not query_ctx or ctx_match(f["context"], query_ctx))
        ]
    else:
        # "current" or "as_of"
        ref_t = as_of_dt if intent == "as_of" else now_dt
        if intent == "current":
            allowed_primary = {FactStatus.ACTIVE.value, FactStatus.SUSPECT.value}
        else:  # as_of
            allowed_primary = {
                FactStatus.ACTIVE.value,
                FactStatus.HISTORICAL.value,
                FactStatus.SUSPECT.value,
                FactStatus.INVALIDATED_BY_CASCADE.value,
            }

        time_filtered = [
            f
            for f in matched
            if _interval_contains(ensure_utc(f["valid_from"]), ensure_utc(f["valid_to"]) if f["valid_to"] else None, ref_t)
            and (intent != "current" or not is_fact_expired(f, now_dt))
        ]

        # Collect cascade warnings for matched facts invalidated by cascade at/before ref_t
        for f in matched:
            if f["status"] != FactStatus.INVALIDATED_BY_CASCADE.value:
                continue
            if query_ctx and not ctx_match(f["context"], query_ctx):
                continue
            vf_dt = ensure_utc(f["valid_from"])
            if vf_dt > ref_t:
                continue
            vt_dt = ensure_utc(f["valid_to"]) if f["valid_to"] else None
            if intent == "as_of":
                if vt_dt is None or vt_dt > ref_t:
                    continue
            reason = f.get("status_reason", "")
            caused_by = reason.split(":", 1)[1] if ":" in reason else None
            cascade_warnings.append(
                {
                    "fact_id": f["fact_id"],
                    "entity": f["entity_id"],
                    "predicate": f["predicate"],
                    "value": f["value"],
                    "polarity": bool(f["polarity"]),
                    "reason": reason,
                    "caused_by_fact_id": caused_by,
                    "invalid_since": f["valid_to"],
                }
            )

        # Context filtering
        if query_ctx:
            ctx_candidates = [f for f in time_filtered if ctx_match(f["context"], query_ctx)]
        else:
            ctx_candidates = list(time_filtered)

        # Separate primary vs disputed
        cand_primary = [f for f in ctx_candidates if f["status"] in allowed_primary]
        disputed_facts = [f for f in ctx_candidates if f["status"] == FactStatus.DISPUTED.value]

        if query_ctx:
            # Most-specific context per (entity_id, predicate)
            by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for f in cand_primary:
                by_key.setdefault((f["entity_id"], f["predicate"]), []).append(f)
            disputed_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for df in disputed_facts:
                disputed_by_key.setdefault((df["entity_id"], df["predicate"]), []).append(df)
            for key, group in by_key.items():
                spec = predicate_registry.resolve(key[1])
                max_spec = max(x["scope_specificity"] for x in group)
                selected = [x for x in group if x["scope_specificity"] == max_spec]
                key_disputes = disputed_by_key.get(key, [])

                if spec.cardinality == "multi":
                    # Only suppress items whose (value_norm, context) matches a DISPUTED fact
                    # at scope_specificity >= max_spec.
                    disputed_val_ctx = {
                        (d["value_norm"], json.dumps(d["context"], sort_keys=True))
                        for d in key_disputes
                        if d["scope_specificity"] >= max_spec
                    }
                    kept = [
                        x
                        for x in selected
                        if (x["value_norm"], json.dumps(x["context"], sort_keys=True)) not in disputed_val_ctx
                    ]
                    if len(kept) < len(selected) and "most-specific scope is disputed" not in notes:
                        notes.append("most-specific scope is disputed")
                    if kept and max_spec < len(query_ctx) and any(x["scope_specificity"] == 0 for x in kept):
                        notes.append("a broader claim exists that may apply")
                    primary.extend(kept)
                else:
                    if context_mode == "filter":
                        # Compare disputed scopes per overlapping/covering scope so disjoint
                        # scopes of equal specificity do not suppress each other.
                        kept = []
                        suppressed_any = False
                        for x in selected:
                            overlapping_disputes = [
                                d
                                for d in key_disputes
                                if scope_relation(d["context"], x["context"]) in {"EQUAL", "NEW_NARROWER", "NEW_BROADER"}
                                and d["scope_specificity"] >= x["scope_specificity"]
                            ]
                            if overlapping_disputes:
                                suppressed_any = True
                            else:
                                kept.append(x)
                        if suppressed_any and "most-specific scope is disputed" not in notes:
                            notes.append("most-specific scope is disputed")
                        if kept and max_spec < len(query_ctx) and any(x["scope_specificity"] == 0 for x in kept):
                            notes.append("a broader claim exists that may apply")
                        primary.extend(kept)
                    else:
                        # If the most-specific matching scope is DISPUTED, do not silently
                        # fall back to a broader ACTIVE fact for this key.
                        disputed_specs = [d["scope_specificity"] for d in key_disputes]
                        if disputed_specs and max(disputed_specs) >= max_spec:
                            if "most-specific scope is disputed" not in notes:
                                notes.append("most-specific scope is disputed")
                            continue
                        if max_spec < len(query_ctx) and any(x["scope_specificity"] == 0 for x in selected):
                            notes.append("a broader claim exists that may apply")
                        primary.extend(selected)
        else:
            # No context supplied: return all scoped answers (sorted deterministically by context)
            primary = sorted(
                cand_primary,
                key=lambda x: (x["entity_id"], x["predicate"], json.dumps(x["context"], sort_keys=True), x["valid_from"]),
            )

        if include_rejected:
            for f in matched:
                if f["status"] != FactStatus.REJECTED.value:
                    continue
                if query_ctx and not ctx_match(f["context"], query_ctx):
                    continue
                if not _interval_contains(
                    ensure_utc(f["valid_from"]),
                    ensure_utc(f["valid_to"]) if f["valid_to"] else None,
                    ref_t,
                ):
                    continue
                primary.append(f)

    # Load episodes & claims only for the facts actually returned in primary/disputes
    _ensure_events_loaded(primary + disputed_facts)

    # Format disputes grouped by (entity_id, predicate, context)
    dispute_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for df in disputed_facts:
        gkey = (df["entity_id"], df["predicate"], json.dumps(df["context"], sort_keys=True))
        ep = episodes_by_id.get(df["episode_id"])
        cl = claims_by_id.get(df["fact_id"], {})
        if df["episode_id"] in tombstoned or ep is None:
            quote_val = "source redacted"
        else:
            resolved_q = _resolve_claim_quote(store, cl)
            quote_val = resolved_q if resolved_q else "source redacted"
        dispute_groups.setdefault(gkey, []).append(
            {
                "fact_id": df["fact_id"],
                "entity": df["entity_id"],
                "predicate": df["predicate"],
                "value": df["value"],
                "polarity": bool(df["polarity"]),
                "context": df["context"],
                "source": "source redacted" if df["episode_id"] in tombstoned or ep is None else ep.source_id,
                "agent": cl.get("agent_id") or (ep.agent_id if ep else None),
                "trust": df["trust"],
                "confidence": df["confidence"],
                "quote": quote_val,
            }
        )
    disputes_out = [{"claims": grp} for grp in dispute_groups.values()]

    # Format primary beliefs & provenance
    primary_out = []
    provenance_out = []
    seen_prov: set[str] = set()
    for f in primary:
        if f.get("status_reason") == "premise_unverified" and "premise unverified" not in notes:
            notes.append("premise unverified")
        primary_out.append(
            {
                "fact_id": f["fact_id"],
                "entity": f["entity_id"],
                "predicate": f["predicate"],
                "value": f["value"],
                "polarity": bool(f["polarity"]),
                "context": f["context"],
                "valid_from": f["valid_from"],
                "valid_to": f["valid_to"],
                "status": f["status"],
                "status_reason": f["status_reason"],
                "confidence": f["confidence"],
                "low_confidence": f["confidence"] < 0.60,
            }
        )
        if f["fact_id"] not in seen_prov:
            seen_prov.add(f["fact_id"])
            provenance_out.append(
                _provenance_for_fact(f, episodes_by_id, claims_by_id, evidence_rows, tombstoned, store=store)
            )

    for df in disputed_facts:
        if df["fact_id"] not in seen_prov:
            seen_prov.add(df["fact_id"])
            provenance_out.append(
                _provenance_for_fact(df, episodes_by_id, claims_by_id, evidence_rows, tombstoned, store=store)
            )

    abstain = len(primary_out) == 0 and len(disputes_out) > 0
    if len(primary_out) == 0 and len(disputes_out) == 0 and intent in {"current", "as_of"}:
        notes.append("unknown, no verified memory")

    stale_warnings: list[dict[str, Any]] = []
    ref_time = as_of_dt if (intent == "as_of" and as_of_dt is not None) else now_dt
    for f, pb in zip(primary, primary_out):
        spec = predicate_registry.get(pb["predicate"])
        rec_raw = f.get("recorded_at") or pb.get("valid_from")
        rec_dt = ensure_utc(rec_raw) if rec_raw else ref_time
        eff_conf, age_days = apply_temporal_decay(
            float(pb.get("confidence", 0.0)),
            rec_dt,
            ref_time,
            spec.half_life_days,
        )
        is_stale = (
            spec.half_life_days is not None
            and eff_conf < spec.stale_threshold
            and pb.get("status") == FactStatus.ACTIVE.value
        )
        pb["effective_confidence"] = eff_conf
        pb["age_days"] = age_days
        pb["is_stale"] = is_stale
        if is_stale:
            stale_warnings.append(
                {
                    "fact_id": pb["fact_id"],
                    "entity": pb["entity"],
                    "predicate": pb["predicate"],
                    "value": pb["value"],
                    "age_days": age_days,
                    "half_life_days": spec.half_life_days,
                    "base_confidence": pb["confidence"],
                    "effective_confidence": eff_conf,
                }
            )

    if log_recall and primary_out and known_at is None:
        store.log_recall(agent_id, [p["fact_id"] for p in primary_out], now_dt)

    out = {
        "primary_beliefs": primary_out,
        "disputes": disputes_out,
        "cascade_warnings": cascade_warnings,
        "stale_warnings": stale_warnings,
        "provenance": provenance_out,
        "abstain": abstain,
        "notes": notes,
        "recalled_marker": True,
    }
    if scope_ctx is not None and scope_ctx.scope != "all":
        out["scope_info"] = {
            "scope": scope_ctx.scope,
            "workspace_id": scope_ctx.workspace_id,
            "project_id": scope_ctx.project_id,
            "hidden_by_scope": hidden_by_scope,
        }
    return out
