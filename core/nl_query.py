"""Deterministic natural-language query parser for `memorymesh ask`."""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import iso_utc
from memorymesh.core.predicates import PredicateRegistry

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})

_ENV_RE = re.compile(r"\b(?:in\s+)?(prod|production|staging|dev|development)\b", re.I)
_REGION_RE = re.compile(r"\bregion[=:\s]+([a-z0-9-]+)\b|\b(eu|us|apac)\b", re.I)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_MONTH_YEAR_RE = re.compile(
    r"\b(?:in|on|as\s+of|during|around|before)\s+([A-Za-z]{3,9})\s+(\d{1,2},?\s+)?(\d{4})\b",
    re.I,
)


def parse_nl_query(
    question: str,
    entity_resolver: EntityResolver,
    predicate_registry: PredicateRegistry,
    known_entities: list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Parse a plain-English question into structured MemoryMesh `recall()` arguments."""
    q = question.strip()
    ql = q.lower()
    ref_now = now or datetime.now(timezone.utc)

    # 1. Intent detection
    intent = "current"
    if any(w in ql for w in ("dispute", "conflict", "contradict", "disagree")):
        intent = "disputes"
    elif any(w in ql for w in ("history", "timeline", "evolution", "changed over time", "all versions")):
        intent = "history"
    elif any(w in ql for w in ("impact", "depend", "cascade", "broken", "affected")):
        intent = "impact"

    # 2. Temporal extraction (as_of)
    as_of: str | None = None
    m_iso = _ISO_DATE_RE.search(q)
    if m_iso:
        as_of = f"{m_iso.group(1)}T12:00:00Z"
    else:
        m_my = _MONTH_YEAR_RE.search(q)
        if m_my:
            mon_str = m_my.group(1).lower()
            day_raw = m_my.group(2)
            year = int(m_my.group(3))
            mon = _MONTHS.get(mon_str)
            if mon:
                day = int(re.sub(r"\D", "", day_raw)) if day_raw else 15
                day = min(day, calendar.monthrange(year, mon)[1])
                as_of = iso_utc(datetime(year, mon, day, 12, 0, 0, tzinfo=timezone.utc))
        elif "yesterday" in ql:
            as_of = iso_utc(ref_now - timedelta(days=1))
        elif "last week" in ql:
            as_of = iso_utc(ref_now - timedelta(days=7))
        elif "last month" in ql:
            as_of = iso_utc(ref_now - timedelta(days=30))

    if as_of and intent == "current":
        intent = "as_of"

    # 3. Context extraction (env, region)
    context: dict[str, str] = {}
    m_env = _ENV_RE.search(q)
    if m_env:
        env_val = m_env.group(1).lower()
        if env_val == "production":
            env_val = "prod"
        elif env_val == "development":
            env_val = "dev"
        context["env"] = env_val
    m_reg = _REGION_RE.search(q)
    if m_reg:
        reg_val = (m_reg.group(1) or m_reg.group(2) or "").lower()
        if reg_val:
            context["region"] = reg_val

    # 4. Subject extraction (match longest known entity or configured alias)
    candidates: list[str] = list(known_entities or [])
    for ent in getattr(entity_resolver, "_entities", {}).keys():
        if ent not in candidates:
            candidates.append(ent)
    # Also check raw configured/runtime aliases
    alias_pairs: list[tuple[str, str]] = [(c, c) for c in candidates]
    raw_aliases = getattr(entity_resolver, "_raw_aliases", None)
    if isinstance(raw_aliases, dict):
        for canon, al_list in raw_aliases.items():
            alias_pairs.append((canon, canon))
            for al in al_list:
                alias_pairs.append((al, canon))
    else:
        for canon in getattr(entity_resolver, "_forms", {}).keys():
            alias_pairs.append((canon, canon))
    # Sort longest first so "Server A2" matches before "Server A"
    subject: str | None = None
    for surface, canon in sorted(alias_pairs, key=lambda x: -len(x[0])):
        if re.search(rf"(?<!\w){re.escape(surface)}(?!\w)", q, re.I):
            subject = entity_resolver.resolve(canon).entity_id
            break
    if subject is None:
        # Check hyphenated/underscore service tokens like checkout-api, redis-cluster-eu
        for tok in re.findall(r"\b[a-zA-Z][a-zA-Z0-9_-]*[-_][a-zA-Z0-9_-]+\b", q):
            if tok.lower() not in {"read_only", "python_version", "db_port", "api_latency", "supports_plugin"}:
                subject = entity_resolver.resolve(tok).entity_id
                break

    # 5. Predicate extraction (match registered predicates & aliases, longest first)
    predicate: str | None = None
    pred_pairs: list[tuple[str, str]] = []
    for pname, spec in getattr(predicate_registry, "_specs", {}).items():
        pred_pairs.append((pname, pname))
        pred_pairs.append((pname.replace("_", " "), pname))
        for al in spec.aliases:
            pred_pairs.append((al, pname))
    for surface, canon in sorted(pred_pairs, key=lambda x: -len(x[0])):
        if re.search(rf"(?<!\w){re.escape(surface)}(?!\w)", q, re.I):
            predicate = canon
            break

    # Natural "who owns X" questions don't contain the literal alias "owner".
    if predicate is None and re.search(r"\bwho\s+(?:owns|maintains)\b", q, re.I):
        predicate = "owner" if "owner" in getattr(predicate_registry, "_specs", {}) else None

    return {
        "subject": subject,
        "predicate": predicate,
        "query": None if (subject or predicate) else q,
        "intent": intent,
        "as_of": as_of,
        "context": context or None,
    }
