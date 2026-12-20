# 06 · CLI, MCP & REST API Reference

Complete reference for all MemoryMesh CLI subcommands, the **13 `core` / 26 `full` MCP tools**, and all **FastAPI REST endpoints**.

---

## 1. CLI Command Reference

### Daily Workspace & Web UI
| Command | Description | Example |
|---|---|---|
| `memorymesh` | Bare command — launches the local Web UI (`http://127.0.0.1:8787`) | `memorymesh` |
| `memorymesh ui [--host 127.0.0.1] [--port 8787] [--classic]` | Launch React + FastAPI Web UI (or legacy Streamlit UI with `--classic`) | `memorymesh ui --port 8790` |
| `memorymesh ask "<question>"` | Context-aware, multi-hop, bi-temporal natural-language QA | `memorymesh ask "What backend does Rahul's project use?"` |
| `memorymesh status` | Show workspace root, registered projects, and memory counts | `memorymesh status` |
| `memorymesh doctor [--path .] [--json]` | Run health checks (DB, agent trust, MCP wiring, hooks, embeddings, sync) | `memorymesh doctor` |
| `memorymesh prune [--dry-run] [--path .]` | Expire and retract facts past their `ttl_days` / `valid_to` window | `memorymesh prune --dry-run` |
| `memorymesh workspace init [path]` | Initialize a local `.memorymesh/` workspace in a directory | `memorymesh workspace init .` |
| `memorymesh project add\|list\|remove\|discover` | Manage projects inside a workspace | `memorymesh project list` |

### Repository Scanning, CodeGraph & Automation
| Command | Description | Example |
|---|---|---|
| `memorymesh init [--path .] [--project <id>]` | Scan configs/docs/git history and build the polyglot CodeGraph | `memorymesh init` |
| `memorymesh update [--project <id>]` | Incremental rescan of modified files & CodeGraph since last commit | `memorymesh update` |
| `memorymesh verify [--project <id>]` | Non-destructive drift check (memory vs. disk) + prompt-injection scan | `memorymesh verify` |
| `memorymesh verify-diff [--base <ref>] [--diff-file <path>] [--format text\|json\|markdown] [--strict] [--project <id>]` | Diff-aware PR check against active invariants/decisions/draft contradictions with CodeGraph & cross-repo blast radius | `memorymesh verify-diff --base origin/main --format markdown` |
| `memorymesh ingest-pr [--repo owner/name] [--pr N] [--limit 10] [--pr-json <file>] [--project <id>] [--db <path>] [--json]` | Ingest merged GitHub PR titles, bodies, and review/discussion comments with bi-temporal `valid_from` and provenance | `memorymesh ingest-pr --repo owner/name --limit 10` |
| `memorymesh export-wiki [--out <dir>] [--project <id>] [--db <path>] [--json]` | Export a 5-page interlinked Markdown repo wiki (`README.md`, `architecture.md`, `invariants.md`, `disputes.md`, `dependencies.md`) | `memorymesh export-wiki --out .memorymesh/wiki` |
| `memorymesh pending [--project <id>]` | List pending agent documentation/commit review tasks | `memorymesh pending` |
| `memorymesh graph build\|impact\|explain\|export` | Build Python/polyglot CodeGraph (with optional `pip install "memorymesh[treesitter]"`, edge provenance, and cross-repo blast radius), check impact, or export | `memorymesh graph impact --file core/engine.py` |
| `memorymesh search index\|query` | Build/refresh `ws_claim_vec` or run hybrid FTS5 + vector search | `memorymesh search query "auth cookies"` |
| `memorymesh setup <harness> --global [--profile core\|full]` | Install global `SKILL.md` + MCP config across **10 supported harnesses** (`antigravity`, `claude-code`, `cursor`, `codex`, `gemini-cli`, `windsurf`, `vscode` / `copilot`, `opencode`, `zed`, `cline` / `roo`) | `memorymesh setup gemini-cli --global` |
| `memorymesh hooks install\|status\|uninstall` | Install git post-commit/merge/checkout hooks for incremental sync | `memorymesh hooks install` |
| `memorymesh watch [--path .] [--interval 1.0]` | Background file-watcher daemon keeping memory & CodeGraph live | `memorymesh watch` |

