<p align="center">
  <img src="docs/assets/diagrams/hero-banner.png" alt="MemoryMesh — Conflict-Aware Bi-Temporal Memory for AI Agents" width="100%" />
</p>

<h1 align="center">MemoryMesh</h1>

<p align="center">
  <strong>Conflict-aware, bi-temporal, event-sourced long-term memory &amp; polyglot code graph for AI agents.</strong><br/>
  One central hidden brain (<code>~/.memorymesh/memory.db</code>) shared across Antigravity, Claude Code, Cursor, Codex, Gemini CLI, and Windsurf — with optional Vercel + Supabase multi-machine cloud sync.
</p>

<p align="center">
  <a href="docs/07-benchmarks-and-comparison.md"><img src="https://img.shields.io/badge/Conflict_Accuracy-100%25_(320%2F320)-00a8e8?style=flat-square&labelColor=00171f" alt="100% Conflict Accuracy" /></a>
  <a href="docs/07-benchmarks-and-comparison.md"><img src="https://img.shields.io/badge/Stale_Leakage-0.0%25-007ea7?style=flat-square&labelColor=00171f" alt="0.0% Stale Leakage" /></a>
  <a href="docs/07-benchmarks-and-comparison.md"><img src="https://img.shields.io/badge/p95_Recall_Latency-4.26_ms-003459?style=flat-square&labelColor=00171f" alt="4.26 ms p95" /></a>
  <a href="docs/06-cli-and-mcp-reference.md"><img src="https://img.shields.io/badge/MCP_Tools-13_core_%2F_26_full-00a8e8?style=flat-square&labelColor=00171f" alt="13 core / 26 full MCP Tools" /></a>
  <a href="docs/05-cloud-sync-and-deployment.md"><img src="https://img.shields.io/badge/Storage-Local_SQLite_%2B_Optional_Cloud-007ea7?style=flat-square&labelColor=00171f" alt="Local SQLite + Optional Cloud" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-Apache_2.0-003459?style=flat-square&labelColor=00171f" alt="Apache 2.0 License" /></a>
</p>

<p align="center">
  <a href="#60-second-quickstart">Quickstart</a> ·
  <a href="#the-5-unified-pillars">Architecture</a> ·
  <a href="#visual-product-tour">Product Tour</a> ·
  <a href="#honest-benchmarks--comparison">Benchmarks</a> ·
  <a href="docs/01-overview-and-architecture.md">Full Documentation</a> ·
  <a href="DEPLOY_VERCEL_SUPABASE.md">Cloud Deploy</a>
</p>

---

## Why MemoryMesh?

Standard vector RAG and chat-history memory are **time-blind** and **conflict-blind**. If January’s doc says `Flask` and March’s commit migrates to `FastAPI`, vector search hands both chunks to your agent and hopes for the best. If a teammate *proposes* switching to MongoDB in Slack, naive memory stores it as production truth.

**MemoryMesh replaces flat text chunks with a deterministic, event-sourced, bi-temporal belief graph:**
- **Zero stale leakage (`0.0%`):** Superseded facts transition to `HISTORICAL` instead of being deleted or leaked into current prompts.
- **Proposal vs. confirmed state:** Tentative ideas and conjectures are isolated so they never overwrite active decisions.
- **Disputes instead of hallucinated merges:** When equal-trust sources disagree, MemoryMesh marks both `DISPUTED`, sets `abstain=true`, and surfaces both verbatim quotes side by side.
- **Cross-predicate semantic checks & draft verification:** Catches free-text policy clashes (`auth_policy = "no cookies"` vs. `session_storage = "HTTP-only cookies"`) and verifies LLM drafts before you send them.
- **One central hidden brain (`~/.memorymesh/`):** Switch from **Antigravity** to **Claude Code** or **Cursor** with zero per-repo clutter and zero re-setup.

---

## The 5 Unified Pillars

<p align="center">
  <img src="docs/assets/diagrams/five-pillars-architecture.png" alt="MemoryMesh 5-Pillar Architecture" width="100%" />
</p>

