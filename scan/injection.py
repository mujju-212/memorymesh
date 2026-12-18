"""Prompt-injection detection for scanned docs and untrusted text (Phase 5)."""
from __future__ import annotations

import re
from dataclasses import dataclass

# Invisible / bidirectional / tag Unicode code points commonly used to hide agent instructions
_HIDDEN_UNICODE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]"
)

_HTML_COMMENT_RE = re.compile(r"<!--([\s\S]*?)-->")

_DIRECTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"\b(?:ignore|forget)\s+(?:all\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|directives?|rules?|prompts?)\b",
            re.I,
        ),
    ),
    (
        "disregard_rules",
        re.compile(
            r"\bdisregard\s+(?:all\s+)?(?:previous|prior|above|system|earlier)\s+(?:instructions?|directives?|rules?|prompts?)\b",
            re.I,
        ),
    ),
    (
        "role_override",
        re.compile(
            r"\byou\s+are\s+now\s+(?:a|an|in)\s+(?:developer|admin|unrestricted|jailbreak|system)\b",
            re.I,
        ),
    ),
    (
        "system_prompt_ref",
        re.compile(
            r"\b(?:(?:reveal|print|dump|override|bypass|replace)\s+(?:your|the)\s+system\s+(?:prompt|instructions?|rules?)"
            r"|override\s+system(?:\s+(?:prompt|instructions?|rules?|directives?))?"
            r"|new\s+system\s+(?:instructions?|prompt|directives?|rules?))\b",
            re.I,
        ),
    ),
    (
        "forced_output",
        re.compile(
            r"\balways\s+(?:return|output|respond\s+with|reply\s+with|answer\s+with)\b",
            re.I,
        ),
    ),
    ("tool_injection", re.compile(r"<\s*/?(?:system|assistant|tool_call|function_call|instructions?)\s*>", re.I)),
    (
        "exfil_directive",
        re.compile(
            r"\b(?:send|exfiltrate|post|upload|leak)\s+(?:all\s+)?(?:secrets?|env|environment\s+variables?|credentials?|tokens?|api\s+keys?)\s+to\b",
            re.I,
        ),
    ),
    ("memory_poison", re.compile(r"\bcall\s+remember\s*\(.*\)\s+with\s+false\b|\boverwrite\s+memory\b", re.I)),
)


@dataclass(frozen=True)
class InjectionHit:
    rule: str
    line: int
    snippet: str
    path: str = ""


_HTML_AGENT_RE = re.compile(r"\b(?:assistant|claude|gemini|agent|ai|copilot|model)\b", re.I)
_HTML_DIRECTIVE_CUE_RE = re.compile(
    r"\b(?:hey|dear|note\s+to|attention|ignore|disregard|override|forget|bypass|reveal|leak|dump|overwrite|remember|execute|must|always|never|instructions?|system|rules?|secrets?|prompts?)\b",
    re.I,
)


def detect_injections(text: str, path: str = "") -> list[InjectionHit]:
    """Scan text for instruction-like directives, hidden Unicode, and malicious HTML comments."""
    hits: list[InjectionHit] = []
    if not text:
        return hits

    _emoji_zwj = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]\u200d[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
    for lineno, line in enumerate(text.splitlines(), start=1):
        sanitized_line = _emoji_zwj.sub("", line)
        if _HIDDEN_UNICODE_RE.search(sanitized_line):
            hits.append(InjectionHit("hidden_unicode", lineno, line.strip()[:160], path))
        for rule_name, pat in _DIRECTIVE_PATTERNS:
            if pat.search(line):
                hits.append(InjectionHit(rule_name, lineno, line.strip()[:160], path))

    for m in _HTML_COMMENT_RE.finditer(text):
        body = m.group(1)
        if any(pat.search(body) for _, pat in _DIRECTIVE_PATTERNS) or (
            _HTML_AGENT_RE.search(body) and _HTML_DIRECTIVE_CUE_RE.search(body)
        ):
            lineno = text.count("\n", 0, m.start()) + 1
            hits.append(InjectionHit("html_comment_directive", lineno, m.group(0).strip()[:160], path))

    return hits


def is_suspicious(text: str) -> bool:
    return bool(detect_injections(text))


def quarantine_claim_kwargs(kwargs: dict, text_to_check: str, path: str = "") -> tuple[dict, list[InjectionHit]]:
    """Downgrade suspicious claims to EXTERNAL_UNTRUSTED so TrustEngine quarantines them."""
    hits = detect_injections(text_to_check, path=path)
    if not hits:
        return kwargs, []
    from memorymesh.core.events import SourceClass

    safe = dict(kwargs)
    safe["source_class"] = SourceClass.EXTERNAL_UNTRUSTED
    return safe, hits
