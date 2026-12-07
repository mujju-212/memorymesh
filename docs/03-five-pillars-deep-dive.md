# 03 · The 5 Pillars Deep Dive

MemoryMesh unifies all five pillars of an agentic memory engine inside one deterministic, local-first Python core.

![Deterministic Conflict Ladder & Semantic Contradiction Engine](assets/diagrams/conflict-ladder.svg)

---

## Pillar 1 · Provenance Tracker (`core/store.py`, `core/engine.py`)

Every claim stored in MemoryMesh carries a verifiable chain of custody:
- **Content-Addressed Blobs:** Verbatim quotes (`quote_sha256`) and full episode raw texts (`content_sha256`) are SHA-256 hashed and stored in `blobs`. Verification checks normalized whitespace containment (`quote_verified`) against the parent episode.
- **Decision Audit Trail:** Call `mm.explain(fact_id)` (or click **Explain** / **Provenance** in the UI) to inspect the exact episode, quote, `source_class`, `agent_id`, `trust` score, `rule_id`, `policy_version`, and all corroborating/contradicting evidence rows.
- **Reversible Rollback (`retract_episode`):** Appends a `RETRACTION` event and triggers `replay_incremental()` so the episode's derived claims stop influencing active state while preserving full audit history.
- **GDPR Hard Redaction (`forget_episode`):** Appends a `TOMBSTONE` event, deletes the underlying `blobs` and FTS5 rows permanently, and replays. Subsequent `explain()` or `recall()` calls return `[REDACTED BY TOMBSTONE]` — zero raw text survives even in `as_of` or `known_at` time-travel queries.

---

## Pillar 2 · Bi-Temporal Reasoning (`core/replay.py`, `core/nl_query.py`)

Every fact tracks **two independent time axes** formatted in fixed-precision UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SS.ffffffZ`):
- **Valid Time (`valid_from` → `valid_to`):** When the fact was true in the real world (`as_of` queries).
- **Transaction / Recorded Time (`recorded_at` → `expired_at`):** When MemoryMesh learned about it (`known_at` non-destructive replay prefix).

```python
# 1. What is true today? (intent="current")
mm.recall(subject="CampusConnect", predicate="framework")          # -> ["FastAPI"]

# 2. What was true in January 2026? (Valid-time travel requires intent="as_of")
mm.recall(
    subject="CampusConnect",
    predicate="framework",
    intent="as_of",
    as_of="2026-01-20T00:00:00Z",
)  # -> ["Flask"]

# 3. What did the system know before the March sync arrived? (Recorded-time travel)
mm.recall(subject="CampusConnect", known_at="2026-02-01T00:00:00Z")

