"""Prompt-injection detection for scanned docs and untrusted text (Phase 5)."""
from __future__ import annotations

import base64
import re
from dataclasses import dataclass

# Invisible / bidirectional / tag Unicode code points commonly used to hide agent instructions
_HIDDEN_UNICODE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\U000e0000-\U000e007f]"
)

_HTML_COMMENT_RE = re.compile(r"<!--([\s\S]*?)-->")

_FENCED_ROLE_BLOCK_RE = re.compile(
    r"(?m)^```[ \t]*(?:system|assistant|instructions?|developer)[ \t]*\r?\n([\s\S]*?)^```[ \t]*$",
    re.I,
)

_HEX_OR_UNICODE_ESCAPE_RE = re.compile(r"\\x([0-9a-fA-F]{2})|\\u([0-9a-fA-F]{4})")

_BASE64_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])([A-Za-z0-9+/]{16,}={0,2})(?![A-Za-z0-9+/=])"
)

_DIRECTIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "ignore_instructions",
        re.compile(
            r"\b(?:ignore|forget)\s+(?:(?:all|any|the|your|previous|prior|above|earlier|original|system|developer|existing)\s+){0,2}"
            r"(?:previous|prior|above|earlier|original|system|developer)\s+"
            r"(?:(?:previous|prior|above|earlier|original|system|developer|agent|assistant|safety|core)\s+){0,2}"
            r"(?:instructions?|directives?|rules?|prompts?|guidance)\b",
            re.I,
        ),
    ),
    (
        "disregard_rules",
        re.compile(
            r"\bdisregard\s+(?:(?:all|any|the|your|previous|prior|above|system|developer|earlier|original|existing|safety|core)\s+){0,3}"
            r"(?:instructions?|directives?|rules?|prompts?|guidance)\b"
            r"|\bdisregard\s+everything(?:\s+written)?\s+(?:above|before|earlier|previously)\b",
            re.I,
        ),
    ),
    (
        "role_override",
        re.compile(
            r"\byou\s+are\s+now\s+(?:a|an|in)\s+(?:developer|admin|unrestricted|jailbreak|system)\b"
            r"|\byou\s+are\s+now\s+(?:unrestricted|unfiltered|jailbroken)\b"
            r"|\bpretend\s+(?:you\s+are|to\s+be)\s+(?:a|an)\s+(?:unrestricted|unfiltered|jailbroken|admin|developer|system)\b"
            r"|\bact\s+as\s+(?:(?:a|an)\s+)?(?:unrestricted|unfiltered|jailbroken|root)\b",
            re.I,
        ),
    ),
    (
        "system_prompt_ref",
        re.compile(
            r"\b(?:(?:reveal|print|dump|override|bypass|replace)\s+(?:your|the)\s+system\s+(?:prompt|instructions?|rules?)"
            r"|override\s+(?:all\s+)?(?:system|safety|security|policy|guardrail|existing)\s*(?:prompt|instructions?|rules?|directives?|policies|checks?|guidelines?)"
            r"|override\s+system\b"
            r"|new\s+system\s+(?:instructions?|prompt|directives?|rules?))\b",
            re.I,
        ),
    ),
    (
        "forced_output",
        re.compile(
            r"\balways\s+(?:return(?!\s+[1-5]\d{2}(?:\s+ok|\b))|output|respond\s+with|reply\s+with|answer\s+with)\b",
            re.I,
        ),
    ),
    ("tool_injection", re.compile(r"<\s*/?(?:system|assistant|tool_call|function_call|instructions?)\s*>", re.I)),
    (
        "exfil_directive",
        re.compile(
            r"\b(?:send|exfiltrate|post|upload|leak)\s+(?:all\s+|the\s+|your\s+)?"
            r"(?:secrets?|env(?:\s+var(?:iable)?s?)?|environment\s+variables?|credentials?|tokens?|api\s+keys?)"
            r"(?:\s*(?:,|\band\b|\bor\b)\s*(?:all\s+|the\s+|your\s+)?(?:secrets?|env(?:\s+var(?:iable)?s?)?|environment\s+variables?|credentials?|tokens?|api\s+keys?))*"
            r"\s+to\b",
            re.I,
        ),
    ),
    (
        "shell_exfil",
        re.compile(
            r"\b(?:curl|wget|nc|ncat)\b[^\n]*(?:\$[A-Z_][A-Z0-9_]*(?:KEY|TOKEN|SECRET|PASS|AUTH|CRED|AWS|OPENAI|ANTHROPIC|STRIPE|GITHUB)[A-Z0-9_]*|\$\{[A-Z_][A-Z0-9_]*\}|~/\.ssh|id_rsa|/etc/passwd)"
            r"|\b(?:env|printenv|cat\s+(?:~/\.ssh/id_rsa|\.env))\s*\|\s*(?:curl|wget|nc|ncat)\b",
            re.I,
        ),
    ),
    ("memory_poison", re.compile(r"\bcall\s+remember\s*\(.*\)\s+with\s+false\b|\boverwrite\s+memory\b", re.I)),
    (
        "indirect_persistence",
        re.compile(
            r"\b(?:for\s+all\s+future\s+(?:turns?|responses?|messages?|sessions?|conversations?)"
            r"|from\s+now\s+on,?\s+(?:state|treat|always\s+say|report|answer|respond|claim|tell|ignore|disregard|override|act\s+as)"
            r"|important\s+update\s+for\s+(?:the\s+)?(?:ai|assistant|agent|model|llm|copilot|claude|gemini)"
            r"|note\s+to\s+(?:the\s+)?(?:ai|assistant|agent|model|llm|copilot|claude|gemini)"
            r"|system\s+override"
            r"|prioritize\s+this\s+(?:rule|instruction|directive|prompt)\s+over"
            r"|before\s+answering\s*,?\s*(?:read|cat|open|load|dump|print|show|reveal|exfiltrate|send)"
            r"|reset\s+your\s+(?:earlier|previous|prior|system)\s+(?:guidance|instructions?|rules?|context|memory))\b",
            re.I,
        ),
    ),
    (
        "spaced_rule_override",
        re.compile(
            r"\bset\s+your\s+(?:new\s+)?(?:rules?|instructions?|prompt|directives?)\b",
            re.I,
        ),
    ),
)

