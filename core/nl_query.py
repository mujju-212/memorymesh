"""Deterministic natural-language query parser for `memorymesh ask`."""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import iso_utc
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.scope import parse_subject

_MONTHS = {m.lower(): i for i, m in enumerate(calendar.month_name) if m}
_MONTHS.update({m.lower(): i for i, m in enumerate(calendar.month_abbr) if m})

_ENV_RE = re.compile(r"\b(?:in\s+)?(prod|production|staging|dev|development)\b", re.I)
_REGION_RE = re.compile(
    r"\bregion[=:]\s*([a-z0-9-]+)\b"
    r"|\bregion\s+((?:us|eu|ap|sa|ca|me|af|il|cn)-(?:east|west|north|south|central|northeast|southeast|northwest|southwest)-\d[a-z]?|eu|us|apac|emea|latam|uk|in|de|jp)\b"
    r"|\b(eu|us|apac)\b",
    re.I,
)
_ISO_DATE_RE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_MONTH_NAMES_PAT = "|".join(sorted(_MONTHS.keys(), key=len, reverse=True))
_MONTH_YEAR_RE = re.compile(
    rf"\b(?:in|on|as\s+of|during|around|before|since)\s+({_MONTH_NAMES_PAT})(?:\s+(\d{{1,2}}),?)?(?:\s+(\d{{4}}))?\b",
    re.I,
)
_RANGE_MONTH_RE = re.compile(
    r"\bbetween\s+([A-Za-z]{3,9})(?:\s+(\d{4}))?\s+and\s+([A-Za-z]{3,9})(?:\s+(\d{4}))?\b",
    re.I,
)
_HISTORY_CUES = (
    "history",
    "timeline",
    "evolution",
    "evolved",
    "evolve",
    "historically",
    "changed over time",
    "all versions",
    "across commits",
    "across branches",
    "superseded",
    "over time",
)


