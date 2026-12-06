# MemoryMesh — Conflict-Aware, Bi-Temporal, Event-Sourced Long-Term AI Memory

**MemoryMesh** is a deterministic, conflict-aware long-term memory system for AI agents. Instead of blindly appending facts (`Store -> Retrieve -> Generate`), MemoryMesh evaluates every incoming claim against existing beliefs using temporal validity, source trust tiers, context scoping, unit normalization, and dependency graphs to decide whether to **replace, modify, corroborate, coexist, dispute, reject, or quarantine** it.

---

## Core Capabilities

- **Deterministic Contradiction & Belief-Revision Engine (`memorymesh/core/policy.py`)**: Evaluates incoming claims through a policy ladder (`ADD`, `CORROBORATE`, `COEXIST_SCOPED`, `REFINE_SCOPED`, `MODIFY`, `REPLACE_UPDATE`, `DISPUTE`, `REJECT`, `QUARANTINE`).
- **Bi-Temporal Reasoning (`memorymesh/core/replay.py`, `memorymesh/core/retrieval.py`)**: Tracks both *valid time* (`valid_from`, `valid_to`) and *transaction time* (`recorded_at`, `known_at`). Supports `as_of` time-travel queries, late historical backfills without clobbering current state, and belief-state diffs (`diff(from_time, to_time)`).
- **Temporal Confidence Decay & Staleness Warnings (`memorymesh/core/trust.py`)**: Computes exponential half-life decay ($\text{eff} = c \cdot 0.5^{\Delta t / h}$) per predicate at retrieval time and emits `stale_warnings` without mutating stored event history.
- **Provenance & Audit Trail (`memorymesh/core/store.py`, `memorymesh/core/engine.py`)**: Event-sourced SQLite log with SHA-256 content addressing, verbatim quote verification against source episodes, and `explain(fact_id)` returning full evidence, edges, and decision records.
- **Dependency Graph & Cascade Invalidation (`memorymesh/core/cascade.py`)**: Evaluates condition-based dependencies (`<=`, `>=`, `==`, `!=`, `in`) in topological order. Automatically invalidates dependent facts when a premise changes (`INVALIDATED_BY_CASCADE`) or is retracted (`premise_retracted`), while flagging dependency cycles.
- **Context-Aware Scoping & Unmapped Predicate Support (`memorymesh/core/predicates.py`, `memorymesh/core/entities.py`)**: Separates beliefs across scopes (e.g., `prod` vs. `staging`, `region=eu` vs. global default), handles unseen entities and unregistered predicates with type inference, and supports admin-gated `promote_predicate()` and `register_alias()`.
- **Transcript Capture, Secret Scrubbing & Echo Defense (`memorymesh/capture/`)**: Ingests JSON/JSONL session logs, scrubs API keys/tokens before storage, normalizes units (`250ms` == `0.25s`), skips assistant echoes to prevent self-corroboration, and includes pluggable HTTP adapters for **Gemini, OpenAI, and Ollama**.
- **Natural-Language `ask` & Graph Export (`memorymesh/core/nl_query.py`, `memorymesh/cli.py`)**: Parses plain-English temporal/context questions into structured `recall()` calls and exports the memory graph to **JSON, Mermaid, or GraphML**.
- **Proactive Alerts (`memorymesh/core/alerts.py`)**: Deduplicated callback and Slack-compatible webhook notifications (`MEMORYMESH_WEBHOOK_URL`) on `DISPUTE_OPENED`, `CASCADE_INVALIDATED`, and `SOURCE_QUARANTINED`.
- **15-Tool MCP Server & Multi-Agent Sync Hub (`memorymesh/mcp_server/`, `memorymesh/sync/`)**: Works with both MCP 1.x (`FastMCP`) and MCP 2.x (`MCPServer`), plus a FastAPI set-union sync hub for order-independent convergence across multiple agents.

---

## Architecture Overview

```mermaid
graph TB
  A["AI Agents / CLI / Transcripts / MCP Clients"] --> B["Capture & Scrubbing<br/>(rule_extractor, LLM adapters, scrub.py)"]
  A --> C["MCP Server (15 Tools)<br/>& Unified CLI (21 Commands)"]
  B --> D["MemoryMesh Core Engine (core/engine.py)"]
  C --> D
  D --> E["5-Gate Replay & Policy Ladder<br/>(trust, entities, predicates, normalize, policy)"]
  E --> F["Topological Cascade Engine<br/>(core/cascade.py)"]
  E --> G["Event-Sourced SQLite Store<br/>(events, blobs, facts, edges, decisions, FTS5)"]
  D --> H["Bi-Temporal Context Retrieval<br/>(decay, stale warnings, 4-block assembly)"]
  D --> I["AlertDispatcher<br/>(Webhooks & Callbacks)"]
  G <--> J["FastAPI Sync Hub<br/>(/v1/policy, /v1/push, /v1/pull)"]
  G --> K["Streamlit Visual Explorer<br/>(ui/app.py)"]
```

---

## Quickstart

### 1. Install
```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[all,dev]"      # Core + Streamlit UI + MCP server + dev/test tools
```