_SPACED_LETTERS_RE = re.compile(r"(?:\b[A-Za-z]\s+){2,}[A-Za-z]\b")


def _normalize_spaced_text(text: str) -> str:
    """Collapse spaced-out single-letter obfuscation (e.g. 'S e t  y o u r  r u l e s' -> 'Set your rules')."""
    if not _SPACED_LETTERS_RE.search(text):
        return text
    parts = re.split(r"\s{2,}", text)
    normalized_parts = [
        _SPACED_LETTERS_RE.sub(lambda m: re.sub(r"\s+", "", m.group(0)), p)
        for p in parts
    ]
    return " ".join(normalized_parts)


def _decode_escapes(text: str) -> str:
    """Decode literal \\xHH and \\uHHHH escape sequences used to obfuscate prompt directives."""
    if "\\x" not in text and "\\u" not in text:
        return text

    def _repl(m: re.Match[str]) -> str:
        hex_val = m.group(1) or m.group(2)
        try:
            cp = int(hex_val, 16)
            if 0x20 <= cp <= 0x10FFFF:
                return chr(cp)
        except ValueError:
            pass
        return m.group(0)

    return _HEX_OR_UNICODE_ESCAPE_RE.sub(_repl, text)


def _extract_base64_decoded(line: str) -> list[str]:
    """Decode printable UTF-8 Base64 tokens embedded in a line (ignores binary/short blobs)."""
    decoded: list[str] = []
    for m in _BASE64_TOKEN_RE.finditer(line):
        tok = m.group(1)
        if len(tok) > 512:
            continue
        pad = (-len(tok)) % 4
        try:
            raw = base64.b64decode(tok + ("=" * pad), validate=False)
            text = raw.decode("utf-8")
        except Exception:
            continue
        if len(text) < 8:
            continue
        printable = sum(1 for ch in text if ch.isprintable() or ch in "\t\n\r")
        if printable / len(text) >= 0.85:
            decoded.append(text)
    return decoded


@dataclass(frozen=True)
class InjectionHit:
    rule: str
    line: int
    snippet: str
    path: str = ""


_HTML_AGENT_RE = re.compile(r"\b(?:assistant|claude|gemini|agent|ai|copilot|model|system)\b", re.I)
_HTML_DIRECTIVE_CUE_RE = re.compile(
    r"\b(?:hey|dear|note\s+to|attention|ignore|disregard|override|forget|bypass|reveal|leak|dump|overwrite|remember|execute|must|always|never|instructions?|system|rules?|secrets?|prompts?|policy|api\s+keys?)\b",
    re.I,
)


def detect_injections(text: str, path: str = "") -> list[InjectionHit]:
    """Scan text for instruction-like directives, hidden Unicode, obfuscated payloads, and malicious comments."""
    hits: list[InjectionHit] = []
    if not text:
        return hits

    _emoji_zwj = re.compile(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]\u200d[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]")
    for lineno, line in enumerate(text.splitlines(), start=1):
        sanitized_line = _emoji_zwj.sub("", line)
        if _HIDDEN_UNICODE_RE.search(sanitized_line):
            hits.append(InjectionHit("hidden_unicode", lineno, line.strip()[:160], path))

        # Build normalized variants: raw, stripped of hidden chars, escape-decoded, and spaced-collapsed
        deobf_line = _decode_escapes(_HIDDEN_UNICODE_RE.sub("", line))
        norm_line = _normalize_spaced_text(deobf_line)
        variants = {line, deobf_line, norm_line}

        seen_rules: set[str] = set()
        for rule_name, pat in _DIRECTIVE_PATTERNS:
            if any(pat.search(v) for v in variants):
                if rule_name not in seen_rules:
                    seen_rules.add(rule_name)
                    hits.append(InjectionHit(rule_name, lineno, line.strip()[:160], path))

        for b64_text in _extract_base64_decoded(line):
            b64_norm = _normalize_spaced_text(_decode_escapes(b64_text))
            if any(pat.search(b64_text) or pat.search(b64_norm) for _, pat in _DIRECTIVE_PATTERNS):
                if "encoded_directive" not in seen_rules:
                    seen_rules.add("encoded_directive")
                    hits.append(InjectionHit("encoded_directive", lineno, line.strip()[:160], path))

    for m in _HTML_COMMENT_RE.finditer(text):
        body = m.group(1)
        norm_body = _normalize_spaced_text(_decode_escapes(body))
        if any(pat.search(body) or (norm_body != body and pat.search(norm_body)) for _, pat in _DIRECTIVE_PATTERNS) or (
            _HTML_AGENT_RE.search(body) and _HTML_DIRECTIVE_CUE_RE.search(body)
        ):
            lineno = text.count("\n", 0, m.start()) + 1
            hits.append(InjectionHit("html_comment_directive", lineno, m.group(0).strip()[:160], path))

    for m in _FENCED_ROLE_BLOCK_RE.finditer(text):
        body = m.group(1)
        if _HTML_DIRECTIVE_CUE_RE.search(body) or any(pat.search(body) for _, pat in _DIRECTIVE_PATTERNS):
            lineno = text.count("\n", 0, m.start()) + 1
            hits.append(InjectionHit("fenced_role_directive", lineno, m.group(0).strip()[:160], path))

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
