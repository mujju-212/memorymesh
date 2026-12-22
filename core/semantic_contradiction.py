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

import math
import re
from typing import Any, Callable

from memorymesh.core.normalize import _TIME_UNITS_TO_SECONDS, parse_quantity_seconds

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

# Mutually exclusive technology / architecture option groups.
# Each tuple inside a group lists aliases for the same canonical technology;
# distinct tuples within the same group are mutually exclusive alternatives.
_EXCLUSIVE_OPTION_GROUPS: list[tuple[str, list[tuple[str, ...]]]] = [
    ("backend_framework", [
        ("flask",), ("fastapi",), ("django",), ("tornado",), ("aiohttp",),
        ("sanic",), ("litestar",), ("express", "express.js", "expressjs"),
        ("nestjs", "nest.js"), ("koa",), ("fastify",),
        ("spring boot", "spring-boot"), ("ruby on rails", "rails"),
        ("gin",), ("fiber",), ("actix", "actix-web"), ("axum",),
        ("laravel",), ("symfony",), ("asp.net", "aspnet"),
    ]),
    ("database", [
        ("postgresql", "postgres"), ("mysql",), ("mariadb",), ("sqlite",),
        ("mongodb", "mongo"), ("cockroachdb",), ("mssql", "sql server"),
        ("oracle",), ("dynamodb",), ("cassandra",), ("firestore",),
    ]),
    ("frontend_framework", [
        ("react",), ("vue", "vue.js", "vuejs"), ("angular",), ("svelte",),
        ("solid", "solidjs"), ("htmx",),
    ]),
    ("meta_framework", [
        ("next.js", "nextjs"), ("nuxt", "nuxtjs"), ("remix",),
        ("sveltekit",), ("astro",), ("gatsby",),
    ]),
    ("cache", [
        ("redis",), ("memcached",), ("dragonfly",),
    ]),
    ("message_broker", [
        ("rabbitmq",), ("kafka",), ("nats",), ("pulsar",),
    ]),
    ("orm", [
        ("sqlalchemy",), ("django orm",), ("prisma",), ("drizzle",),
        ("typeorm",), ("sequelize",), ("tortoise orm", "tortoise-orm"),
        ("peewee",), ("hibernate",),
    ]),
    ("api_protocol", [
        ("graphql",), ("grpc",), ("trpc",), ("soap",),
    ]),
    ("package_manager_js", [
        ("npm",), ("yarn",), ("pnpm",), ("bun",),
    ]),
    ("package_manager_py", [
        ("pip",), ("poetry",), ("uv",), ("pipenv",), ("conda",),
    ]),
    ("test_runner", [
        ("pytest",), ("jest",), ("vitest",), ("mocha",),
    ]),
    ("hosting_provider", [
        ("vercel",), ("netlify",), ("heroku",), ("fly.io",), ("railway",), ("render",),
    ]),
]

_PREDICATE_GROUP_MAP: dict[str, str] = {
    "framework": "backend_framework",
    "web_framework": "backend_framework",
    "backend": "backend_framework",
    "backend_framework": "backend_framework",
    "backend_technology": "backend_framework",
    "database": "database",
    "db_engine": "database",
    "frontend": "frontend_framework",
    "frontend_framework": "frontend_framework",
    "orm": "orm",
    "cache": "cache",
    "message_broker": "message_broker",
    "deploy_target": "hosting_provider",
    "hosting": "hosting_provider",
}

_CLAUSE_NEG_OR_HIST_RE = re.compile(
    r"\b(?:no|not|never|without|avoid(?:ing)?|instead\s+of|rather\s+than|unlike|"
    r"migrated\s+from|switched\s+from|replaced|previously|formerly|used\s+to|originally)\b",
    re.I,
)
_HISTORICAL_CLAUSE_RE = re.compile(
    r"\b(?:previously|used\s+to|formerly|migrated\s+from|switched\s+from|replaced|originally)\b",
    re.I,
)