# 4. Chronological timeline & point-to-point diff
mm.history(subject="CampusConnect", predicate="framework")
mm.diff("2026-01-01T00:00:00Z", "2026-03-31T00:00:00Z", subject="CampusConnect")
```

> **Note:** Natural-language queries via `mm.ask("What framework did CampusConnect use in Jan 2026?")` automatically parse `as_of` and set `intent="as_of"` via `core/nl_query.py`.

---

## Pillar 3 · Two-Layer Contradiction Engine (`core/policy.py`, `core/cascade.py`, `core/semantic_contradiction.py`)

### Layer A — Deterministic Structured Conflict Ladder (`core/policy.py`)
Evaluates every incoming claim in deterministic order:
1. **Quarantine & Ambiguity Gate:** `EXTERNAL_UNTRUSTED` claims (`quarantined: true`) and `ExtractionLabel.AMBIGUOUS` (`score: 0.0`) proposals/conjectures are isolated so they never overwrite `ACTIVE` state.
2. **Echo-Chamber Defense:** Checks `recall_log` within `echo_window_hours` (24h). An agent repeating a belief it just recalled cannot inflate confidence as independent corroboration.
3. **Trust Gating (`tau = 0.15`, `tau_auth = 0.90`):** Low-trust sources (`UNVERIFIED_CHAT` 0.35, `AGENT_INFERRED` 0.30) cannot override higher-trust facts (`AUTHORITATIVE_USER` 0.80, `VERIFIED_TOOL` 0.90, `SYSTEM_OF_RECORD` 1.00), regardless of repetition.
4. **Scope Partitioning:** Disjoint contexts (`{"env": "prod"}` vs. `{"env": "staging"}`) coexist as `ACTIVE` simultaneously. `context_mode="applicable"` (default) matches facts whose dimensions are covered by the query; `context_mode="filter"` matches facts containing all query dimensions.
5. **Temporal Supersession:** For `cardinality: single` predicates, newer authoritative claims transition older claims to `HISTORICAL` (`valid_to = new.valid_from`), achieving `0.0%` stale leakage. For `cardinality: multi`, distinct values coexist.
6. **Equal-Trust Dispute Abstention:** When equal-authority sources disagree on the same scope within `epsilon_time_hours` (24h) or without clear supersession, both transition to `DISPUTED` and `recall()` sets `abstain=True`, surfacing both verbatim quotes side-by-side until `resolve_dispute()` picks a winner.
7. **Dependency Cascades (`core/cascade.py`):** Claims with `depends_on` conditions transition to `INVALIDATED_BY_CASCADE` if their premise is superseded or retracted, surfacing in `cascade_warnings`.

### Layer B — Cross-Predicate Semantic Contradictions & Draft Verifier (`core/semantic_contradiction.py`)
Catches clashes spanning **different predicates** or **free-text prose** across `ACTIVE` facts with overlapping scopes:
- **`NEGATION_CLASH`:** Detects affirmative vs. negated/prohibited concepts on the same entity (e.g., `auth_policy = "no cookies"` vs. `session_storage = "HTTP-only cookies"`).
- **`MUTUAL_EXCLUSION`:** Detects incompatible architectural modes (e.g., `sync_mode = "offline-only"` vs. `telemetry_pipeline = "streams to cloud"`), while respecting disjoint scopes (`env=dev` vs. `env=prod` produces `0` false positives).
- **Post-Generation Draft Verifier (`mm.verify_draft()` / `POST /api/verify-draft`):** Splits an LLM draft into sentences and checks each against `ACTIVE` and `HISTORICAL` facts:
  - Flags **`STALE_VALUE_IN_DRAFT`** if a draft asserts a superseded historical value as current (while permitting explicit past phrasing like *"previously used Flask"*).
  - Flags **`DRAFT_NEGATION_CLASH`** if a draft violates an active policy or negation constraint.
  - Returns `{"grounded": bool, "contradictions": [...], "checked_sentences": int, "checked_active_facts": int}`.

---

## Pillar 4 · Multi-Hop Memory Graph & CodeGraph (`core/multihop.py`, `codegraph/store.py`)

`mm.traverse()` and `mm.ask()` run **2-to-3-hop forward and reverse BFS** across entity-value links while honoring `as_of` validity windows:

```python
# Forward 2-hop traversal: Rahul -> CampusConnect -> FastAPI
paths = mm.traverse("Rahul", target_predicate="framework", max_hops=2)

# Reverse 2-hop traversal: FastAPI <- CampusConnect <- Rahul
rev = mm.traverse("FastAPI", direction="reverse", max_hops=2)

# Bi-temporal 2-hop traversal as of January 2026 -> Flask
old_paths = mm.traverse("Rahul", target_predicate="framework", max_hops=2, as_of="2026-01-20T00:00:00Z")
```

- **Polyglot CodeGraph & Blast Radius:** `CodeGraphStore.build_project()` parses Python ASTs and indexes symbols/imports across JS/JSX, TS/TSX, Go, Rust, Java, C/C++, SQL, Markdown, and PDF. `CodeGraphStore.impact(project_id, relpath)` computes direct and transitive reverse importers, affected tests, and linked memory facts.
- **Graph Analytics (`core/graph_analytics.py`):** Computes Louvain communities, degree/betweenness god nodes, and code-to-chat bridges.

---

## Pillar 5 · Context-Aware Retrieval (`core/context_retrieval.py`, `search/hybrid.py`)

1. **Multi-Turn Conversation Query Rewriting:** Pass `session_id` or `conversation_history` to `mm.ask()` or `POST /api/ask`:
   - Pronoun resolution: *"What is its database?"* rewrites to *"What is CampusConnect's database?"*
   - Scope ellipses: *"and in staging?"* inherits the previous turn's subject and predicate while switching `context={"env": "staging"}`.
2. **Anthropic-Style Contextual Chunk Enrichment:** Every vector in `ws_claim_vec` embeds a structured header with the verbatim quote:
   ```text
   [Entity: CampusConnect | Source: docs/arch-mar.md | Date: 2026-03-05 | Scope: env=prod] framework = FastAPI — Quote: CampusConnect migrated to FastAPI in March 2026.
   ```
3. **Hybrid RRF Search (`search/hybrid.py`, `search/embeddings.py`):** Combines SQLite FTS5 BM25 keyword scores with cosine vector similarity via Reciprocal Rank Fusion (`RRF`). Uses cached ONNX (`BAAI/bge-small-en-v1.5` via `fastembed`) when installed, with instant fallback to zero-dependency `HashedNgramEmbedder`.

---

Next: **[04 · Web UI & Knowledge Wiki Guide →](04-web-ui-and-wiki-guide.md)**
