"""Secret scrubbing before episode storage (PRD §9.4 & §13)."""

from __future__ import annotations

import re

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._-]{16,}\b"), r"\1[REDACTED_TOKEN]"),
    (
        re.compile(r"(?i)\b(password|passwd|secret|api_key|token)\s*[:=]\s*['\"]?([^\s'\"]{6,})['\"]?"),
        r"\1=[REDACTED]",
    ),
]


def scrub_secrets(text: str) -> str:
    """Redact common credentials and API keys from raw text before storing an episode."""
    cleaned = text
    for pat, repl in _SECRET_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned
