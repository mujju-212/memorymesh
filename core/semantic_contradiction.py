"""Cross-predicate & free-text semantic contradiction engine + post-generation draft verifier.

Layers on top of MemoryMesh's deterministic structured conflict ladder (`core/policy.py`)
without modifying or slowing down same-predicate resolution:
  1. Negation / prohibition clash detection across different predicates on the same entity
     (e.g., `auth_policy = "no cookies"` vs. `session_storage = "HTTP-only cookies"`).
  2. Domain mutual-exclusion antonym detection across predicates with overlapping scope
     (e.g., `sync_mode = "offline-only"` vs. `telemetry = "streams to cloud"`).
  3. Optional pluggable NLI / LLM judge callback (`nli_fn`) for deep semantic entailment checks.
  4. Post-generation self-contradiction verifier (`verify_draft_against_memory`) to catch
     LLM output sentences that contradict ACTIVE MemoryMesh beliefs before reaching the user.
"""
from __future__ import annotations

import re
from typing import Any, Callable

# Explicit negation / prohibition triggers
_NEG_PATTERNS = [
    re.compile(r"\b(?:no|zero|without|never|forbid(?:s|den)?|prohibit(?:s|ed)?|ban(?:s|ned)?|disable(?:d)?|disallow(?:s|ed)?|avoid(?:s|ed)?)\s+([a-z0-9][a-z0-9_-]*(?:\s+[a-z0-9][a-z0-9_-]*)?)", re.I),
    re.compile(r"\b(?:do\s+not|don't|does\s+not|doesn't|must\s+not|mustn't|cannot|can't)\s+(?:use|store|log|allow|enable|send|keep|save)\s+([a-z0-9][a-z0-9_-]*(?:\s+[a-z0-9][a-z0-9_-]*)?)", re.I),
]

_STOP_NOUNS = {
    "the", "a", "an", "any", "all", "some", "this", "that", "these", "those",
    "in", "on", "at", "to", "for", "of", "by", "with", "from", "is", "are", "be",
    "more", "longer", "used", "using", "allowed", "enabled", "stored", "data",
}

# Curated mutually exclusive domain polarity pairs (left set clashes with right set)
_MUTUAL_EXCLUSIONS: list[tuple[set[str], set[str], str]] = [
    ({"offline-only", "offline only", "air-gapped", "local-only", "local only", "zero telemetry", "no telemetry"},
     {"streams to cloud", "cloud sync", "cloud telemetry", "uploads to cloud", "sends telemetry", "remote telemetry"},
     "offline_vs_cloud"),
    ({"public", "publicly accessible", "open access", "unauthenticated"},
     {"private", "internal-only", "internal only", "private-only", "authenticated-only", "restricted"},
     "public_vs_private"),
    ({"read-only", "read only", "readonly", "immutable"},
     {"read-write", "read write", "writable", "mutable"},
     "readonly_vs_writable"),
    ({"stateless"},
     {"stateful", "server-side sessions", "session cookies"},
     "stateless_vs_stateful"),
    ({"plaintext", "unencrypted", "plain text"},
     {"encrypted", "e2e encrypted", "aes-256", "tls-only"},
     "plaintext_vs_encrypted"),
    ({"deprecated", "decommissioned", "retired", "disabled", "sunset"},
     {"active", "enabled", "production default", "primary"},
     "deprecated_vs_active"),
]


def _contexts_overlap(ctx_a: dict[str, Any] | None, ctx_b: dict[str, Any] | None) -> bool:
    """Two facts can only contradict if their scopes/contexts do not disjointly separate them."""
    a = {str(k).lower(): str(v).lower() for k, v in (ctx_a or {}).items()}
    b = {str(k).lower(): str(v).lower() for k, v in (ctx_b or {}).items()}
    for k in set(a.keys()) & set(b.keys()):
        if a[k] != b[k]:
            return False
    return True


def _extract_negated_targets(text: str) -> set[str]:
    targets: set[str] = set()
    low = text.lower()
    for pat in _NEG_PATTERNS:
        for m in pat.finditer(low):
            phrase = m.group(1).strip()
            toks = [t for t in re.findall(r"[a-z0-9_-]+", phrase) if len(t) >= 3 and t not in _STOP_NOUNS]
            if toks:
                targets.add(toks[0])
                if len(toks) > 1:
                    targets.add(" ".join(toks[:2]))
    return targets


