"""Secret scrubbing before episode storage (PRD §9.4 & §13)."""

from __future__ import annotations

import re

_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # PEM private key blocks (multiline)
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.S,
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # Truncated PEM private key blocks without an END footer
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:[\r\n]+[A-Za-z0-9+/=_-]+)*",
        ),
        "[REDACTED_PRIVATE_KEY]",
    ),
    # JWTs
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*\b"),
        "[REDACTED_JWT]",
    ),
    # GitHub tokens (classic PATs and fine-grained PATs)
    (re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "[REDACTED_GH_TOKEN]"),
    # GitHub OAuth / user-to-server / server-to-server / refresh tokens
    (re.compile(r"\b(?:gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"), "[REDACTED_GH_TOKEN]"),
    # Slack tokens
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]+\b"), "[REDACTED_SLACK_TOKEN]"),
    # AWS access key id (AKIA long-term and ASIA temporary STS keys)
    (re.compile(r"\bA[KS]IA[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    # AWS secret access key (40-char base64-ish) in key=value or JSON context
    (
        re.compile(
            r"(?i)([\"']?AWS_SECRET_ACCESS_KEY[\"']?\s*[:=]\s*['\"]?)[A-Za-z0-9/+=]{40}(?![A-Za-z0-9/+=])"
        ),
        r"\1[REDACTED]",
    ),
    # Connection strings: scheme://user:pass@host -> scheme://[REDACTED]@host
    # Allow empty username (redis://:pass@host) and '@' in password (mongodb+srv://user:p@ss@host).
    # Require ':pass' so passwordless URLs like ssh://git@github.com/org/repo.git are preserved.
    (
        re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s@/:]*:[^\s/]+@"),
        r"\1[REDACTED]@",
    ),
    (re.compile(r"(?i)\b(authorization\s*:\s*basic\s+)[A-Za-z0-9+/=-]{8,}"), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._+/=-]{8,}"), r"\1[REDACTED_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{33,40}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(?:[psr]k)_(?:live|test)_[0-9A-Za-z]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bSG\.[0-9A-Za-z_-]{16,}\.[0-9A-Za-z_-]{16,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bhf_[0-9A-Za-z]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bnpm_[0-9A-Za-z]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bpypi-[0-9A-Za-z_-]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"), "[REDACTED_API_KEY]"),
    # Generic key=value / "key": "value" (JSON) forms for secret-ish keys
    (
        re.compile(
            r"(?i)([\"']?(?:[a-z0-9_-]*?(?:password|passwd|client[_-]?secret|secret(?:[_-]?key)?|api[_-]?key|token))[\"']?)"
            r"\s*[:=]\s*(?:['\"](?!\[REDACTED)[^\s'\"]{6,}['\"]|(?!\[REDACTED)[^\s'\",}]{5,}[^\s'\",}.;)])"
        ),
        r"\1=[REDACTED]",
    ),
]


def scrub_secrets(text: str) -> str:
    """Redact common credentials and API keys from raw text before storing an episode."""
    cleaned = text
    for pat, repl in _SECRET_PATTERNS:
        cleaned = pat.sub(repl, cleaned)
    return cleaned
