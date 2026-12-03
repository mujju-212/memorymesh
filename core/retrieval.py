"""Context-aware, bi-temporal retrieval and 4-block Post-Retrieval Assembly (PRD §10)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from memorymesh.core.config_loader import PolicyConfig
from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import EpisodePayload, EventKind, FactStatus, ensure_utc, iso_utc
from memorymesh.core.policy import DerivedFact
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.core.replay import replay_store
from memorymesh.core.store import MemoryStore


def _context_matches_query(fact_ctx: dict[str, str], query_ctx: dict[str, str]) -> bool:
    """A fact applies if all its context dimensions match query_ctx (missing = wildcard)."""
    for k, v in fact_ctx.items():
        if k not in query_ctx or query_ctx[k] != v:
            return False
    return True


def _context_matches_query_filter(fact_ctx: dict[str, str], query_ctx: dict[str, str]) -> bool:
    """Filter mode: every query dimension must match the fact; extra fact dims are allowed."""
    for k, v in query_ctx.items():
        if k not in fact_ctx or fact_ctx[k] != v:
            return False
    return True


def _interval_contains(vf: datetime, vt: datetime | None, t: datetime) -> bool:
    return vf <= t and (vt is None or t < vt)


def _norm_ws(s: str) -> str:
    return " ".join(s.split())


def _build_derived_view(store: MemoryStore, cfg: PolicyConfig, known_at: datetime | str | None) -> dict[str, Any]:
    """Use persisted state when known_at is None, or non-destructive replay prefix when known_at is set."""
    if known_at is not None:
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
    return {
        "facts": store.list_facts(),
        "evidence": store.list_evidence(),
        "edges": store.list_edges(),
        "decisions": store.list_decisions(),
        "review_queue": store.list_review_queue(),
        "tombstoned_episodes": tombstoned,
    }


def _provenance_for_fact(
    fact: dict[str, Any],
    episodes_by_id: dict[str, EpisodePayload],
    claims_by_id: dict[str, dict[str, Any]],
    evidence_rows: list[dict[str, Any]],
    tombstoned_episodes: set[str],
) -> dict[str, Any]:
    ep_id = fact["episode_id"]
    ep = episodes_by_id.get(ep_id)
    cl = claims_by_id.get(fact["fact_id"], {})
    quote = cl.get("quote", "")

    if ep_id in tombstoned_episodes or ep is None:
        source_display = "source redacted"
        quote_verified = False
        occurred_at = None
        source_class = None
    else:
        source_display = ep.source_id
        occurred_at = iso_utc(ep.occurred_at)
        source_class = ep.source_class.value
        quote_verified = bool(quote and _norm_ws(quote) in _norm_ws(ep.raw_text))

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
) -> dict[str, Any]:
    """Execute intent-routed retrieval and return the 4-block assembly bundle (PRD §10.3).

    context_mode: "applicable" (default) keeps a fact only when all its context dims are
    covered by the query; "filter" keeps facts whose dims include every query dim
    (extra fact dims allowed).
    """
    now_dt = ensure_utc(now) if now is not None else datetime.now(timezone.utc)
    as_of_dt = ensure_utc(as_of) if as_of is not None else now_dt
    query_ctx = {k.strip().lower(): str(v).strip() for k, v in (context or {}).items() if v is not None}
    ctx_match = _context_matches_query_filter if context_mode == "filter" else _context_matches_query

    entity_resolver = EntityResolver(cfg.aliases)
    predicate_registry = PredicateRegistry(cfg.predicates)

    target_entity: str | None = entity_resolver.resolve(subject).entity_id if subject else None
    target_pred: str | None = predicate_registry.resolve(predicate).name if predicate else None

    view = _build_derived_view(store, cfg, known_at=known_at)
    all_facts: list[dict[str, Any]] = view["facts"]
    all_edges: list[dict[str, Any]] = view["edges"]
    evidence_rows: list[dict[str, Any]] = view["evidence"]
    tombstoned: set[str] = view["tombstoned_episodes"]

    # Load episodes & claims for provenance inspection
    episodes_by_id: dict[str, EpisodePayload] = {}
    claims_by_id: dict[str, dict[str, Any]] = {}
    for ev in store.get_events(known_at=known_at, kinds=[EventKind.EPISODE, EventKind.CLAIM]):
        if ev.kind == EventKind.EPISODE:
            ep = EpisodePayload.model_validate(ev.payload)
            episodes_by_id[ep.episode_id] = ep
        elif ev.kind == EventKind.CLAIM:
            claims_by_id[ev.event_id] = ev.payload

    # Filter facts by subject / predicate / keyword query
    matched: list[dict[str, Any]] = []
    q_tokens = [tok for tok in (query or "").lower().split() if tok]
    for f in all_facts:
        if target_entity is not None and f["entity_id"] != target_entity:
            continue
        if target_pred is not None and f["predicate"] != target_pred:
            continue
        if q_tokens:
            ctx_str = " ".join(f"{k} {v}" for k, v in (f.get("context") or {}).items())
            hay = f"{f['entity_id']} {f['predicate']} {f['value']} {ctx_str}".lower()
            if not any(tok in hay for tok in q_tokens):
                continue
        matched.append(f)

    notes: list[str] = []
    primary: list[dict[str, Any]] = []
    disputed_facts: list[dict[str, Any]] = []
    cascade_warnings: list[dict[str, Any]] = []

    if intent == "impact":
        # Reverse dependency lookup (1 hop): facts with DEPENDS_ON pointing to matched facts
        impact_sources = (
            [f for f in matched if _context_matches_query(f["context"], query_ctx)]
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
                    seen_impact.add(dep["fact_id"])
                    primary.append(dep)
    elif intent == "history":
        for f in matched:
            if not include_rejected and f["status"] == FactStatus.QUARANTINED.value:
                continue
            primary.append(f)
        primary.sort(key=lambda x: (x["valid_from"], x["fact_id"]))
    elif intent == "disputes":
        disputed_facts = [f for f in matched if f["status"] == FactStatus.DISPUTED.value]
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
        ]

        # Collect cascade warnings for matched facts that were recently invalidated by cascade
        for f in matched:
            if f["status"] == FactStatus.INVALIDATED_BY_CASCADE.value:
                reason = f.get("status_reason", "")
                caused_by = reason.split(":", 1)[1] if ":" in reason else None
                cascade_warnings.append(
                    {
                        "fact_id": f["fact_id"],
                        "entity": f["entity_id"],
                        "predicate": f["predicate"],
                        "value": f["value"],
                        "reason": reason,
                        "caused_by_fact_id": caused_by,
                        "invalid_since": f["valid_to"],
                    }
                )

        # Context filtering
        if query_ctx:
            ctx_candidates = [f for f in time_filtered if _context_matches_query(f["context"], query_ctx)]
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
            for key, group in by_key.items():
                max_spec = max(x["scope_specificity"] for x in group)
                selected = [x for x in group if x["scope_specificity"] == max_spec]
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
                if f["status"] == FactStatus.REJECTED.value:
                    primary.append(f)

    # Format disputes grouped by (entity_id, predicate, context)
    dispute_groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for df in disputed_facts:
        gkey = (df["entity_id"], df["predicate"], json.dumps(df["context"], sort_keys=True))
        ep = episodes_by_id.get(df["episode_id"])
        cl = claims_by_id.get(df["fact_id"], {})
        dispute_groups.setdefault(gkey, []).append(
            {
                "fact_id": df["fact_id"],
                "entity": df["entity_id"],
                "predicate": df["predicate"],
                "value": df["value"],
                "context": df["context"],
                "source": "source redacted" if df["episode_id"] in tombstoned or ep is None else ep.source_id,
                "agent": cl.get("agent_id") or (ep.agent_id if ep else None),
                "trust": df["trust"],
                "confidence": df["confidence"],
                "quote": cl.get("quote", ""),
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
                _provenance_for_fact(f, episodes_by_id, claims_by_id, evidence_rows, tombstoned)
            )

    for df in disputed_facts:
        if df["fact_id"] not in seen_prov:
            seen_prov.add(df["fact_id"])
            provenance_out.append(
                _provenance_for_fact(df, episodes_by_id, claims_by_id, evidence_rows, tombstoned)
            )

    abstain = len(primary_out) == 0 and len(disputes_out) > 0
    if len(primary_out) == 0 and len(disputes_out) == 0 and intent in {"current", "as_of"}:
        notes.append("unknown, no verified memory")

    if log_recall and primary_out and known_at is None:
        store.log_recall(agent_id, [p["fact_id"] for p in primary_out], now_dt)

    return {
        "primary_beliefs": primary_out,
        "disputes": disputes_out,
        "cascade_warnings": cascade_warnings,
        "provenance": provenance_out,
        "abstain": abstain,
        "notes": notes,
        "recalled_marker": True,
    }