### Bi-Temporal Memory, Disputes, Provenance & Export
| Command | Description | Example |
|---|---|---|
| `memorymesh remember --subject S --predicate P --value V --quote Q [--ttl-days N]` | Store a durable claim with verbatim quote provenance and optional `ttl_days` expiration | `memorymesh remember --subject api --predicate database --value PostgreSQL --quote "Prod uses PostgreSQL"` |
| `memorymesh recall [--subject S] [--predicate P] [--intent current\|as_of\|history\|disputes\|impact]` | Query active, historical, disputed, or impact-linked facts | `memorymesh recall --subject api --intent as_of --as-of 2026-02-01T00:00:00Z` |
| `memorymesh history --subject S [--predicate P]` | Print chronological belief timeline for an entity | `memorymesh history --subject api` |
| `memorymesh diff --from T1 --to T2 [--subject S]` | Compare derived belief states between two timestamps | `memorymesh diff --from 2026-01-01T00:00:00Z --to 2026-04-01T00:00:00Z` |
| `memorymesh explain --fact-id <id>` | Inspect full provenance (episode, quote blob, evidence, decisions) | `memorymesh explain --fact-id <id>` |
| `memorymesh list-disputes` / `resolve` | List open disputes or resolve with `--winner`, `--losers`, `--reason` | `memorymesh list-disputes` |
| `memorymesh retract-claim` / `retract` / `forget` | Withdraw a single claim (`retract-claim`), retract episode (`retract`), or hard GDPR tombstone redaction (`forget`) | `memorymesh retract-claim --fact-id <id> --reason "Superseded"` |
| `memorymesh review-queue` / `promote-predicate` / `register-alias` | Inspect pending schema items, promote predicates, or bind entity aliases (defaults to `admin@local`) | `memorymesh promote-predicate --name cache_backend --cardinality single` |
| `memorymesh graph-stats` / `export --format <fmt>` | Inspect Louvain communities/god nodes or export (`json`, `mermaid`, `graphml`, `html`, `wiki-md`, `SUMMARY.md`) | `memorymesh export --format wiki-md --out WIKI.md` |
| `memorymesh brief` / `capture` / `ingest` / `demo-seed` | Session-start briefing, transcript capture/ingest, or demo data seeding | `memorymesh brief --subjects api-gateway db-1` |

### Cloud Sync & Self-Hosted Hub
| Command | Description | Example |
|---|---|---|
| `memorymesh cloud login <url> <token>` | Verify bearer token, save `~/.memorymesh/cloud.json` (`0600`), and sync (`MEMORYMESH_AUTO_SYNC=0` disables auto-sync) | `memorymesh cloud login https://app.vercel.app mm_tok_...` |
| `memorymesh cloud sync [--json]` | Bidirectional set-union push/pull + deterministic replay | `memorymesh cloud sync --json` |
| `memorymesh cloud status` | Show hub URL, masked token prefix, `last_sync`, and local DB counts | `memorymesh cloud status` |
| `memorymesh cloud logout` | Remove `~/.memorymesh/cloud.json` from this machine | `memorymesh cloud logout` |
| `memorymesh hub` / `memorymesh sync` | Run a standalone local FastAPI sync hub or push/pull directly | `memorymesh hub --port 8787 --insecure-dev` |

---

## 2. MCP Server Tools (13 `core` / 26 `full` Exact Tools)

Start the stdio MCP server manually with `python -m memorymesh.mcp_server.server` (default `core` profile exposes 13 tools; `--profile full` or `MEMORYMESH_MCP_PROFILE=full` exposes all 26 tools).

Remote clients can also connect over **Streamable HTTP MCP** at the `/mcp` endpoint with **OAuth PKCE** authentication support (in addition to stdio transport).

### Core Memory & Graph Tools (`mcp_server/server.py` — 19 Tools)
| Tool Name | Purpose |
|---|---|
| `remember` | Commit a structured factual claim (with optional `ttl_days`) and get the deterministic merge decision |
| `remember_note` | Capture a free-text note/decision snippet (extracts claims automatically with optional `ttl_days`) |
| `recall` | Query memory with intent routing (`current`, `as_of`, `history`, `disputes`, `impact`) |
| `ask` | Ask a natural-language question against bi-temporal context-aware memory |
| `history` | Return the full chronological version chain for an entity and optional predicate |
| `diff_beliefs` | Compare belief states between two timestamps (`from_time` → `to_time`) |
| `explain` | Explain a fact's episode provenance, evidence, graph edges, and decisions |
| `list_disputes` | List open disputes and items in the human review queue |
| `resolve_dispute` | Admin-only: resolve an open dispute by selecting winner and loser claims |
| `retract_claim` | Admin-only: withdraw a single claim by `fact_id` without retracting unrelated claims in the episode |
| `retract_episode` | Admin-only: retract an episode and replay to remove its influence |
| `forget_episode` | Admin-only: tombstone an episode (redact raw text while preserving audit hash) |
| `promote_predicate` | Admin-only: promote an unmapped predicate into the active schema |
| `register_alias` | Admin-only: bind a new alias to a canonical entity |
| `ingest_transcript` | Ingest a JSON/JSONL session transcript file into MemoryMesh |
| `index_codebase` | Initialize or incrementally index a codebase into bi-temporal memory |
| `graph_insights` | Analyze graph communities, god nodes, code-chat bridges, and k-hop neighborhood |
| `export_graph` | Export the derived memory graph as `json`, `mermaid`, `graphml`, or interactive `html` |
| `sync` | Push local events to and pull remote events from the MemoryMesh hub |

