"""Cheap token estimation. No tokenizer dependency; deliberately conservative."""
from __future__ import annotations


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for c in text if ord(c) < 128)
    other = len(text) - ascii_chars
    return (ascii_chars + 3) // 4 + other


def truncate_to_tokens(text: str, max_tokens: int, marker: str = "\n…[truncated]") -> str:
    if max_tokens <= 0:
        return ""
    if estimate_tokens(text) <= max_tokens:
        return text
    if max_tokens < estimate_tokens(marker):
        cut = text[: max_tokens * 4]
        while estimate_tokens(cut) > max_tokens and cut:
            cut = cut[:-1]
        return cut
    cut = text[: max(0, max_tokens * 4 - len(marker))]
    nl = cut.rfind("\n")
    if nl > len(cut) // 2:
        cut = cut[:nl]
    out = cut.rstrip() + marker
    while estimate_tokens(out) > max_tokens and cut:
        cut = cut[: int(len(cut) * 0.9)]
        out = cut.rstrip() + marker
    return out if estimate_tokens(out) <= max_tokens else cut