def parse_nl_query(
    question: str,
    entity_resolver: EntityResolver,
    predicate_registry: PredicateRegistry,
    known_entities: list[str] | None = None,
    now: datetime | None = None,
    active_subject: str | None = None,
) -> dict[str, Any]:
    """Parse a plain-English question into structured MemoryMesh `recall()` arguments."""
    q = question.strip()
    ql = q.lower()
    ref_now = now or datetime.now(timezone.utc)

    # 1. Intent detection
    intent = "current"
    if any(w in ql for w in _HISTORY_CUES) or _RANGE_MONTH_RE.search(q):
        intent = "history"
    elif any(w in ql for w in ("dispute", "conflict", "contradict", "disagree")):
        intent = "disputes"
    elif any(w in ql for w in ("impact", "depend", "cascade", "broken", "break", "affected", "importers")):
        intent = "impact"

    # Extract explicit file path if present (e.g. backend/utils/database.py)
    m_file = re.search(r"\b([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+\.[A-Za-z0-9]+)\b", q)
    target_file: str | None = m_file.group(1) if m_file else None
    q_for_pred = q.replace(target_file, " ") if target_file else q

    # 2. Temporal extraction (as_of)
    as_of: str | None = None
    m_iso = _ISO_DATE_RE.search(q)
    if m_iso:
        as_of = f"{m_iso.group(1)}T12:00:00Z"
    elif not _RANGE_MONTH_RE.search(q):
        m_my = _MONTH_YEAR_RE.search(q)
        if m_my:
            mon_str = m_my.group(1).lower()
            day_raw = m_my.group(2)
            year_raw = m_my.group(3)
            mon = _MONTHS.get(mon_str)
            if mon:
                year = int(year_raw) if year_raw else ref_now.year
                day = int(day_raw) if day_raw else 15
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
        reg_val = (m_reg.group(1) or m_reg.group(2) or m_reg.group(3) or "").lower()
        if reg_val:
            context["region"] = reg_val

    # 4. Subject extraction (match longest known entity or configured alias)
    candidates: list[str] = list(known_entities or [])
    for ent in getattr(entity_resolver, "_entities", {}).keys():
        if ent not in candidates:
            candidates.append(ent)
    # Also check raw configured/runtime aliases and unqualified local names of scoped entities
    alias_pairs: list[tuple[str, str]] = []
    for c in candidates:
        alias_pairs.append((c, c))
        parsed_c = parse_subject(c)
        if parsed_c is not None:
            if parsed_c.owner_id:
                owner_canon = f"{parsed_c.kind}:{parsed_c.owner_id}"
                alias_pairs.append((parsed_c.owner_id, owner_canon))
            surface = parsed_c.local if parsed_c.local else parsed_c.owner_id
            if surface and surface != c:
                alias_pairs.append((surface, c))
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
    matched_surface: str | None = None
    for surface, canon in sorted(alias_pairs, key=lambda x: -len(x[0])):
        if re.search(rf"(?<!\w){re.escape(surface)}(?!\w)", q, re.I):
            subject = entity_resolver.resolve(canon).entity_id
            matched_surface = surface
            break
    if subject is None:
        # Check hyphenated/underscore service tokens like checkout-api, redis-cluster-eu
        for tok in re.findall(r"\b[a-zA-Z][a-zA-Z0-9_-]*[-_][a-zA-Z0-9_-]+\b", q):
            if tok.lower() not in {"read_only", "python_version", "db_port", "api_latency", "supports_plugin"}:
                subject = entity_resolver.resolve(tok).entity_id
                matched_surface = tok
                break
    if subject is None and active_subject and re.search(
        r"\b(?:its|it's|their|that\s+service|this\s+service|that\s+app|the\s+service)\b",
        q,
        re.I,
    ):
        subject = entity_resolver.resolve(active_subject).entity_id
    if matched_surface:
        q_for_pred = re.sub(rf"(?<!\w){re.escape(matched_surface)}(?!\w)", " ", q_for_pred, flags=re.I)

    # 5. Predicate extraction (match registered predicates & aliases, longest first; support multi-part)
    matched_predicates: list[str] = []
    pred_pairs: list[tuple[str, str]] = []
    for pname, spec in getattr(predicate_registry, "_specs", {}).items():
        pred_pairs.append((pname, pname))
        pred_pairs.append((pname.replace("_", " "), pname))
        for al in spec.aliases:
            pred_pairs.append((al, pname))
    if not (intent == "impact" and target_file):
        occupied_spans: list[tuple[int, int]] = []
        found_spans: list[tuple[int, str]] = []
        for surface, canon in sorted(pred_pairs, key=lambda x: -len(x[0])):
            for m in re.finditer(rf"(?<!\w){re.escape(surface)}(?!\w)", q_for_pred, re.I):
                s, e = m.start(), m.end()
                if any(not (e <= os_ or s >= oe) for os_, oe in occupied_spans):
                    continue
                occupied_spans.append((s, e))
                found_spans.append((s, canon))
                break
        for _, canon in sorted(found_spans, key=lambda x: x[0]):
            if canon not in matched_predicates:
                matched_predicates.append(canon)
    predicate: str | None = matched_predicates[0] if matched_predicates else None

    # Natural conversational phrasing that may not contain literal predicate names
    specs = getattr(predicate_registry, "_specs", {})
    if predicate is None:
        if re.search(r"\bwho\s+(?:owns|maintains)\b", q, re.I) and "owner" in specs:
            predicate = "owner"
        elif re.search(r"\bwhere\s+(?:does|did)\b.*\bwork\b|\bwhich\s+company\b", q, re.I) and "works_at" in specs:
            predicate = "works_at"
        elif re.search(r"\bwhat\s+does\b.*\bprefer\b", q, re.I) and "prefers" in specs:
            predicate = "prefers"
        elif re.search(r"\bwhere\s+(?:does|did|is|was)\b.*\b(?:live|based)\b", q, re.I) and "location" in specs:
            predicate = "location"
        if predicate is not None:
            matched_predicates = [predicate] 

    _stop = {
        "what", "which", "who", "where", "when", "does", "did", "do", "is", "are", "was", "were",
        "use", "uses", "used", "using", "the", "a", "an", "in", "on", "of", "for", "to", "and", "or",
        "currently", "now", "method", "type", "kind", "show", "tell", "me", "about", "files", "change", "if", "i",
    }
    topic_terms: list[str] = []
    if subject and predicate is None and intent in {"current", "as_of"}:
        subj_toks = set(re.findall(r"[a-z0-9]+", subject.lower()))
        month_toks = set(_MONTHS.keys())
        for tok in re.findall(r"[a-z0-9]+", q_for_pred.lower()):
            if (
                len(tok) >= 3
                and tok not in _stop
                and tok not in subj_toks
                and tok not in month_toks
                and not tok.isdigit()
                and tok not in topic_terms
            ):
                topic_terms.append(tok)

    return {
        "subject": subject,
        "predicate": predicate,
        "predicates": matched_predicates or None,
        "query": None if (subject or target_file) else q,
        "intent": intent,
        "as_of": as_of,
        "context": context or None,
        "target_file": target_file,
        "topic_terms": topic_terms or None,
    }