### Workspace & CodeGraph Tools (`mcp_server/workspace_tools.py` — 7 Tools)
| Tool Name | Purpose |
|---|---|
| `get_context` | Assemble the compact session-start briefing (active beliefs, open disputes, warnings, `SUMMARY.md`) |
| `project_status` | Return current workspace/project registration, scan timestamp, and memory counts |
| `init_project` | Initialize a repository inside the central workspace, run scanners, and build CodeGraph |
| `update_project` | Run incremental repo rescan and CodeGraph update since last scan |
| `project_pending` | List pending agent review tasks (docs/commits queued by scanners) |
| `impact` | Compute reverse importers, affected tests, and linked facts for a file path |
| `verify_project` | Dry-run drift check (memory vs. live files) and prompt-injection scan |

---

## 3. REST API Endpoints (`web_api.py` & `api/index.py`)

### Workspace, Graph & Wiki
| Method & Path | Purpose |
|---|---|
| `GET /api/mode` | Returns `{"mode": "local"\|"cloud", "auth_required": bool, "db_path", "supabase_url", "supabase_anon_key"}` |
| `GET /api/overview` | Workspace summary (`workspace_id`, `workspace_root`, `db_path`, `projects`, `counts`) |
| `GET /api/projects` | List registered projects with file, symbol, and fact counts |
| `POST /api/projects/connect` | Register and scan a local repository into the workspace |
| `GET /api/graph` | Unified / memory / code graph nodes, edges, communities, and god nodes |
| `GET /api/wiki` | Auto-generated 3-column Wiki pages (`pages`, `total_pages`, `workspace_id`) |
| `GET /api/facts` | Filterable fact vault (`status`, `q`, `as_of`, `known_at`, `project`) |
| `GET /api/facts/{fact_id}/explain` | Complete provenance audit trail (episode, quote blob, decision rationale) |
| `GET /api/history` & `GET /api/diff` | Bi-temporal timeline and point-to-point belief diff |

### Pillars 3, 4 & 5 Intelligence
| Method & Path | Purpose |
|---|---|
| `POST /api/ask` | Context-aware multi-turn QA (`question`, `session_id`, `conversation_history`) returning `rewritten_query`, `graph_paths`, `semantic_contradictions`, and `result` |
| `GET /api/traverse` | 2-to-3-hop forward/reverse bi-temporal traversal (`start`, `predicate`, `direction`, `max_hops`, `as_of`) |
| `GET /api/contradictions/semantic` | Cross-predicate negation & mutual-exclusion contradiction scan (`?subject=`) |
| `POST /api/verify-draft` | Post-generation LLM draft verifier (`draft_text`, `subject`) returning `grounded` + flagged `contradictions` |
| `POST /api/compare` | Live side-by-side MemoryMesh vs. Naive Append-Only comparison |
| `GET /api/search` & `POST /api/context` | Hybrid FTS5 + ONNX/HashedNgram RRF search and token-budgeted context assembly |

### Mutations, Verification, Ledger & Cloud Sync
| Method & Path | Purpose |
|---|---|
| `POST /api/remember` & `POST /api/ingest` | Record structured claims or ingest raw chat/notes text |
| `POST /api/retract` & `POST /api/forget` | Rollback episode or hard GDPR tombstone redaction |
| `GET /api/disputes` & `POST /api/disputes/resolve` | List open disputes/review queue and resolve disputes |
| `POST /api/aliases/merge` & `POST /api/predicates/promote` | Bind entity alias or promote unmapped predicate into active schema |
| `GET /api/verify` & `POST /api/update` | Run drift + prompt-injection check or trigger incremental repo rescan |
| `GET /api/codegraph/impact` & `POST /api/codegraph/rebuild` | Compute file blast radius or rebuild polyglot CodeGraph |
| `GET /api/activity` | Multi-agent append-only event ledger (`?limit=`) |
| `GET/POST/DELETE /api/tokens` & `/api/tokens/{token_id}` | Manage revocable `mm_tok_...` device sync tokens |
| `POST /v1/push` & `GET /v1/pull` | Multi-machine set-union event + `_blobs` sync endpoints (plus `GET /api/cloud/overview` on Vercel `api/index.py`) |

---

Next: **[07 · Benchmarks & Verification →](07-benchmarks-and-comparison.md)**