def _extract_tech_options(text: str, *, filter_negated: bool = False) -> dict[str, list[tuple[str, str]]]:
    """Return `{group_name: [(canonical_option, matched_surface), ...]}` found in `text`."""
    low = text.lower()
    hits: dict[str, list[tuple[str, str]]] = {}
    for group_name, option_tuples in _EXCLUSIVE_OPTION_GROUPS:
        group_hits: list[tuple[str, str]] = []
        seen_canon: set[str] = set()
        for aliases in option_tuples:
            canon = aliases[0]
            for alias in aliases:
                m = re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", low)
                if not m:
                    continue
                if filter_negated:
                    prefix_window = low[max(0, m.start() - 36) : m.start()]
                    if _CLAUSE_NEG_OR_HIST_RE.search(prefix_window):
                        continue
                if canon not in seen_canon:
                    seen_canon.add(canon)
                    group_hits.append((canon, text[m.start():m.end()]))
                break
        if group_hits:
            hits[group_name] = group_hits
    return hits


def _norm_entity_names(entity_id: str) -> set[str]:
    """Extract normalized searchable names for entity scoping in draft verification."""
    raw = str(entity_id or "").strip().lower()
    stripped = re.sub(r"^(?:project|workspace|code|subsystem):", "", raw)
    names: set[str] = set()
    for cand in (raw, stripped, stripped.replace("_", " ").replace("-", " ")):
        cand = cand.strip()
        if len(cand) >= 3:
            names.add(cand)
    if "/" in stripped:
        head_raw, tail_raw = stripped.split("/", 1)
        for part in (head_raw, tail_raw):
            for cand in (part, part.replace("_", " ").replace("-", " ")):
                cand = cand.strip()
                if len(cand) >= 3:
                    names.add(cand)
    return names


_SIZE_UNITS_TO_BYTES: dict[str, float] = {
    "b": 1.0,
    "kb": 1e3,
    "mb": 1e6,
    "gb": 1e9,
    "tb": 1e12,
    "kib": 1024.0,
    "mib": 1024.0 ** 2,
    "gib": 1024.0 ** 3,
    "tib": 1024.0 ** 4,
}

_NUM_UNIT_FULL_RE = re.compile(
    r"^\s*([+-]?\d+(?:\.\d+)?)\s*([a-zA-Zµ%]+)?\s*$"
)
_CLAUSE_NUM_UNIT_RE = re.compile(
    r"(?<![\w.])(\d+(?:\.\d+)?)\s*"
    r"(ns|us|µs|ms|seconds?|secs?|minutes?|mins?|hours?|hrs?|" 
    r"tib|gib|mib|kib|tb|gb|mb|kb|b|%|s|m|h)?(?![\w.])",
    re.IGNORECASE,
)
_PRED_GENERIC_TOKENS = {
    "max", "min", "default", "value", "config", "setting", "per", "for", "the", "num", "count",
}


def _parse_numeric_unit(raw: str) -> tuple[str, float] | None:
    """Parse a duration, byte size, percentage, or bare number into (dimension, canonical_float)."""
    s = str(raw or "").strip()
    m = _NUM_UNIT_FULL_RE.match(s)
    if not m:
        return None
    num = float(m.group(1))
    unit = (m.group(2) or "").lower()
    if not unit:
        return ("number", num)
    if unit == "%":
        return ("percent", num)
    if unit in _TIME_UNITS_TO_SECONDS:
        try:
            return ("duration", parse_quantity_seconds(s))
        except ValueError:
            return None
    if unit in _SIZE_UNITS_TO_BYTES:
        return ("size", round(num * _SIZE_UNITS_TO_BYTES[unit], 6))
    return None


def _extract_clause_quantities(clause: str) -> list[tuple[str, float, str]]:
    """Extract non-negated numeric/unit literals from a clause."""
    low = clause.lower()
    found: list[tuple[str, float, str]] = []
    for m in _CLAUSE_NUM_UNIT_RE.finditer(clause):
        start = m.start()
        prefix = low[max(0, start - 36) : start]
        if _CLAUSE_NEG_OR_HIST_RE.search(prefix):
            continue
        # Skip version/port numbers handled by dedicated checks
        if re.search(r"\b(?:python|node|port)\s*(?:is|:|=|v)?\s*$", prefix):
            continue
        surface = m.group(0).strip()
        parsed = _parse_numeric_unit(surface)
        if parsed is not None:
            found.append((parsed[0], parsed[1], surface))
    return found


