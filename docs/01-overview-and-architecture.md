# 01 · Overview & System Architecture

MemoryMesh is a **local-first, conflict-aware, bi-temporal, event-sourced memory engine** and **polyglot code graph** built for AI coding agents and developer workflows.

![MemoryMesh 5-Pillar Architecture](assets/diagrams/five-pillars-architecture.png)

---

## 1. What Problem Does MemoryMesh Solve?

Modern AI coding assistants (Antigravity, Claude Code, Cursor, Codex) suffer from three structural memory failures:
1. **Stale Fact Leakage:** Standard vector RAG retrieves semantically similar chunks without knowing which decision superseded which. If a January note says `Flask` and a March commit migrates to `FastAPI`, vector search hands both chunks to the agent.
2. **Proposal Contamination:** Casual brainstorming (*"Maybe we should try MongoDB?"*) gets embedded next to confirmed architectural decisions and leaks into production code generation.
3. **Siloed Per-Tool / Per-Repo Brains:** Switching from Antigravity to Claude Code—or opening a new repository—wipes out accumulated context unless you manually maintain config files in every repo.

MemoryMesh solves all three by combining an **immutable event log**, a **deterministic bi-temporal conflict engine**, **multi-hop graph traversal**, **cross-predicate semantic checks**, and **one central hidden home (`~/.memorymesh/`)** shared across every agent harness.

---

## 2. Core Storage Architecture (Event-Sourced SQLite)

Every mutation in MemoryMesh is appended as a deterministic, content-addressed event inside SQLite WAL (`~/.memorymesh/memory.db`, or `<workspace>/.memorymesh/memory.db` when inside an initialized workspace):

### Event Log & Materialized State Tables (`core/store.py`)
| Table | Purpose | Key Columns & Behavior |
|---|---|---|
| `events` | Immutable append-only event log | `event_id`, `kind` (`EPISODE`, `CLAIM`, `RESOLUTION`, `RETRACTION`, `TOMBSTONE`, `VERDICT`), `payload`, `agent_id`, `recorded_at`, `origin`. Deterministic IDs enable conflict-free set-union cloud sync. |
| `blobs` | Content-addressed SHA-256 store | Stores raw episode text (`content_sha256`) and verbatim claim quotes (`quote_sha256`). Separating PII/text from `events` allows GDPR `TOMBSTONE` redaction to wipe source text cleanly. |
| `facts` | Materialized belief state produced by `replay()` | `fact_id`, `entity_id`, `predicate`, `value`, `value_norm`, `context`, `scope_specificity`, `status`, `status_reason`, `valid_from`, `valid_to`, `recorded_at`, `expired_at`, `trust`, `confidence`. |
| `evidence` | Supporting & contradicting claim links | Links each derived fact to corroborating (`CORROBORATES`, `LATE_CORROBORATION`, `DETAIL`) or conflicting (`CONTRADICTS`) claims. |
| `edges` | Causal & dependency edges | `SUPERSEDES`, `DEPENDS_ON`, `RESOLVED_BY`, `RETRACTED_BY` edges linking facts across time. |
| `decisions` | Deterministic conflict audit trail | Records `rule_id`, `outcome`, `rationale`, `policy_version`, and `affected_ids` for every merge decision. |
| `review_queue` | Human & schema review queue | Tracks open disputes and unmapped predicates awaiting admin promotion. |
| `recall_log` | Echo-chamber prevention log | Tracks recent agent recalls so recalled beliefs aren't re-ingested as independent evidence within `echo_window_hours`. |

### Workspace, Search & Polyglot CodeGraph Tables (`registry.py`, `search/hybrid.py`, `codegraph/store.py`)
| Table | Purpose | Key Capabilities |
|---|---|---|
| `ws_projects` | Registered repository index | Tracks `project_id`, `name`, `rel_path`, `last_scan_at`, `last_commit`, `scanner_version`. |
| `ws_claim_vec` | Contextual chunk vector index | L2-normalized float32 embeddings (Neural ONNX `BAAI/bge-small-en-v1.5` via `fastembed` or zero-dep `HashedNgramEmbedder`) paired with SQLite FTS5 RRF. |
| `ws_code_nodes` | Polyglot static symbol nodes | Modules, classes, functions, headings, and resources across Python (AST), JS/JSX, TS/TSX, Go, Rust, Java, C/C++, SQL, Markdown, and PDF. |
| `ws_code_edges` | Import & call-graph edges | Enables reverse-importer blast-radius queries (`CodeGraphStore.impact()`). |
| `local_tokens` | Local Connect & Sync token store | Stores SHA-256 hashes (`token_hash`) and prefixes (`token_prefix`) of local `mm_tok_...` tokens when running `web_api.py` locally. |