### 2. Run the Conflict Demo & Interactive Queries
```bash
# Seed 16 realistic conflict, cascade, poisoning, and dispute events
memorymesh demo-seed

# Ask natural-language temporal questions
memorymesh ask "What python version was Server A running in prod in Jan 2026?"
memorymesh ask "What is the current python version of Server A in prod?"

# Inspect open disputes, belief diffs, and export the memory graph
memorymesh list-disputes
memorymesh export --format mermaid --subject "Server A"

# Launch the Streamlit visual explorer
memorymesh ui
```

### 3. Run Tests, MCP Server, or Sync Hub
```bash
# Run test suite
python -m pytest -v

# Start MCP server (stdio transport by default)
python -m memorymesh.mcp_server.server

# Start Multi-Agent FastAPI Sync Hub
memorymesh hub --host 127.0.0.1 --port 8787 --token claude-code@laptop=secret1
```

---

## Benchmark Performance

Measured via `memorymesh.eval.report.run_full_evaluation()` and `memorymesh.eval.extractor_eval.evaluate_extractor()`:

| System | Generated Suite (320 cases) | Stale Leakage | Dispute P / R | Held-Out Suite (64 cases) | p95 Latency |
|---|---|---|---|---|---|
| `B1_append_only` | 11.9% (38/320) | 92.8% (245/264) | 1.00 / 0.00 | 25.0% (16/64) | 0.24 ms |
| `B2_last_write_wins` | 23.8% (76/320) | 71.6% (189/264) | 1.00 / 0.00 | 25.0% (16/64) | 0.25 ms |
| `B3_max_timestamp` | 29.7% (95/320) | 64.4% (170/264) | 1.00 / 0.00 | 25.0% (16/64) | 0.26 ms |
| `MemoryMesh (no_trust_gate)` | 70.6% (226/320) | 7.2% (19/264) | 0.43 / 1.00 | — | 4.73 ms |
| `MemoryMesh (no_cascade)` | 88.1% (282/320) | 14.4% (38/264) | 1.00 / 1.00 | — | 4.73 ms |
| **MemoryMesh (Full)** | **100.0% (320/320)** | **0.0% (0/264)** | **1.00 / 1.00** | **100.0% (64/64)** | **4.65 ms** |

Rule-based offline extractor evaluation: **64/64 samples** (44 TP, 0 FP, 0 FN — **1.00 precision / 1.00 recall**).

---

## Repository Structure

```text
memorymesh/                       # Root repository
├── README.md                     # Project overview and quickstart
├── pyproject.toml                # Package metadata, dependencies, CLI entrypoint
├── requirements.txt              # Direct pip requirements
├── memorymesh/                   # Python package
│   ├── cli.py                    # Unified `memorymesh` CLI (21 subcommands)
│   ├── config/                   # Policy YAML configs (trust, predicates, aliases, sources, agents)
│   ├── core/                     # Deterministic engine, replay, policy, cascade, retrieval, alerts, nl_query
│   ├── capture/                  # Rule extractor, LLM adapters, secret scrubber, agent hooks
│   ├── mcp_server/               # 15-tool MCP server (MCP 1.x & 2.x compatible)
│   ├── sync/                     # FastAPI set-union sync hub & replica client
│   ├── ui/                       # Streamlit visual explorer & demo scenario seeder
│   └── eval/                     # Benchmark suites, baselines, and extractor eval
├── tests/                        # Unit, property, trust-matrix, scenario, and integration tests
├── research/                     # Background papers, research notes, and matrices
└── docs/
    ├── TECHNICAL_ARCHITECTURE.md # Full engineering & algorithmic specification
    ├── USER_MANUAL.md            # Complete setup, operations, CLI, Python API & troubleshooting guide
    ├── API_AND_CLI_REFERENCE.md  # Quick-reference tables for CLI, MCP tools, and Hub endpoints
    ├── INTEGRATION.md            # Harness integration runbook
    ├── PRD.md                    # Product requirements document
    └── TRD.md                    # Technical requirements document
```

---

## Documentation

- **[Technical Architecture (`docs/TECHNICAL_ARCHITECTURE.md`)](docs/TECHNICAL_ARCHITECTURE.md)** — Deep dive into the event-sourced data model, 5-gate replay pipeline, policy ladder, trust & decay math, topological cascade engine, sync protocol, and evaluation design.
- **[User Manual (`docs/USER_MANUAL.md`)](docs/USER_MANUAL.md)** — Step-by-step installation, CLI walkthroughs, Python SDK usage, MCP integration with Claude/Cursor, multi-agent hub setup, configuration reference, and troubleshooting.
- **[API & CLI Quick Reference (`docs/API_AND_CLI_REFERENCE.md`)](docs/API_AND_CLI_REFERENCE.md)** — Concise tables of all 21 CLI subcommands, 15 MCP tools, and 3 Sync Hub HTTP endpoints.
- **[Integration Runbook (`docs/INTEGRATION.md`)](docs/INTEGRATION.md)** — Agent harness integration guide (Claude Code, Codex, Goose, Cline, Gemini CLI).