def _predicate_mentioned_in_clause(predicate: str, clause_low: str) -> bool:
    pred_clean = re.sub(r"^unmapped:", "", str(predicate or "")).lower().strip()
    if not pred_clean:
        return False
    pred_spaced = pred_clean.replace("_", " ").replace("-", " ")
    if re.search(rf"(?<!\w){re.escape(pred_clean)}(?!\w)", clause_low):
        return True
    if re.search(rf"(?<!\w){re.escape(pred_spaced)}(?!\w)", clause_low):
        return True
    tokens = [t for t in re.split(r"[_\-\s]+", pred_clean) if len(t) >= 3 and t not in _PRED_GENERIC_TOKENS]
    return any(re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", clause_low) for tok in tokens)


def _extract_draft_env(text: str) -> str | None:
    low = text.lower()
    if re.search(r"\bprod(?:uction)?\b", low):
        return "prod"
    if re.search(r"\bstaging\b", low):
        return "staging"
    if re.search(r"\bdev(?:elopment)?\b", low):
        return "dev"
    return None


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
        if t.endswith("s") and len(t) > 4 and not t.endswith(("is", "us", "ss", "os", "es")):
            expanded.add(t[:-1])
        elif not t.endswith("s"):
            expanded.add(t + "s")
    return expanded - negated


_STRUCTURAL_CODE_PREDICATES: frozenset[str] = frozenset({
    "file_language",
    "file_line_count",
    "file_status",
    "file_sha256",
    "imports_module",
    "defines_symbol",
    "endpoint",
    "ui_component",
    "exports_symbol",
    "calls_symbol",
    "doc_summary",
})

_COMPILED_MUTUAL_EXCLUSIONS: list[tuple[list[tuple[str, re.Pattern[str]]], list[tuple[str, re.Pattern[str]]], str]] = [
    (
        [(p, re.compile(rf"(?<!\w){re.escape(p)}(?!\w)")) for p in left_set],
        [(p, re.compile(rf"(?<!\w){re.escape(p)}(?!\w)")) for p in right_set],
        label,
    )
    for left_set, right_set, label in _MUTUAL_EXCLUSIONS
]


def _extract_fact_features(text: str) -> tuple[list[tuple[str, set[str]]], set[str], list[tuple[str | None, str | None]]]:
    """Precompute O(1)-comparable negation, affirmative, and mutual-exclusion features once per fact."""
    neg_targets = _extract_negated_targets(text)
    neg_variants = [
        (t, {t, t[:-1] if t.endswith("s") and len(t) > 4 else t + "s"})
        for t in neg_targets
    ]
    aff = _extract_affirmative_tokens(text)
    low = text.lower()
    excl_hits: list[tuple[str | None, str | None]] = []
    for left_pats, right_pats, _label in _COMPILED_MUTUAL_EXCLUSIONS:
        l_hit = next((p for p, pat in left_pats if pat.search(low)), None)
        r_hit = next((p for p, pat in right_pats if pat.search(low)), None)
        excl_hits.append((l_hit, r_hit))
    return neg_variants, aff, excl_hits


def _check_features_clash(
    feat_a: tuple[list[tuple[str, set[str]]], set[str], list[tuple[str | None, str | None]]],
    feat_b: tuple[list[tuple[str, set[str]]], set[str], list[tuple[str | None, str | None]]],
) -> tuple[str, str] | None:
    """Fast O(1) clash check on precomputed fact feature tuples."""
    neg_a, aff_a, excl_a = feat_a
    neg_b, aff_b, excl_b = feat_b

    for target, variants in neg_a:
        hit = variants & aff_b
        if hit:
            return ("NEGATION_CLASH", f"negates '{target}' while other claim asserts '{sorted(hit)[0]}'")

    for target, variants in neg_b:
        hit = variants & aff_a
        if hit:
            return ("NEGATION_CLASH", f"negates '{target}' while other claim asserts '{sorted(hit)[0]}'")

    for idx, (_lp, _rp, label) in enumerate(_COMPILED_MUTUAL_EXCLUSIONS):
        a_l, a_r = excl_a[idx]
        b_l, b_r = excl_b[idx]
        if a_l and b_r:
            return ("MUTUAL_EXCLUSION", f"{label}: '{a_l}' conflicts with '{b_r}'")
        if a_r and b_l:
            return ("MUTUAL_EXCLUSION", f"{label}: '{a_r}' conflicts with '{b_l}'")

    return None


def _check_pair_clash(text_a: str, text_b: str) -> tuple[str, str] | None:
    """Return (clash_kind, detail) if two free-text statements semantically contradict."""
    return _check_features_clash(_extract_fact_features(text_a), _extract_fact_features(text_b))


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
        if str(f.get("predicate") or "") in _STRUCTURAL_CODE_PREDICATES:
            continue
        by_entity.setdefault(str(f["entity_id"]), []).append(f)

    contradictions: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for ent_id, ent_facts in by_entity.items():
        n = len(ent_facts)
        if n < 2:
            continue
        # Precompute quotes, texts, and semantic features ONCE in O(n) instead of O(n^2)
        precomputed: list[tuple[dict[str, Any], str, str, tuple[list[tuple[str, set[str]]], set[str], list[tuple[str | None, str | None]]]]] = []
        for f in ent_facts:
            q = resolve_quote(f) if resolve_quote else str(f.get("quote") or "")
            txt = f"{f['predicate'].replace('_', ' ')} {f['value']} {q}".strip()
            precomputed.append((f, q, txt, _extract_fact_features(txt)))

        for i in range(n):
            fa, qa, txt_a, feat_a = precomputed[i]
            for j in range(i + 1, n):
                fb, qb, txt_b, feat_b = precomputed[j]
                # Same predicate is already handled deterministically by core/policy.py
                if fa["predicate"] == fb["predicate"]:
                    continue
                if not _contexts_overlap(fa.get("context"), fb.get("context")):
                    continue
                pair_key = tuple(sorted((str(fa["fact_id"]), str(fb["fact_id"]))))
                if pair_key in seen_pairs:
                    continue

                hit = _check_features_clash(feat_a, feat_b)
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


_CLAUSE_NEGATION_RE = re.compile(
    r"\b(not|no|never|doesn't|does not|don't|do not|isn't|is not|aren't|are not|without|disabled|removed|deprecated|no longer)\b",
    re.IGNORECASE,
)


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
      3. Direct active value contradiction: draft asserts a conflicting tech-stack option,
         version, or port against an ACTIVE fact (even if never in history).
    """
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", draft_text.strip()) if s.strip()]
    issues: list[dict[str, Any]] = []
    seen_issue_keys: set[tuple[str, str, str]] = set()

    def _add_issue(issue: dict[str, Any]) -> None:
        fid = str(issue.get("active_fact_id") or "")
        kind = str(issue.get("kind") or "")
        sent_key = str(issue.get("sentence") or "")
        # Avoid duplicate reporting of the same (sentence, active_fact_id) across Check 1 & Check 3
        if fid and any(k[0] == sent_key and k[1] == fid for k in seen_issue_keys):
            return
        key = (sent_key, fid, kind)
        if key in seen_issue_keys:
            return
        seen_issue_keys.add(key)
        issues.append(issue)

    active_only = [f for f in active_facts if f.get("status") == "ACTIVE"]

    # Index active values by (entity_id, predicate)
    active_by_ep: dict[tuple[str, str], list[dict[str, Any]]] = {}
    all_entities: set[str] = set()
    entity_aliases: dict[str, set[str]] = {}
    for f in active_only:
        ent = str(f["entity_id"])
        all_entities.add(ent)
        if ent not in entity_aliases:
            entity_aliases[ent] = _norm_entity_names(ent)
        active_by_ep.setdefault((ent, str(f["predicate"])), []).append(f)

    draft_low = draft_text.lower()
    draft_entities = {
        ent for ent, aliases in entity_aliases.items()
        if any(re.search(rf"(?<!\w){re.escape(al)}(?!\w)", draft_low) for al in aliases)
    }

    hist_list = historical_facts or []
    for hf in hist_list:
        ent = str(hf["entity_id"])
        all_entities.add(ent)
        if ent not in entity_aliases:
            entity_aliases[ent] = _norm_entity_names(ent)

    # Recompute draft_entities now that historical/retracted entities are registered
    draft_entities = {
        ent for ent, aliases in entity_aliases.items()
        if any(re.search(rf"(?<!\w){re.escape(al)}(?!\w)", draft_low) for al in aliases)
    }

    for sent in sentences:
        sent_low = sent.lower()
        sent_entities = {
            ent for ent, aliases in entity_aliases.items()
            if any(re.search(rf"(?<!\w){re.escape(al)}(?!\w)", sent_low) for al in aliases)
        }
        scoped_entities = sent_entities or draft_entities or all_entities
        clauses = [c.strip() for c in re.split(r"(?:;|,\s+(?:and|but|while|whereas)\s+)", sent) if c.strip()]

        # Check 1: Stale value resurrection (scoped to detected entities & clause context)
        for clause in clauses:
            clause_low = clause.lower()
            if re.search(r"\b(previously|used to|formerly|replaced|migrated from|was)\b", clause_low):
                continue
            clause_env = _extract_draft_env(clause_low)
            clause_ctx = {"env": clause_env} if clause_env else None
            for hf in hist_list:
                if hf.get("status") not in {"HISTORICAL", "SUPERSEDED", "RETRACTED"}:
                    continue
                hf_ent = str(hf["entity_id"])
                if hf_ent not in scoped_entities:
                    continue
                if clause_ctx is not None and not _contexts_overlap(clause_ctx, hf.get("context")):
                    continue
                hval = str(hf.get("value") or "").strip()
                if len(hval) < 3:
                    continue
                all_ep_active = active_by_ep.get((hf_ent, str(hf["predicate"])), [])
                if clause_ctx is not None:
                    act_matches = [a for a in all_ep_active if _contexts_overlap(clause_ctx, a.get("context"))]
                elif hf.get("context"):
                    same_ctx = [a for a in all_ep_active if _contexts_overlap(hf.get("context"), a.get("context"))]
                    act_matches = same_ctx or all_ep_active
                else:
                    act_matches = all_ep_active
                _val_pat = rf"(?<![\w-])(?<!\w\.){re.escape(hval.lower())}(?![\w-]|\.\w)"
                if not act_matches:
                    if (
                        hf.get("status") == "RETRACTED"
                        and not _CLAUSE_NEGATION_RE.search(clause_low)
                        and re.search(_val_pat, clause_low)
                    ):
                        _add_issue(
                            {
                                "kind": "RETRACTED_VALUE_IN_DRAFT",
                                "sentence": sent,
                                "detail": (
                                    f"Draft asserts retracted value '{hval}' for "
                                    f"{hf['entity_id']}.{hf['predicate']}"
                                ),
                                "active_fact_id": hf["fact_id"],
                                "entity_id": hf["entity_id"],
                                "predicate": hf["predicate"],
                                "active_value": None,
                                "active_quote": resolve_quote(hf) if resolve_quote else str(hf.get("quote") or ""),
                            }
                        )
                    continue
                act_vals = {str(a.get("value") or "").strip().lower() for a in act_matches}
                if hval.lower() in act_vals:
                    continue
                # Do not flag superseded value if an active value containing it is explicitly present (e.g. Postgres 16.4)
                if any(
                    re.search(rf"(?<![\w-])(?<!\w\.){re.escape(av)}(?![\w-]|\.\w)", clause_low)
                    for av in act_vals
                    if len(av) >= 3
                ):
                    continue
                if re.search(_val_pat, clause_low):
                    curr = act_matches[0]
                    _add_issue(
                        {
                            "kind": "STALE_VALUE_IN_DRAFT",
                            "sentence": sent,
                            "detail": (
                                f"Draft mentions superseded value '{hval}' for "
                                f"{curr['entity_id']}.{curr['predicate']}, which is now '{curr['value']}'"
                            ),
                            "active_fact_id": curr["fact_id"],
                            "entity_id": curr["entity_id"],
                            "predicate": curr["predicate"],
                            "active_value": curr["value"],
                            "active_quote": resolve_quote(curr) if resolve_quote else str(curr.get("quote") or ""),
                        }
                    )

        # Check 2: Semantic negation / mutual-exclusion clash (scoped to detected entities & clause context)
        for clause in clauses:
            clause_low = clause.lower()
            if _HISTORICAL_CLAUSE_RE.search(clause_low):
                continue
            clause_env = _extract_draft_env(clause_low)
            clause_ctx = {"env": clause_env} if clause_env else None
            for af in active_only:
                if str(af["entity_id"]) not in scoped_entities:
                    continue
                if clause_ctx is not None and not _contexts_overlap(clause_ctx, af.get("context")):
                    continue
                qa = resolve_quote(af) if resolve_quote else str(af.get("quote") or "")
                if af.get("polarity") in (False, 0) and not _CLAUSE_NEGATION_RE.search(clause_low):
                    pred_clean = str(af["predicate"]).removeprefix("unmapped:").replace("_", " ").lower()
                    pred_tokens = [t for t in re.findall(r"[a-z0-9]+", pred_clean) if len(t) >= 3]
                    aval = str(af.get("value") or "").strip().lower()
                    val_matched = len(aval) >= 2 and bool(re.search(rf"(?<!\w){re.escape(aval)}(?!\w)", clause_low))
                    pred_matched = bool(pred_tokens) and all(
                        re.search(rf"(?<!\w){re.escape(tok)}(?!\w)", clause_low) for tok in pred_tokens
                    )
                    if (val_matched and (pred_matched or aval not in {"true", "false", "yes", "no"})) or (
                        aval in {"true", "yes"} and pred_matched
                    ):
                        _add_issue(
                            {
                                "kind": "DRAFT_NEGATED_FACT_CONTRADICTION",
                                "sentence": sent,
                                "detail": (
                                    f"Draft positively asserts '{af['value']}' for {af['entity_id']}.{af['predicate']}, "
                                    f"which is actively negated (polarity=False)"
                                ),
                                "active_fact_id": af["fact_id"],
                                "entity_id": af["entity_id"],
                                "predicate": af["predicate"],
                                "active_value": af["value"],
                                "active_quote": qa,
                            }
                        )
                        continue
                fact_txt = f"{af['predicate'].replace('_', ' ')} {af['value']} {qa}".strip()
                # Check explicit prose prohibitions / deprecations stored with polarity=True
                if not _CLAUSE_NEGATION_RE.search(clause_low):
                    val_str = str(af.get("value") or "").strip()
                    prohib_m = re.search(
                        r"\b(?:never\s+use|do\s+not\s+use|don't\s+use|must\s+not\s+use|avoid\s+using|deprecated?|forbid(?:den)?)\s+([^;,\n]+)",
                        val_str,
                        re.I,
                    )
                    if prohib_m:
                        raw_seg = prohib_m.group(1)
                        # Drop replacement tails like "use /v2/intents" or "instead of ..."
                        raw_seg = re.split(r"\b(?:use|prefer|migrate\s+to|replaced\s+by|in\s+production|in\s+favor\s+of)\b", raw_seg, maxsplit=1, flags=re.I)[0]
                        banned_toks = re.findall(r"(?:@[a-z0-9_-]+/[a-z0-9_.-]+|/[a-z0-9_./-]+|[a-z][a-z0-9_.-]*\.[a-z0-9_.-]+|[a-z][a-z0-9_-]{2,})", raw_seg, re.I)
                        _ban_stop = {"and", "the", "for", "with", "from", "into", "that", "this", "any", "all", "code", "app", "service", "routes", "endpoint", "library", "package", "module", "tool"}
                        for btok in banned_toks:
                            btok_l = btok.lower().strip(".,:;()[]{}")
                            if len(btok_l) < 3 or btok_l in _ban_stop:
                                continue
                            if re.search(rf"(?<![\w./-]){re.escape(btok_l)}(?![\w-])", clause_low):
                                _add_issue(
                                    {
                                        "kind": "DRAFT_PROHIBITED_RULE_VIOLATION",
                                        "sentence": sent,
                                        "detail": (
                                            f"Draft uses prohibited/deprecated '{btok}' violating "
                                            f"{af['entity_id']}.{af['predicate']}: {val_str}"
                                        ),
                                        "active_fact_id": af["fact_id"],
                                        "entity_id": af["entity_id"],
                                        "predicate": af["predicate"],
                                        "active_value": af["value"],
                                        "active_quote": qa,
                                    }
                                )
                                break
                clash = _check_pair_clash(clause, fact_txt)
                if clash:
                    _add_issue(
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

        # Check 3: Direct active tech-stack / version / port / numeric-unit contradictions
        for clause in clauses:
            clause_low = clause.lower()
            if _HISTORICAL_CLAUSE_RE.search(clause_low):
                continue
            clause_env = _extract_draft_env(clause_low)
            clause_ctx = {"env": clause_env} if clause_env else None
            clause_tech = _extract_tech_options(clause, filter_negated=True)

            scoped_facts = [
                af for af in active_only
                if str(af["entity_id"]) in scoped_entities
                and (clause_ctx is None or _contexts_overlap(clause_ctx, af.get("context")))
            ]

            # Build union of active canonical tech options per (entity_id, group)
            active_group_opts: dict[tuple[str, str], set[str]] = {}
            active_group_facts: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for af in scoped_facts:
                ent = str(af["entity_id"])
                val_tech = _extract_tech_options(str(af.get("value") or ""), filter_negated=False)
                for grp, items in val_tech.items():
                    active_group_opts.setdefault((ent, grp), set()).update(canon for canon, _ in items)
                    active_group_facts.setdefault((ent, grp), []).append(af)

            if clause_tech:
                for (ent, grp), active_canons in active_group_opts.items():
                    draft_items = clause_tech.get(grp)
                    if not draft_items:
                        continue
                    for draft_canon, draft_surface in draft_items:
                        if draft_canon not in active_canons:
                            ref_af = active_group_facts[(ent, grp)][0]
                            qa = resolve_quote(ref_af) if resolve_quote else str(ref_af.get("quote") or "")
                            pred_clean = re.sub(r"^unmapped:", "", str(ref_af["predicate"]))
                            _add_issue(
                                {
                                    "kind": "DRAFT_VALUE_CONTRADICTION",
                                    "sentence": sent,
                                    "detail": (
                                        f"Draft asserts '{draft_surface}' ({grp.replace('_', ' ')}), "
                                        f"contradicting active {ref_af['entity_id']}.{pred_clean} = '{ref_af['value']}'"
                                    ),
                                    "active_fact_id": ref_af["fact_id"],
                                    "entity_id": ref_af["entity_id"],
                                    "predicate": ref_af["predicate"],
                                    "active_value": ref_af["value"],
                                    "active_quote": qa,
                                }
                            )

                # Also check single-valued tech predicates whose active value isn't in _EXCLUSIVE_OPTION_GROUPS
                for af in scoped_facts:
                    pred_clean = re.sub(r"^unmapped:", "", str(af["predicate"])).lower().replace(" ", "_")
                    mapped_grp = _PREDICATE_GROUP_MAP.get(pred_clean)
                    if not mapped_grp or mapped_grp not in clause_tech:
                        continue
                    if (str(af["entity_id"]), mapped_grp) in active_group_opts:
                        continue
                    val_low = str(af.get("value") or "").strip().lower()
                    if not val_low:
                        continue
                    for _, draft_surface in clause_tech[mapped_grp]:
                        if draft_surface.lower() not in val_low:
                            qa = resolve_quote(af) if resolve_quote else str(af.get("quote") or "")
                            _add_issue(
                                {
                                    "kind": "DRAFT_VALUE_CONTRADICTION",
                                    "sentence": sent,
                                    "detail": (
                                        f"Draft asserts '{draft_surface}' ({mapped_grp.replace('_', ' ')}), "
                                        f"contradicting active {af['entity_id']}.{pred_clean} = '{af['value']}'"
                                    ),
                                    "active_fact_id": af["fact_id"],
                                    "entity_id": af["entity_id"],
                                    "predicate": af["predicate"],
                                    "active_value": af["value"],
                                    "active_quote": qa,
                                }
                            )

            # Check explicit Python / Node version and Port mismatches
            py_match = re.search(r"\bpython\s+v?(\d+\.\d+(?:\.\d+)?)\b", clause_low)
            if py_match:
                draft_py = py_match.group(1)
                py_facts = [
                    af for af in scoped_facts
                    if re.sub(r"^unmapped:", "", str(af["predicate"])).lower() in {"python_version", "requires_python"}
                ]
                exact_py_facts = [
                    af for af in py_facts
                    if not str(af.get("value") or "").strip().startswith((">", "<", "~", "^", "!"))
                ]
                if exact_py_facts:
                    active_py_vals = {str(af["value"]).strip().lstrip("v").lower() for af in exact_py_facts}
                    if not any(av == draft_py or av.startswith(draft_py + ".") or draft_py.startswith(av + ".") for av in active_py_vals):
                        ref_af = exact_py_facts[0]
                        qa = resolve_quote(ref_af) if resolve_quote else str(ref_af.get("quote") or "")
                        _add_issue(
                            {
                                "kind": "DRAFT_VALUE_CONTRADICTION",
                                "sentence": sent,
                                "detail": (
                                    f"Draft asserts Python {draft_py}, contradicting active "
                                    f"{ref_af['entity_id']}.{ref_af['predicate']} = '{ref_af['value']}'"
                                ),
                                "active_fact_id": ref_af["fact_id"],
                                "entity_id": ref_af["entity_id"],
                                "predicate": ref_af["predicate"],
                                "active_value": ref_af["value"],
                                "active_quote": qa,
                            }
                        )

            port_match = re.search(r"\bport\s*(?:is|:|=)?\s*(\d{2,5})\b", clause_low)
            if port_match:
                draft_port = port_match.group(1)
                port_facts = [
                    af for af in scoped_facts
                    if re.sub(r"^unmapped:", "", str(af["predicate"])).lower() in {"db_port", "port", "staging_port"}
                ]
                if port_facts and not any(str(af["value"]).strip() == draft_port for af in port_facts):
                    ref_af = port_facts[0]
                    qa = resolve_quote(ref_af) if resolve_quote else str(ref_af.get("quote") or "")
                    _add_issue(
                        {
                            "kind": "DRAFT_VALUE_CONTRADICTION",
                            "sentence": sent,
                            "detail": (
                                f"Draft asserts port {draft_port}, contradicting active "
                                f"{ref_af['entity_id']}.{ref_af['predicate']} = '{ref_af['value']}'"
                            ),
                            "active_fact_id": ref_af["fact_id"],
                            "entity_id": ref_af["entity_id"],
                            "predicate": ref_af["predicate"],
                            "active_value": ref_af["value"],
                            "active_quote": qa,
                        }
                    )

            # Check numeric / unit contradictions (durations, byte sizes, percentages, counts)
            clause_quants = _extract_clause_quantities(clause)
            if clause_quants:
                by_ep_quant: dict[tuple[str, str], list[tuple[dict[str, Any], str, float]]] = {}
                for af in scoped_facts:
                    pred_clean = re.sub(r"^unmapped:", "", str(af["predicate"])).lower()
                    if pred_clean in {"db_port", "port", "staging_port", "python_version", "requires_python"}:
                        continue
                    parsed_act = _parse_numeric_unit(str(af.get("value") or ""))
                    if parsed_act is None:
                        continue
                    if not _predicate_mentioned_in_clause(pred_clean, clause_low):
                        continue
                    by_ep_quant.setdefault((str(af["entity_id"]), str(af["predicate"])), []).append(
                        (af, parsed_act[0], parsed_act[1])
                    )
                for (_ent, _pred), act_entries in by_ep_quant.items():
                    dims = {dim for _, dim, _ in act_entries}
                    for dim in dims:
                        act_for_dim = [(af, val) for af, d, val in act_entries if d == dim]
                        draft_for_dim = [(val, surf) for d, val, surf in clause_quants if d == dim]
                        if not draft_for_dim:
                            continue
                        if not any(
                            math.isclose(d_val, a_val, rel_tol=1e-6, abs_tol=1e-9)
                            for d_val, _ in draft_for_dim
                            for _, a_val in act_for_dim
                        ):
                            ref_af = act_for_dim[0][0]
                            draft_surface = draft_for_dim[0][1]
                            qa = resolve_quote(ref_af) if resolve_quote else str(ref_af.get("quote") or "")
                            pred_clean = re.sub(r"^unmapped:", "", str(ref_af["predicate"]))
                            _add_issue(
                                {
                                    "kind": "DRAFT_VALUE_CONTRADICTION",
                                    "sentence": sent,
                                    "detail": (
                                        f"Draft asserts {pred_clean} = '{draft_surface}', contradicting active "
                                        f"{ref_af['entity_id']}.{pred_clean} = '{ref_af['value']}'"
                                    ),
                                    "active_fact_id": ref_af["fact_id"],
                                    "entity_id": ref_af["entity_id"],
                                    "predicate": ref_af["predicate"],
                                    "active_value": ref_af["value"],
                                    "active_quote": qa,
                                }
                            )

    return {
        "grounded": len(issues) == 0,
        "contradictions": issues,
        "checked_sentences": len(sentences),
        "checked_active_facts": len(active_only),
    }
