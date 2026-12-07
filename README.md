# MemoryMesh — Conflict-Aware, Bi-Temporal, Event-Sourced Long-Term AI Memory

**MemoryMesh** is a deterministic, conflict-aware long-term memory system for AI coding agents and multi-project repositories. Instead of blindly appending snippets (`Store -> Retrieve -> Generate`), MemoryMesh evaluates incoming facts using valid-time and transaction-time tracking, source trust tiers, project/workspace scoping, unit normalization, dependency cascades, Python AST code graphs, hybrid FTS5 + vector search, and prompt-injection quarantine.

---

## Core Capabilities (Phases 0–5)

- **Deterministic Belief-Revision Policy Engine ([core/policy.py](core/policy.py))**: Evaluates every incoming claim into explicit outcomes (`ADD`, `CORROBORATE`, `COEXIST_SCOPED`, `REFINE_SCOPED`, `MODIFY`, `REPLACE_UPDATE`, `DISPUTE`, `REJECT`, `QUARANTINE`) instead of silently overwriting or duplicating facts.
- **Bi-Temporal Replay & Staleness Tracking ([core/replay.py](core/replay.py), [core/retrieval.py](core/retrieval.py), [core/trust.py](core/trust.py))**: Tracks world validity (`valid_from`, `valid_to`) separately from system knowledge time (`recorded_at`, `known_at`), supports `as_of` / `diff` queries, applies retrieval-time half-life decay, and emits `stale_warnings` without mutating the append-only event log.
- **Provenance, Echo Defense & Dependency Cascades ([core/store.py](core/store.py), [core/cascade.py](core/cascade.py), [capture/](capture/))**: Verifies verbatim quotes against content-addressed episodes, scrubs API keys/secrets before storage, rejects assistant echoes, normalizes units, and cascades invalidation across `<=`, `>=`, `==`, `!=`, `in` dependencies.
- **Workspaces, Multi-Project Scoping & SQL Pushdown ([workspace.py](workspace.py), [registry.py](registry.py), [scope.py](scope.py), [scope_sql.py](scope_sql.py))**: Shares one SQLite WAL database per workspace across multiple repositories using `project:<id>/...` and `workspace:<id>/...` namespaces, enforcing visibility inside SQLite FTS5 queries before `LIMIT`.
- **Zero-LLM Project Scanners & Incremental Updates ([scan/](scan/))**: Deterministically scans `pyproject.toml`, `requirements*.txt`, `.python-version` / `runtime.txt`, `Dockerfile` / `docker-compose.yml`, `.github/workflows/*.yml`, `Makefile`, and `.env.example` (19 predicates), updates incrementally (`memorymesh update`), retracts claims from deleted or emptied files, mines commit decision candidates, and manages opt-in git hooks (`memorymesh hooks`).
- **Python AST Code Graph & Impact Analysis ([codegraph/](codegraph/))**: Builds rebuildable `ws_code_nodes`, `ws_code_edges`, and `ws_claim_refs` tables from stdlib `ast` (including `src/` package layouts), traces direct/transitive reverse importers and related tests (`impact`), links facts to modules/classes, and exports JSON, Mermaid, or GraphML.
- **Hybrid FTS5 + Local Vector Search ([search/](search/))**: Fuses scoped FTS5 results, `ws_claim_vec` cosine similarity (zero-dependency `HashedNgramEmbedder` by default, or optional ONNX via `fastembed`), and 1-hop code-graph proximity facts with Reciprocal Rank Fusion (`rrf_fuse`).
- **Prompt-Injection Defense & Stale Verification ([scan/injection.py](scan/injection.py), [scan/verify.py](scan/verify.py))**: Flags directive overrides, hidden/bidi Unicode, and agent-targeted HTML comments; downgrades suspicious claims/transcripts to `EXTERNAL_UNTRUSTED` (`QUARANTINED`) across MCP/capture and filters them from `get_context`. `memorymesh verify` performs non-destructive drift (`DRIFT`, `ORPHAN`, `UNTRACKED`) and injection audits.
- **Token-Budgeted Context, 24-Tool MCP Server & Solo Cloud Sync**: Ships with budgeted `get_context`, a 24-tool MCP server (`MCPServer` / `FastMCP`) supporting multi-repo dynamic `path` routing, turnkey `setup` for Antigravity and Claude Code, Dockerized FastAPI sync (`memorymesh cloud` / `hub` / `sync`), and clean Python/JSON/HTML interfaces for custom UIs.

---

## Architecture Overview

```mermaid
flowchart TB
  A["Coding Agents / CLI (37 Commands) / 24-Tool MCP Server"] --> B["Capture, Scanners (7 File Scanners) & Injection Guard"]
  B --> C["MemoryMesh Core Engine (core/engine.py)"]
  C --> D["5-Gate Replay & Policy Ladder (trust, entities, predicates, cascade)"]
  D --> E["SQLite WAL Store (events, blobs, facts, claim_fts, ws_projects)"]
  C --> F["Derived Intelligence (codegraph AST tables & ws_claim_vec)"]
  E --> G["Bi-Temporal & Hybrid Context Assembly (context/builder.py)"]
  F --> G
  E <--> H["FastAPI Set-Union Sync Hub (hub / cloud sync)"]
  E --> I["Your Interface (Python SDK, JSON CLI, MCP & Graph Exports)"]
  F --> I
```

---

## Quickstart

### 1. Installation

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate

pip install -e .
```

Optional ONNX embeddings (`fastembed`, e.g., `BAAI/bge-small-en-v1.5`) instead of the built-in zero-dependency `HashedNgramEmbedder`:

```bash
pip install -e ".[search]"
```

### 2. Multi-Project Workspace, Scanning & Verification Workflow

```bash
# 1. Initialize a workspace root (or pass create_workspace=true via MCP init_project)
memorymesh workspace init . --id acme

# 2. Scan and register projects (deterministic; stores 19 config/dep/CI predicates)
memorymesh init ./services/api
memorymesh init ./services/web

# 3. Preview token-budgeted context an agent receives at session start
memorymesh context --project api --query "postgres timeout" --budget 1500

# 4. Build Python AST code graph & inspect reverse importers/tests/linked facts
memorymesh graph build --project api
memorymesh graph impact --project api pkg/core.py

# 5. Hybrid semantic + keyword + code-graph search
memorymesh search query "database pool invariant" --scope project --project api

# 6. Read-only check for file-vs-memory drift or prompt injection (exits 0 clean, 1 on issues)
memorymesh verify --project api

# 7. Sync changed/emptied/deleted files into memory & install git post-commit hooks
memorymesh update --project api
memorymesh hooks install --project api

# 8. Open the local visual memory & code-graph explorer in your browser
memorymesh ui --host 127.0.0.1 --port 8787
```

### 3. Harness Setup & MCP Server (Antigravity / Claude Code)

```bash
# Configure MCP, hooks, and rules for your harness (use --dry-run to preview)
memorymesh setup antigravity
memorymesh setup claude-code

# Start the 24-tool MCP server directly (stdio by default)
python -m memorymesh.mcp_server.server
```

When run globally from any directory without `MEMORYMESH_ROOT`, MCP tools (`get_context`, `init_project`, `update_project`, `project_status`, `project_pending`, `impact`, `verify_project`, `remember`, `recall`, `history`, etc.) accept an optional `path` parameter and route automatically to `<repo>/.memorymesh/memory.db`.

### 4. Solo Cloud Sync (Hub + Docker)

```bash
# Start an authenticated sync hub (or `docker compose up` using Dockerfile/docker-compose.yml)
memorymesh hub --host 127.0.0.1 --port 8787 --token claude-code@laptop=your-secret-token

# Configure a workspace and sync across machines (set-union event convergence)
export MEMORYMESH_HUB_TOKEN="your-secret-token"
memorymesh cloud set-hub http://127.0.0.1:8787
memorymesh cloud status
memorymesh cloud sync
```

### 5. Python SDK, Natural-Language `ask` & Graph Export (For Custom Interfaces)

```bash
# Seed realistic conflict, cascade, poisoning, and dispute scenarios
memorymesh demo-seed

# Natural-language bi-temporal queries and standalone interactive graph export
memorymesh ask "What python version was Server A running in prod in Jan 2026?"
memorymesh export --format html --out graph.html
```

Or embed MemoryMesh directly inside your own backend/interface:

```python
from pathlib import Path
from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.context.builder import build_context
from memorymesh.core.engine import MemoryMesh
from memorymesh.locate import locate
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.verify import verify_project
from memorymesh.search.hybrid import VectorIndex, hybrid_search