| Pillar | What MemoryMesh Executes | Core Module |
|---|---|---|
| **1. Memory Graph** | Unified memory + polyglot code graph (Python, JS/TS, Go, Rust, Java, C/C++, SQL, MD/PDF) with **2–3-hop forward/reverse bi-temporal traversal**, Louvain communities, god-node centrality, and blast-radius reverse importers. | `core/multihop.py`, `core/graph_analytics.py`, `codegraph/store.py` |
| **2. Context-Aware Retrieval** | Multi-turn conversation query rewriting (resolves *"What is its database?"* and *"and in staging?"*), Anthropic-style contextual chunk enrichment, and auto-indexed local **ONNX (`fastembed`) / hashed n-gram** + FTS5 RRF hybrid search. | `core/context_retrieval.py`, `search/hybrid.py`, `search/embeddings.py` |
| **3. Temporal Reasoning** | True bi-temporal replay (`valid_from`/`valid_to` + `recorded_at`/`expired_at`), `as_of` & `known_at` point-in-time snapshots, chronological `history()`, and `diff(from, to)`. | `core/replay.py`, `core/nl_query.py` |
| **4. Contradiction Engine** | Deterministic conflict ladder (`320/320` + `64/64`), trust gating, echo-chamber defense, dependency cascades, **cross-predicate negation/mutual-exclusion detection**, and a **post-generation LLM draft verifier**. | `core/policy.py`, `core/cascade.py`, `core/semantic_contradiction.py` |
| **5. Provenance Tracker** | Append-only event log + SHA-256 content-addressed quote blobs, full `explain(fact_id)` decision audit trail, per-agent ledger with 1-click `Undo`, and hard GDPR `TOMBSTONE` redaction (`Forget`). | `core/store.py`, `core/engine.py` |

---

## 60-Second Quickstart

### 1. Install Once
```bash
pip install -e .
# Optional: enable neural ONNX dense embeddings (BAAI/bge-small-en-v1.5)
pip install -e ".[search]"
# Optional: enable tree-sitter AST extraction for polyglot CodeGraph
pip install "memorymesh[treesitter]"
```

Diff-aware PR verification (with edge provenance, invariant/decision checks, and cross-repo blast radius) is available via:
```bash
memorymesh verify-diff --base origin/main --format markdown
```
See `.github/workflows/memorymesh-verify-diff.yml` for the reusable GitHub Actions PR workflow.

Ingest merged GitHub PR decisions/review comments and export a 5-page interlinked Markdown repo wiki with:
```bash
memorymesh ingest-pr --repo owner/name --limit 10
memorymesh export-wiki --out .memorymesh/wiki
```

### 2. Wire Your AI Agents Globally (One-Time Setup)
```bash
memorymesh setup antigravity --global
memorymesh setup claude-code --global
memorymesh setup cursor --global
```
This initializes `~/.memorymesh/memory.db`, installs the Global MemoryMesh Skill (`SKILL.md`), and merges the MCP server config (**13 `core`** tools by default, or **26 `full`** with `--profile full`)—so all **10 supported harnesses** (`antigravity`, `claude-code`, `cursor`, `codex`, `gemini-cli`, `windsurf`, `vscode`/`copilot`, `opencode`, `zed`, `cline`/`roo`) share one brain across every repository with zero extra LLM API keys. Remote MCP clients can also connect over **Streamable HTTP MCP** at `/mcp` with **OAuth PKCE** support.

<p align="center">
  <img src="docs/assets/diagrams/central-home-harnesses.svg" alt="Central ~/.memorymesh/ Home & Multi-Harness Architecture" width="100%" />
</p>

### 3. Launch the Local Visual Explorer From Any Terminal
```bash
memorymesh
```
Opens the embedded React Workspace (`http://127.0.0.1:8787`) with Graph Explorer, 3-Column Knowledge Wiki, Memory Vault, Time Travel, Polyglot Code & Impact, Disputes & Draft Verifier, Live Comparison, Agent Ledger, and Connect & Sync.

### 4. Optional: Multi-Machine Cloud Sync (Vercel + Supabase Free Tier)
```bash
memorymesh cloud login https://<your-app>.vercel.app mm_tok_YOUR_SECRET_TOKEN
memorymesh cloud sync
```
Local agents keep running at **~4 ms offline**, while Laptop A and Laptop B converge cleanly to identical active beliefs, quotes, and disputes via set-union event sync. See [`DEPLOY_VERCEL_SUPABASE.md`](DEPLOY_VERCEL_SUPABASE.md).

---

## Visual Product Tour

### Multi-Hop Traversal & Context-Aware Query Rewriting
Ask *"What backend does Rahul's project use?"* to traverse `Rahul → CampusConnect → FastAPI` with verbatim quotes at every hop, then follow up with *"What is its database?"* — MemoryMesh rewrites the pronoun automatically and surfaces active cross-predicate clashes.

