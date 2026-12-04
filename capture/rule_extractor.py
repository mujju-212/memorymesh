"""Deterministic rule-based offline extractor with date anchoring and quote validation (PRD §9.4)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from memorymesh.core.events import EventType, ExtractionLabel, Role, ensure_utc, iso_utc

_HYPOTHETICAL_RE = re.compile(r"\b(maybe|perhaps|might|could|what if|suppose|if we|hypothetically)\b", re.I)
_CONDITIONAL_RE = re.compile(r"\bif\b", re.I)
_NEGATION_RE = re.compile(
    r"\b(does not|do not|don't|doesn't|did not|didn't|no longer|not supported|not use|"
    r"is not|isn't|are not|aren't|was not|wasn't|were not|weren't|"
    r"have not|haven't|has not|hasn't|will not|won't|would not|wouldn't|"
    r"could not|couldn't|should not|shouldn't|deprecated|without|never|cannot|can't)\b",
    re.I,
)
_FUTURE_RE = re.compile(r"\b(will|would|plan to|might|maybe|perhaps|if we)\b", re.I)
_CORRECTION_RE = re.compile(r"\b(correction|actually|was always|mistakenly|in fact)\b", re.I)
_UPDATE_RE = re.compile(r"\b(migrated to|upgraded to|changed to|moved to|switched to|now uses|now runs)\b", re.I)
_EXPLICIT_DATE_RE = re.compile(r"\bon\s+(\d{4}-\d{2}-\d{2})\b", re.I)
_QUARTER_RE = re.compile(r"\bin\s+Q([1-4])\s+(\d{4})\b", re.I)
_KNOWN_SUBJECT_LOOKAHEAD = (
    r"(?:Server\s+[A-Za-z0-9_-]+|srv_[a-zA-Z0-9_-]+|db-\d+|api-gateway|[A-Za-z0-9_-]+Plugin)\b"
)
_CLAUSE_SPLIT_RE = re.compile(
    rf"\s*;\s*|,\s+and\s+|\s+\band\b\s+(?={_KNOWN_SUBJECT_LOOKAHEAD})",
    re.I,
)
_TRAILING_PREP_RE = re.compile(r"\s+(?:in|on|at|for|with)$", re.I)

_PATTERNS: list[tuple[re.Pattern[str], str, ExtractionLabel]] = [
    # "Server A migrated to Python 3.12 in prod" / "Server A uses Python 3.10"
    (
        re.compile(
            r"\b(?P<subj>Server\s+[A-Za-z0-9_-]+|srv_[a-zA-Z0-9_-]+|db-\d+|api-gateway)\b.*?"
            r"\b(?:python(?:\s+version)?|py_version)\s*(?:is|runs|uses|migrated to|upgraded to|:)?\s*"
            r"v?(?P<val>\d+(?:\.\d+)*)",
            re.I,
        ),
        "python_version",
        ExtractionLabel.EXTRACTED,
    ),
    # "db-1 port is 5432"
    (
        re.compile(
            r"\b(?P<subj>Server\s+[A-Za-z0-9_-]+|db-\d+|api-gateway)\b.*?"
            r"\b(?:db_port|database port|port)\s*(?:is|:|=)?\s*(?P<val>\d{2,5})\b",
            re.I,
        ),
        "db_port",
        ExtractionLabel.EXTRACTED,
    ),
    # "api-gateway latency is 200ms"
    (
        re.compile(
            r"\b(?P<subj>api-gateway|Server\s+[A-Za-z0-9_-]+)\b.*?"
            r"\b(?:api_latency|latency)\s*(?:is|:|=)?\s*(?P<val>\d+(?:\.\d+)?\s*(?:ms|s|sec))\b",
            re.I,
        ),
        "api_latency",
        ExtractionLabel.EXTRACTED,
    ),
    # "Server A owned by Platform" / "owner is Alice"
    (
        re.compile(
            r"\b(?P<subj>Server\s+[A-Za-z0-9_-]+|db-\d+|api-gateway)\b.*?"
            r"\b(?:owned by|owner(?:\s+is)?)\s+(?P<val>[A-Za-z0-9_-]+(?:\s+[A-Za-z0-9_-]+)?)",
            re.I,
        ),
        "owner",
        ExtractionLabel.INFERRED_STRONG,
    ),
    # "LegacyPlugin is supported on Server A"
    (
        re.compile(
            r"\b(?P<val>[A-Za-z0-9_-]+Plugin)\s+(?:is\s+)?supported\s+on\s+"
            r"(?P<subj>Server\s+[A-Za-z0-9_-]+)",
            re.I,
        ),
        "supports_plugin",
        ExtractionLabel.EXTRACTED,
    ),
]


def _extract_context(text: str) -> dict[str, str]:
    ctx: dict[str, str] = {}
    low = text.lower()
    if re.search(r"\bprod(?:uction)?\b", low):
        ctx["env"] = "prod"
    elif re.search(r"\bstaging\b", low):
        ctx["env"] = "staging"
    elif re.search(r"\bdev(?:elopment)?\b", low):
        ctx["env"] = "dev"
    if "batch-worker" in low:
        ctx["service"] = "batch-worker"
    return ctx


def _resolve_time_phrase(text: str, occurred_at: datetime) -> tuple[datetime, bool, datetime | None]:
    m_date = _EXPLICIT_DATE_RE.search(text)
    if m_date:
        dt = ensure_utc(f"{m_date.group(1)}T00:00:00Z")
        return dt, True, None

    m_q = _QUARTER_RE.search(text)
    if m_q:
        q = int(m_q.group(1))
        yr = int(m_q.group(2))
        start_m = (q - 1) * 3 + 1
        start = ensure_utc(f"{yr:04d}-{start_m:02d}-01T00:00:00Z")
        end_m = start_m + 3
        end_yr = yr + (1 if end_m > 12 else 0)
        end_m = ((end_m - 1) % 12) + 1
        end = ensure_utc(f"{end_yr:04d}-{end_m:02d}-01T00:00:00Z")
        return start, True, end

    if re.search(r"\byesterday\b", text, re.I):
        return occurred_at - timedelta(days=1), True, None

    return occurred_at, False, None


def extract_claims_rule_based(
    text: str,
    occurred_at: datetime | str,
    role: Role = Role.DOCUMENT,
) -> list[dict[str, Any]]:
    """Extract structured candidate assertions from text without LLM calls."""
    if role == Role.ASSISTANT:
        return []

    try:
        occ = ensure_utc(occurred_at)
    except (ValueError, TypeError):
        occ = datetime.now(timezone.utc)
    results: list[dict[str, Any]] = []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if s.strip()]

    for sent in sentences:
        # Drop questions, hypotheticals, conditionals, negations, and future statements (PRD §9.4)
        if (
            sent.endswith("?")
            or _HYPOTHETICAL_RE.search(sent)
            or _CONDITIONAL_RE.search(sent)
            or _NEGATION_RE.search(sent)
            or _FUTURE_RE.search(sent)
        ):
            continue

        ev_type = EventType.STATE
        if _CORRECTION_RE.search(sent):
            ev_type = EventType.CORRECTION
        elif _UPDATE_RE.search(sent):
            ev_type = EventType.UPDATE

        try:
            vf, vf_explicit, vt = _resolve_time_phrase(sent, occ)
        except (ValueError, TypeError, OverflowError):
            # Invalid/unparseable date phrase: fall back to occurred_at, not explicit
            vf, vf_explicit, vt = occ, False, None
        sent_ctx = _extract_context(sent)

        clauses = [c.strip() for c in _CLAUSE_SPLIT_RE.split(sent) if c.strip()]
        for clause in clauses:
            clause_ctx = _extract_context(clause)
            ctx = {**sent_ctx, **clause_ctx} if clause_ctx else sent_ctx
            for pat, pred, label in _PATTERNS:
                for m in pat.finditer(clause):
                    subj = " ".join(m.group("subj").split())
                    val = " ".join(m.group("val").strip(".,;").split())
                    if pred == "owner":
                        val = _TRAILING_PREP_RE.sub("", val).strip()
                    results.append(
                        {
                            "subject": subj,
                            "predicate": pred,
                            "value": val,
                            "context": ctx,
                            "event_type": ev_type.value,
                            "valid_from": iso_utc(vf),
                            "valid_from_explicit": vf_explicit,
                            "valid_to": iso_utc(vt) if vt else None,
                            "extraction_label": label.value,
                            "quote": sent,
                            "assertion": True,
                            "extractor_version": "rule-v1",
                        }
                    )

    return results