repo = Path("./my-project")
init_project(InitOptions(path=repo, create_workspace=True))

loc = locate(path=repo)
mm = MemoryMesh(db_path=str(loc.db_path))

# Hybrid FTS5 + vector search + AST code graph + drift check
vi = VectorIndex(loc.db_path)
vi.sync_from_facts(mm.store.list_facts())
hits = hybrid_search(mm, vi, "database timeout", scope_filter=(loc.ws.workspace_id, loc.project_id, "project"))

cg = CodeGraphStore(loc.db_path)
cg.build_project(loc.project_id, loc.project_dir)
report = verify_project(loc.project_dir, loc.project_id, mm)
ctx = build_context(loc, query="architecture", budget_tokens=1500, mesh=mm)
mm.close()
```

---

## CLI & MCP Reference Summary

### CLI Command Groups (`37` top-level commands)

| Group | Commands | Purpose |
|---|---|---|
| **Core Memory** | `remember`, `recall`, `history`, `explain`, `ask`, `brief`, `diff`, `export`, `demo-seed` | Commit, query (`as_of`/`known_at`), explain, diff, and export beliefs |
| **Admin & Schema** | `list-disputes`, `resolve`, `retract`, `forget`, `review-queue`, `promote-predicate`, `register-alias` | Resolve disputes, retract/tombstone episodes, promote schemas & aliases |
| **Capture & Sync** | `capture`, `ingest`, `hub`, `sync`, `cloud set-hub\|status\|sync` | Transcript ingestion (with scrubbing) and authenticated hub sync |
| **Workspace & Scan** | `workspace init`, `project add\|list\|remove\|discover`, `status`, `init`, `update`, `pending`, `hooks` | Multi-project manifests, deterministic scans, deltas, and git hooks |
| **Context & Setup** | `context`, `setup antigravity\|claude-code` | Budgeted context preview and harness configuration |
| **Intelligence & Verify** | `graph build\|impact\|explain\|export`, `search index\|query`, `verify`, `init-codebase`, `graph-stats`, `install-hooks` | Python AST code graphs, hybrid RRF search, drift/injection verification, and legacy codebase indexing |

### MCP Tools (`24` tools: 17 core + 7 workspace & intelligence)

- **Core (17):** `remember`, `recall`, `history`, `explain`, `list_disputes`, `resolve_dispute`, `retract_episode`, `forget_episode`, `sync`, `ingest_transcript`, `diff_beliefs`, `export_graph`, `index_codebase`, `graph_insights`, `ask`, `promote_predicate`, `register_alias`
- **Workspace & Phase 5 Intelligence (7):** `get_context`, `project_status`, `init_project`, `update_project`, `project_pending`, `impact`, `verify_project`

---

## Benchmarks & Performance Budgets

### Conflict Resolution & Bi-Temporal Evaluation (`eval/report.py`)

Measured on `eval/cases_heldout_64.json` and the 320-case generated conflict benchmark:

| System | Generated Suite (320 cases) | Stale Leakage (Gen) | Dispute P / R | Held-Out Suite (64 cases) | Stale Leakage (Held-Out) | p95 Latency |
|---|---|---|---|---|---|---|
| `B1_append_only` | 11.9% (38/320) | 92.8% (245/264) | 1.00 / 0.00 | 25.0% (16/64) | 100.0% (32/32) | 1.5–2.4 ms |
| `B2_last_write_wins` | 23.8% (76/320) | 71.6% (189/264) | 1.00 / 0.00 | 25.0% (16/64) | 100.0% (32/32) | 1.5–3.1 ms |
| `B3_max_timestamp` | 29.7% (95/320) | 64.4% (170/264) | 1.00 / 0.00 | 25.0% (16/64) | 100.0% (32/32) | 1.3–2.5 ms |
| `MemoryMesh (no_trust_gate)` | 70.6% (226/320) | 7.2% (19/264) | 0.43 / 1.00 | — | — | 21.8 ms |
| `MemoryMesh (no_cascade)` | 88.1% (282/320) | 14.4% (38/264) | 1.00 / 1.00 | — | — | 22.1 ms |
| **MemoryMesh (Full)** | **100.0% (320/320)** | **0.0% (0/264)** | **1.00 / 1.00** | **100.0% (64/64)** | **0.0% (0/32)** | **22.0 ms** |

### Phase 5 Scale & Latency Budgets (5,000-File Synthetic Repository)

| Operation | Measured | Target Budget |
|---|---|---|
| `init_project` (5,000 Python files + `pyproject.toml`) | **1.730 s** | `< 60.0 s` |
| No-op `update_project` | **1.652 s** | `< 2.0 s` |
| `CodeGraphStore.build_project` (5,000 Python AST files) | **5.564 s** | — |
| `build_context` / `get_context` p95 | **228.84 ms** | `< 300.0 ms` |

---

## Repository Structure

```text
.
├── .github/workflows/ci.yml      # GitHub Actions pytest + 64-case eval CI gate
├── docs/                         # Architecture, PRD, TRD, manual, API/CLI & integration docs
├── tests/                        # Unit, property, scenario, trust-matrix, and Phase 1–5 suites
└── memorymesh/                   # Installable package & Docker context
    ├── README.md                 # Project overview & quickstart
    ├── pyproject.toml            # Dependencies, [search]/[mcp]/[dev] extras, entrypoints
    ├── Dockerfile                # Container image for sync hub / CLI
    ├── docker-compose.yml        # Authenticated hub compose service
    ├── AGENTS.md                 # Shared memory agent usage rules
    ├── workspace.py              # Workspace & project config manifests (.memorymesh/*.toml)
    ├── registry.py               # Project, file-index, finding, pending & lock SQLite registry
    ├── scope.py / scope_sql.py   # Subject qualification & SQLite FTS visibility filters
    ├── locate.py / tokens.py     # Project/workspace discovery & token estimation
    ├── cli.py / cli_*.py         # Unified CLI (`workspace`, `init`, `update`, `cloud`, `graph`, `verify`, `search`, ...)
    ├── core/                     # Event-sourced engine, policy ladder, replay, cascade, retrieval, alerts, nl_query
    ├── scan/                     # Deterministic file scanners, diff/update, git hooks, injection guard, verify
    ├── codegraph/                # Python stdlib AST parser, ws_code_* tables, impact & export
    ├── search/                   # Hashed n-gram + optional ONNX embeddings, ws_claim_vec, RRF hybrid search
    ├── context/                  # Token-budgeted get_context reader & builder
    ├── harness/                  # Claude Code / Antigravity setup & hook integration ops
    ├── integrations/             # Antigravity rules & Claude Code MCP/settings templates
    ├── mcp_server/               # 24-tool MCP server (`MCPServer` / `FastMCP`) with multi-repo routing
    ├── capture/                  # Transcript extractor, LLM adapters, secret scrubbing & legacy hooks
    ├── web_api.py                # FastAPI REST endpoints & built SPA server for `memorymesh ui` / `hub`
    ├── web_ui/ & web_static/     # React + TypeScript local graph/vault/timeline/impact interface
    ├── sync/                     # FastAPI set-union hub (`/v1/policy`, `/v1/push`, `/v1/pull`) & client
    ├── scripts/                  # Diagnostic scripts (e.g. `compare_events.py`)
    └── eval/                     # Conflict/held-out suites, baselines & real-repo eval harness
```

---

## Documentation (`../docs/`)

- **[Technical Architecture](../docs/TECHNICAL_ARCHITECTURE.md)** — Event-sourced data model, 5-gate replay pipeline, policy ladder, trust & decay math, cascade engine, sync protocol, and eval design.
- **[User Manual](../docs/USER_MANUAL.md)** — Installation, CLI walkthroughs, Python SDK usage, MCP integration, hub setup, and troubleshooting.
- **[API & CLI Reference](../docs/API_AND_CLI_REFERENCE.md)** — Core CLI subcommands, MCP tools, and Sync Hub HTTP endpoints.
- **[Integration Runbook](../docs/INTEGRATION.md)** — Agent harness integration guide (Claude Code, Codex, Antigravity, Gemini CLI, etc.).
- **[PRD](../docs/PRD.md)** & **[TRD](../docs/TRD.md)** — Product and technical requirements specifications.