def _extract_affirmative_tokens(text: str) -> set[str]:
    """Return meaningful tokens in `text` that are NOT themselves immediately negated."""
    low = text.lower()
    negated = _extract_negated_targets(low)
    # Remove negated spans before collecting affirmative terms
    cleaned = low
    for pat in _NEG_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    toks = [t for t in re.findall(r"[a-z0-9_-]+", cleaned) if len(t) >= 3 and t not in _STOP_NOUNS]
    out: set[str] = set(toks)
    for i in range(len(toks) - 1):
        out.add(f"{toks[i]} {toks[i+1]}")
    # Normalize simple plurals (cookie <-> cookies)
    expanded = set(out)
    for t in out:
        if t.endswith("s") and len(t) > 4:
            expanded.add(t[:-1])
        else:
            expanded.add(t + "s")
    return expanded - negated


def _check_pair_clash(text_a: str, text_b: str) -> tuple[str, str] | None:
    """Return (clash_kind, detail) if two free-text statements semantically contradict."""
    neg_a = _extract_negated_targets(text_a)
    aff_b = _extract_affirmative_tokens(text_b)
    for target in neg_a:
        variants = {target, target[:-1] if target.endswith("s") and len(target) > 4 else target + "s"}
        hit = variants & aff_b
        if hit:
            return ("NEGATION_CLASH", f"negates '{target}' while other claim asserts '{sorted(hit)[0]}'")

    neg_b = _extract_negated_targets(text_b)
    aff_a = _extract_affirmative_tokens(text_a)
    for target in neg_b:
        variants = {target, target[:-1] if target.endswith("s") and len(target) > 4 else target + "s"}
        hit = variants & aff_a
        if hit:
            return ("NEGATION_CLASH", f"negates '{target}' while other claim asserts '{sorted(hit)[0]}'")

    low_a = text_a.lower()
    low_b = text_b.lower()
    for left_set, right_set, label in _MUTUAL_EXCLUSIONS:
        a_left = [p for p in left_set if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", low_a)]
        b_right = [p for p in right_set if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", low_b)]
        if a_left and b_right:
            return ("MUTUAL_EXCLUSION", f"{label}: '{a_left[0]}' conflicts with '{b_right[0]}'")
        a_right = [p for p in right_set if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", low_a)]
        b_left = [p for p in left_set if re.search(rf"(?<!\w){re.escape(p)}(?!\w)", low_b)]
        if a_right and b_left:
            return ("MUTUAL_EXCLUSION", f"{label}: '{a_right[0]}' conflicts with '{b_left[0]}'")

    return None


def detect_semantic_contradictions(
    facts: list[dict[str, Any]],
    *,
    resolve_quote: Callable[[dict[str, Any]], str] | None = None,
    nli_fn: Callable[[str, str], tuple[str, float] | None] | None = None,
) -> list[dict[str, Any]]:
    """Scan ACTIVE facts on the same entity across DIFFERENT predicates for semantic clashes.

    Args:
        facts: Fact dicts from `store.list_facts()`.
        resolve_quote: Optional callback returning verbatim quote for a fact.
        nli_fn: Optional external NLI/LLM judge `(text_a, text_b) -> ("CONTRADICTION", score)`.
    """
    by_entity: dict[str, list[dict[str, Any]]] = {}
    for f in facts:
        if f.get("status") != "ACTIVE":
            continue
        by_entity.setdefault(str(f["entity_id"]), []).append(f)

    contradictions: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for ent_id, ent_facts in by_entity.items():
        n = len(ent_facts)
        if n < 2:
            continue
        for i in range(n):
            fa = ent_facts[i]
            qa = resolve_quote(fa) if resolve_quote else str(fa.get("quote") or "")
            txt_a = f"{fa['predicate'].replace('_', ' ')} {fa['value']} {qa}".strip()
            for j in range(i + 1, n):
                fb = ent_facts[j]
                # Same predicate is already handled deterministically by core/policy.py
                if fa["predicate"] == fb["predicate"]:
                    continue
                if not _contexts_overlap(fa.get("context"), fb.get("context")):
                    continue
                pair_key = tuple(sorted((str(fa["fact_id"]), str(fb["fact_id"]))))
                if pair_key in seen_pairs:
                    continue

                qb = resolve_quote(fb) if resolve_quote else str(fb.get("quote") or "")
                txt_b = f"{fb['predicate'].replace('_', ' ')} {fb['value']} {qb}".strip()

                hit = _check_pair_clash(txt_a, txt_b)
                score = 0.92 if hit else 0.0
                if hit is None and nli_fn is not None:
                    nli_res = nli_fn(txt_a, txt_b)
                    if nli_res and str(nli_res[0]).upper() == "CONTRADICTION" and float(nli_res[1]) >= 0.75:
                        hit = ("NLI_CONTRADICTION", f"NLI model flagged contradiction (score={nli_res[1]:.2f})")
                        score = float(nli_res[1])

                if hit:
                    seen_pairs.add(pair_key)
                    contradictions.append(
                        {
                            "entity_id": ent_id,
                            "kind": hit[0],
                            "reason": hit[1],
                            "confidence": score,
                            "fact_a": {
                                "fact_id": fa["fact_id"],
                                "predicate": fa["predicate"],
                                "value": fa["value"],
                                "quote": qa,
                                "valid_from": fa.get("valid_from"),
                            },
                            "fact_b": {
                                "fact_id": fb["fact_id"],
                                "predicate": fb["predicate"],
                                "value": fb["value"],
                                "quote": qb,
                                "valid_from": fb.get("valid_from"),
                            },
                        }
                    )
    return contradictions


def verify_draft_against_memory(
    draft_text: str,
    active_facts: list[dict[str, Any]],
    *,
    historical_facts: list[dict[str, Any]] | None = None,
    resolve_quote: Callable[[dict[str, Any]], str] | None = None,
) -> dict[str, Any]:
    """Post-generation self-contradiction check: verify an LLM draft against ACTIVE beliefs.

    Catches:
      1. Stale value resurrection: draft asserts a superseded HISTORICAL value when a newer
         ACTIVE value exists for the same (entity, predicate).
      2. Semantic / negation clash: draft sentence contradicts an ACTIVE policy or fact.
    """
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", draft_text.strip()) if s.strip()]
    issues: list[dict[str, Any]] = []

    # Index active values by (entity_id, predicate)
    active_by_ep: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for f in active_facts:
        if f.get("status") == "ACTIVE":
            active_by_ep.setdefault((str(f["entity_id"]), str(f["predicate"])), []).append(f)

    hist_list = historical_facts or []

    for sent in sentences:
        sent_low = sent.lower()

        # Check 1: Stale value resurrection
        for hf in hist_list:
            if hf.get("status") not in {"HISTORICAL", "SUPERSEDED", "RETRACTED"}:
                continue
            hval = str(hf.get("value") or "").strip()
            if len(hval) < 3:
                continue
            act_matches = active_by_ep.get((str(hf["entity_id"]), str(hf["predicate"])), [])
            if not act_matches:
                continue
            act_vals = {str(a.get("value") or "").strip().lower() for a in act_matches}
            if hval.lower() in act_vals:
                continue
            if re.search(rf"(?<!\w){re.escape(hval.lower())}(?!\w)", sent_low):
                # Ignore sentences that explicitly say "previously", "used to", "replaced", "migrated from"
                if re.search(r"\b(previously|used to|formerly|replaced|migrated from|was)\b", sent_low):
                    continue
                curr = act_matches[0]
                issues.append(
                    {
                        "kind": "STALE_VALUE_IN_DRAFT",
                        "sentence": sent,
                        "detail": (
                            f"Draft mentions superseded value '{hval}' for "
                            f"{curr['entity_id']}.{curr['predicate']}, which is now '{curr['value']}'"
                        ),
                        "active_fact_id": curr["fact_id"],
                        "active_value": curr["value"],
                        "active_quote": resolve_quote(curr) if resolve_quote else str(curr.get("quote") or ""),
                    }
                )

        # Check 2: Semantic negation / mutual-exclusion clash against active facts
        for af in active_facts:
            if af.get("status") != "ACTIVE":
                continue
            qa = resolve_quote(af) if resolve_quote else str(af.get("quote") or "")
            fact_txt = f"{af['predicate'].replace('_', ' ')} {af['value']} {qa}".strip()
            clash = _check_pair_clash(sent, fact_txt)
            if clash:
                issues.append(
                    {
                        "kind": f"DRAFT_{clash[0]}",
                        "sentence": sent,
                        "detail": clash[1],
                        "active_fact_id": af["fact_id"],
                        "entity_id": af["entity_id"],
                        "predicate": af["predicate"],
                        "active_value": af["value"],
                        "active_quote": qa,
                    }
                )

    return {
        "grounded": len(issues) == 0,
        "contradictions": issues,
        "checked_sentences": len(sentences),
        "checked_active_facts": sum(1 for f in active_facts if f.get("status") == "ACTIVE"),
    }
