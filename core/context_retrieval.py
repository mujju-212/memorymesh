"""Context-aware query rewriting & multi-turn coreference resolution (Pillar 5).

Resolves follow-up pronouns ("it", "its", "they", "their", "that project", "this service")
and scope-only ellipses ("and in staging?", "what about in prod?") using recent conversation
turns so standalone `ask()` and REST `/api/ask` maintain full thread continuity.
"""
from __future__ import annotations

import re
from typing import Any

_PRONOUN_SUBJECT_RE = re.compile(
    r"\b(it|its|they|their|them|he|his|she|her|that\s+(?:project|service|repo|app|system|server|team|company)|this\s+(?:project|service|repo|app|system|server|team|company)|the\s+same\s+(?:project|service|one))\b",
    re.I,
)

_SCOPE_FOLLOWUP_RE = re.compile(
    r"^\s*(?:and|what\s+about|how\s+about|check|same\s+for)\s+(?:in\s+)?(prod|production|staging|dev|development|eu|us|apac|yesterday|last\s+week|last\s+month|\d{4}-\d{2}-\d{2})\??\s*$",
    re.I,
)


def rewrite_query_with_history(
    question: str,
    *,
    parsed_current: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Rewrite a follow-up question using prior resolved turns when subject/predicate is elliptical.

    Each item in `history` may contain:
      {"question": str, "subject": str | None, "predicate": str | None, "context": dict | None}
    """
    q = question.strip()
    turns = list(history or [])
    if not turns:
        return {
            "original_query": q,
            "rewritten_query": q,
            "rewritten": False,
            "inherited_subject": None,
            "inherited_predicate": None,
        }

    # Find most recent turn with a resolved subject (and predicate)
    last_subject: str | None = None
    last_predicate: str | None = None
    for turn in reversed(turns):
        if last_subject is None and turn.get("subject"):
            last_subject = str(turn["subject"])
        if last_predicate is None and turn.get("predicate"):
            last_predicate = str(turn["predicate"])
        if last_subject and last_predicate:
            break

    if not last_subject:
        return {
            "original_query": q,
            "rewritten_query": q,
            "rewritten": False,
            "inherited_subject": None,
            "inherited_predicate": None,
        }

    # Case 1: Pure scope/time follow-up ("and in staging?", "what about 2026-01-15?")
    if parsed_current.get("subject") is None and _SCOPE_FOLLOWUP_RE.match(q):
        pred_part = f" {last_predicate.replace('_', ' ')}" if last_predicate else ""
        rewritten = f"What is {last_subject}{pred_part} {q.rstrip('?')}?".strip()
        return {
            "original_query": q,
            "rewritten_query": rewritten,
            "rewritten": True,
            "inherited_subject": last_subject,
            "inherited_predicate": last_predicate if parsed_current.get("predicate") is None else None,
        }

    # Case 2: Explicit pronoun or anaphoric reference ("What is its database?", "Where does he work?")
    if parsed_current.get("subject") is None and _PRONOUN_SUBJECT_RE.search(q):
        def _replace(match: re.Match[str]) -> str:
            tok = match.group(1).lower()
            if tok in ("its", "their", "his", "her"):
                return f"{last_subject}'s"
            return last_subject

        rewritten = _PRONOUN_SUBJECT_RE.sub(_replace, q, count=1)
        return {
            "original_query": q,
            "rewritten_query": rewritten,
            "rewritten": True,
            "inherited_subject": last_subject,
            "inherited_predicate": None,
        }

    # Case 3: Short predicate-only follow-up with no subject ("What about the database?", "And the owner?")
    if (
        parsed_current.get("subject") is None
        and parsed_current.get("predicate") is not None
        and len(q.split()) <= 7
    ):
        rewritten = f"{q.rstrip('?')} for {last_subject}?"
        return {
            "original_query": q,
            "rewritten_query": rewritten,
            "rewritten": True,
            "inherited_subject": last_subject,
            "inherited_predicate": None,
        }

    return {
        "original_query": q,
        "rewritten_query": q,
        "rewritten": False,
        "inherited_subject": None,
        "inherited_predicate": None,
    }