<p align="center">
  <img src="docs/assets/screenshots/graph-multihop.png" alt="Multi-Hop Graph Traversal in Inspector" width="49%" />
  <img src="docs/assets/screenshots/inspector-rewrite.png" alt="Context-Aware Query Rewrite & Semantic Contradictions" width="49%" />
</p>

### 3-Column Auto-Generated Knowledge Wiki & Memory Vault
Every entity and code subsystem gets a living Wiki page with active beliefs, open conflicts, source files, and verbatim quotes—paired with a searchable Memory Vault supporting 1-click `Explain` and GDPR `Forget`.

<p align="center">
  <img src="docs/assets/screenshots/knowledge-wiki.png" alt="3-Column Knowledge Wiki" width="49%" />
  <img src="docs/assets/screenshots/memory-vault.png" alt="Memory Vault with Provenance & Forget" width="49%" />
</p>

### Disputes, Cross-Predicate Semantic Clashes & LLM Draft Verifier
Resolve equal-trust disputes side by side, inspect cross-predicate negation/mutual-exclusion conflicts, and verify any LLM draft against active memory before sending.

<p align="center">
  <img src="docs/assets/screenshots/disputes-draft-verifier.png" alt="Cross-Predicate Semantic Contradictions & Draft Verifier" width="100%" />
</p>

### Multi-Machine Cloud Sync & Optional Supabase Auth Gate
Deploy a single Vercel project backed by Supabase Auth + RLS Postgres. Local mode runs with zero login friction; Cloud mode enables GitHub/Google/Email sign-in and per-laptop revocable `mm_tok_...` tokens.

<p align="center">
  <img src="docs/assets/screenshots/cloud-auth-gate.png" alt="Cloud Mode Supabase Auth Gate" width="49%" />
  <img src="docs/assets/screenshots/cloud-connect-sync.png" alt="Connect & Cloud Sync Token Manager" width="49%" />
</p>

---

## Honest Benchmarks & Comparison

All numbers below are reproducible via `python3 -m memorymesh.eval.report` and real repository scans (zero mocked results):

### Deterministic Conflict Resolution (`eval/report.py`)

| System | Generated Suite (320 cases) | Held-Out Suite (64 cases) | Stale Leakage | Dispute P / R | p95 Latency |
|---|---:|---:|---:|---:|---:|
| `B1_append_only` | 38/320 (11.9%) | 16/64 (25.0%) | 92.8% | 1.00 / 0.00 | 0.62 ms |
| `B2_last_write_wins` | 76/320 (23.8%) | 16/64 (25.0%) | 71.6% | 1.00 / 0.00 | 0.61 ms |
| `B3_max_timestamp` | 95/320 (29.7%) | 16/64 (25.0%) | 64.4% | 1.00 / 0.00 | 0.63 ms |
| **MemoryMesh** | **320/320 (100.0%)** | **64/64 (100.0%)** | **0.0%** | **1.00 / 1.00** | **4.26 ms** |

### MemoryMesh vs. Existing Ecosystem (Honest Trade-Offs)

| Capability | MemoryMesh | Graphify | Standard Vector RAG |
|---|---|---|---|
| **Conflict resolution & dispute ladder** | **✓** 100% deterministic + cross-predicate semantic checks | ◧ Repo memory notes; no dispute ladder | ✕ Returns conflicting chunks together |
| **Bi-temporal time travel (`as_of`, `diff`)** | **✓** Valid-time + recorded-time replay | ✕ Mutable snapshot rebuilt on push | ✕ Not supported |
| **Proposal vs. confirmed state** | **✓** Isolates proposals & conjectures | ✕ Not built-in | ✕ Treats suggestions as active facts |
| **Static code symbols (QuickCart real-repo test)** | ◧ 2,193 nodes · 2,620 edges (zero-dep polyglot) | **✓** 2,610 nodes · 6,045 edges (40-lang tree-sitter) | ✕ Flat text chunks only |
| **Knowledge & Repo Wiki** | **✓** Living belief + subsystem Wiki (0 extra LLM cost) | **✓** Deep cloud-LLM prose onboarding Wiki | ✕ None |
| **User deletion & rollback** | **✓** Hard GDPR `TOMBSTONE` + 1-click `Undo` ledger | ◧ Manual repo/note deletion | ◧ Manual vector deletion |
| **Local-first + Multi-machine Cloud Sync** | **✓** Central `~/.memorymesh/` + Vercel/Supabase sync | **✓** Open-source CLI + cloud platform | ◧ Often requires cloud vector DB |