### Fact Status Lifecycle
| Status | Meaning | Returned in `current` Recall? |
|---|---|---|
| `ACTIVE` | Current winning belief for `(entity, predicate, context)` | Yes (`primary_beliefs`) |
| `HISTORICAL` | Superseded by a newer authoritative claim (`valid_to` closed) | No (`0.0%` stale leakage; visible in `as_of` & `history`) |
| `DISPUTED` | Equal-trust conflicting claims on the same scope (`abstain=true`) | Surfaced in `disputes` block |
| `SUSPECT` | Potentially stale or weakened confidence pending review | Yes (flagged) |
| `INVALIDATED_BY_CASCADE` | Premise in `depends_on` was superseded or retracted | Surfaced in `cascade_warnings` |
| `RETRACTED` | Explicitly rolled back via `retract_episode()` | No |
| `REJECTED` / `QUARANTINED` | Blocked by trust gate, ambiguous extraction, or `EXTERNAL_UNTRUSTED` / prompt injection | No (unless `include_rejected=True`) |

---

## 3. Data & Execution Flow

1. **Write Path (`remember` / `ingest` / `init`):** An episode and claim are written to `events` + `blobs`, then `replay_incremental()` updates `facts`, `evidence`, `edges`, `decisions`, and `ws_claim_vec`.
2. **Read Path (`ask` / `recall` / `traverse`):**
   - `core/context_retrieval.py` rewrites multi-turn follow-ups using `session_id` history.
   - `core/nl_query.py` parses natural-language intent (`current`, `as_of`, `history`, `disputes`, `impact`), entity, predicate, context (`env=prod`), and timestamp.
   - `core/retrieval.py` assembles the 4-block bundle (`primary_beliefs`, `disputes`, `cascade_warnings`, `provenance`).
   - `core/multihop.py` expands 2-to-3-hop paths across entity-value edges when needed.
   - `core/semantic_contradiction.py` flags active cross-predicate clashes.

---

## 4. Python SDK Quick Example

```python
from memorymesh.core.engine import MemoryMesh, SourceClass

mm = MemoryMesh(db_path="~/.memorymesh/memory.db")

# 1. Store durable facts with verbatim quote provenance
mm.remember(
    subject="CampusConnect",
    predicate="framework",
    value="FastAPI",
    quote="CampusConnect migrated to FastAPI in March 2026.",
    source_id="docs/arch-mar.md",
    source_class=SourceClass.AUTHORITATIVE_USER,
    valid_from="2026-03-05T10:00:00Z",
)

# 2. Multi-turn context-aware QA + 2-hop traversal + contradiction check
r1 = mm.ask("What framework does Rahul's project use?", session_id="dev-1")
r2 = mm.ask("What is its database?", session_id="dev-1")

# 3. Verify an LLM draft before sending
check = mm.verify_draft("CampusConnect runs on Flask.", subject="CampusConnect")
# -> {"grounded": False, "contradictions": [{"kind": "STALE_VALUE_IN_DRAFT", ...}]}
mm.close()
```

---

## 5. Repository Layout

```text
memorymesh/
├── core/
│   ├── engine.py                   # High-level MemoryMesh API (remember, recall, ask, traverse, verify_draft)
│   ├── policy.py                   # Deterministic conflict resolution ladder & trust gates
│   ├── replay.py                   # Full & incremental bi-temporal replay
│   ├── cascade.py                  # Dependency cascade invalidation
│   ├── semantic_contradiction.py   # Cross-predicate negation/mutual-exclusion + LLM draft verifier
│   ├── multihop.py                 # 2-to-3-hop forward/reverse bi-temporal memory graph traversal
│   ├── context_retrieval.py        # Multi-turn conversation query rewriter & pronoun resolution
│   ├── graph_analytics.py          # Unified memory + code graph, Louvain communities, god nodes
│   └── store.py                    # SQLite WAL event, blob, FTS5 & derived table persistence
├── codegraph/                      # Polyglot symbol & reverse-importer blast-radius store
├── scan/                           # Deterministic repo scanners (pyproject, package.json, docker, ci, env, git) + injection defense
├── search/                         # Neural ONNX (fastembed) + HashedNgram hybrid RRF search
├── mcp_server/                     # 24-tool Model Context Protocol (MCP) server (17 core + 7 workspace)
├── harness/                        # One-command global & project setup for Antigravity, Claude Code, Cursor, Codex
├── integrations/skill/SKILL.md     # Global Agent Skill (6 protocols, zero extra LLM API key)
├── sync/                           # Set-union cloud sync + Supabase PostgREST/Auth adapter
├── api/index.py                    # Vercel Python Serverless FastAPI entrypoint
├── web_api.py                      # Local FastAPI server & static React host (33 /api/* routes)
├── web_ui/                         # React + TypeScript + Vite frontend (12 views)
└── docs/                           # This handbook + diagrams/ & screenshots/
```

---

Next: **[02 · Quickstart & Agent Harnesses →](02-quickstart-and-harnesses.md)**