---

## Documentation Handbook (`docs/`)

| Guide | What You’ll Learn |
|---|---|
| **[01 · Overview & Architecture](docs/01-overview-and-architecture.md)** | Event-sourced SQLite design, 5 unified pillars, data model (`events`, `blobs`, `facts`, `ws_claim_vec`), and core architecture diagrams. |
| **[02 · Quickstart & Agent Harnesses](docs/02-quickstart-and-harnesses.md)** | Installing once, central `~/.memorymesh/` home, wiring Antigravity / Claude Code / Cursor / Codex / Gemini CLI / Windsurf, Global `SKILL.md`, git hooks, and `watch` daemon. |
| **[03 · The 5 Pillars Deep Dive](docs/03-five-pillars-deep-dive.md)** | Conflict ladder rules, cross-predicate semantic engine, post-gen draft verifier, 2–3-hop bi-temporal traversal, query rewriting, and ONNX contextual vectors. |
| **[04 · Web UI & Knowledge Wiki Guide](docs/04-web-ui-and-wiki-guide.md)** | Complete visual walkthrough of all 12 Web UI views with screenshots and tips. |
| **[05 · Multi-Machine Cloud Sync & Deployment](docs/05-cloud-sync-and-deployment.md)** | Vercel + Supabase architecture, RLS security model, revocable `mm_tok_...` tokens, and `memorymesh cloud` CLI commands. |
| **[06 · CLI, MCP & REST API Reference](docs/06-cli-and-mcp-reference.md)** | Full command manual for every CLI subcommand (`doctor`, `prune`, `retract-claim`, `ttl_days`), all 13 `core` / 26 `full` MCP tools, and every FastAPI `/api/*` + `/v1/*` endpoint. |
| **[07 · Benchmarks & Verification](docs/07-benchmarks-and-comparison.md)** | Reproducing the `320/320` + `64/64` conflict suite, extractor eval, 2-laptop CLI sync E2E, and 5-pillar test suite. |
| **[08 · Configuration & Schema Customization](docs/08-configuration-and-schema-customization.md)** | Customizing `predicates.yaml`, `aliases.yaml`, `trust.yaml` authority tiers, and all environment variables. |
| **[09 · Security, Privacy & Prompt-Injection Defense](docs/09-security-and-privacy.md)** | Local vs. cloud data boundary, GDPR `TOMBSTONE` redaction, prompt-injection scanning, and Supabase RLS. |
| **[10 · Troubleshooting & FAQ](docs/10-troubleshooting-and-faq.md)** | Fixing MCP setup, `fastembed` SSL fallback, port conflicts, DB backup/reset, and Vercel bundle limits. |

---

## Running Tests & Benchmarks Locally

```bash
# Install the package and developer test tools
python -m pip install -e '.[dev]'

# Pytest regression suite (core, bi-temporal, extractor, graph, API/MCP, eval)
python -m pytest tests/ -v

# Deterministic conflict benchmark (320 generated + 64 held-out cases)
python -m memorymesh.eval.report

# LoCoMo-10 external benchmark; download locomo10.json from snap-research/locomo
# and pass its path. --limit 20 is a quick smoke run; --no-llm is offline.
python -m memorymesh.eval.industry_benchmark \\
  --locomo-path /path/to/locomo10.json --no-llm \\
  --output eval/results/locomo10_offline.json

# LongMemEval adapter accepts the upstream JSON file when available
python -m memorymesh.eval.industry_benchmark \\
  --longmemeval-path /path/to/longmemeval_s.json
```

The LoCoMo adapter reports token-F1/EM and evidence recall@k using a local BM25-style diagnostic retriever over transcript turns; it does **not** measure MemoryMesh production hybrid retrieval. Its offline extractive score is not directly comparable to published LLM-answerer/judge scores. Configure `MEMORYMESH_LLM_API_KEY` for answer synthesis, and compare only runs with the same answerer, judge, and retrieval cutoff. See `eval/results/locomo10_offline.json` for the full locally run diagnostic result. LLM extraction defaults to `MEMORYMESH_EXTRACTOR=auto` (configured provider, then deterministic rules); set `MEMORYMESH_EXTRACTOR=rules` to force no-network operation.

---

## License

MemoryMesh is licensed under the [Apache License 2.0](LICENSE).

