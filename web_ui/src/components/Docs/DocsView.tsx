import {
  ArrowLeft,
  ArrowRight,
  BarChart3,
  BookOpen,
  Check,
  Cloud,
  Copy,
  Cpu,
  HelpCircle,
  Layers,
  Lock,
  Search,
  Settings,
  ShieldCheck,
  Terminal,
  X,
} from "lucide-react";
import { useMemo, useState } from "react";

export interface DocsViewProps {
  onBackLanding: () => void;
  onEnterExplorer: () => void;
}

interface DocBlock {
  heading: string;
  body: string;
  bullets?: string[];
  code?: string;
  image?: { src: string; alt: string; caption?: string };
  table?: { headers: string[]; rows: string[][] };
}

interface DocSection {
  id: string;
  num: string;
  title: string;
  badge: string;
  summary: string;
  blocks: DocBlock[];
}

const DOCS: DocSection[] = [
  {
    id: "overview",
    num: "01",
    title: "Overview & 5-Pillar Architecture",
    badge: "ARCHITECTURE",
    summary:
      "How MemoryMesh combines an immutable event log, bi-temporal replay, deterministic + semantic contradiction detection, multi-hop graph traversal, and context-aware retrieval inside one local-first SQLite core.",
    blocks: [
      {
        heading: "What Problem Does MemoryMesh Solve?",
        body: "Standard vector RAG and flat chat-history memory fail on three structural axes. MemoryMesh replaces flat chunks with a deterministic, event-sourced belief graph:",
        bullets: [
          "Clean Supersession: Superseded facts transition to HISTORICAL (with valid_to closed) instead of remaining active alongside newer beliefs.",
          "Proposal & Rumor Isolation: Unconfirmed ideas (AMBIGUOUS / UNVERIFIED_CHAT) never overwrite authoritative decisions.",
          "Disputes Instead of Silent Hallucinations: Equal-trust conflicting claims transition to DISPUTED with abstain=true and verbatim quotes side-by-side.",
          "One Central Shared Brain (~/.memorymesh/): Antigravity, Claude Code, Cursor, and Codex share one database across repositories with zero per-repo clutter.",
        ],
        image: {
          src: "/docs-assets/diagrams/five-pillars-architecture.png",
          alt: "MemoryMesh 5-Pillar Architecture",
          caption: "Unified 5-pillar engine powering local MCP agents, the React workspace, and optional Cloud Sync.",
        },
      },
      {
        heading: "Event-Sourced SQLite Storage (~/.memorymesh/memory.db)",
        body: "Every write is appended as a deterministic content-addressed event inside SQLite WAL. Raw episode text and verbatim quotes live in SHA-256 blobs so GDPR redaction and multi-machine sync remain clean.",
        table: {
          headers: ["Table", "Role", "Key Columns & Capabilities"],
          rows: [
            ["events", "Append-only immutable log", "event_id, kind (EPISODE, CLAIM, RESOLUTION, RETRACTION, TOMBSTONE, VERDICT), payload, agent_id, recorded_at"],
            ["blobs", "Content-addressed SHA-256 store", "content_sha256 & quote_sha256 verbatim text; deleted permanently on GDPR TOMBSTONE"],
            ["facts", "Materialized belief state", "entity_id, predicate, value, context, status, valid_from/valid_to, recorded_at/expired_at, trust, confidence"],
            ["evidence", "Support & conflict links", "CORROBORATES, LATE_CORROBORATION, DETAIL, and CONTRADICTS links per fact"],
            ["edges", "Causal & dependency edges", "SUPERSEDES, DEPENDS_ON, RESOLVED_BY, RETRACTED_BY"],
            ["decisions", "Conflict resolution audit log", "rule_id, outcome, rationale, policy_version, affected_ids"],
            ["review_queue", "Human & schema queue", "Open equal-trust disputes + unmapped predicates awaiting admin promotion"],
            ["ws_claim_vec", "Contextual chunk vectors", "L2-normalized float32 embeddings (ONNX BAAI/bge-small-en-v1.5 or HashedNgram) + FTS5 RRF"],
            ["ws_code_nodes / edges", "Polyglot static code graph", "Python AST + JS/TS, Go, Rust, Java, C/C++, SQL, Markdown, PDF symbols & reverse importers"],
          ],
        },
      },
      {
        heading: "Fact Status Lifecycle",
        body: "Every materialized fact carries an explicit deterministic status that controls whether it appears in current recall, time-travel snapshots, or dispute queues:",
        table: {
          headers: ["Status", "Meaning", "Returned in Current Recall?"],
          rows: [
            ["ACTIVE", "Current winning belief for (entity, predicate, context)", "Yes (primary_beliefs)"],
            ["HISTORICAL", "Superseded by a newer authoritative claim (valid_to closed)", "No (archived; still queryable via as_of & history)"],
            ["DISPUTED", "Equal-trust conflict on same scope (sets abstain=true)", "Surfaced in disputes block"],
            ["INVALIDATED_BY_CASCADE", "Premise in depends_on was superseded or retracted", "Surfaced in cascade_warnings"],
            ["RETRACTED", "Explicitly rolled back via retract_episode()", "No"],
            ["REJECTED / QUARANTINED", "Blocked by trust gate, AMBIGUOUS label, or EXTERNAL_UNTRUSTED / prompt injection", "No (unless include_rejected=True)"],
          ],
        },
      },
      {
        heading: "Python SDK Quick Example",
        body: "Use MemoryMesh directly from Python scripts, tests, or backend services with zero external API keys:",
        code: `from memorymesh.core.engine import MemoryMesh, SourceClass

mm = MemoryMesh(db_path="~/.memorymesh/memory.db")

# 1. Commit a durable claim with verbatim quote provenance
mm.remember(
    subject="CampusConnect",
    predicate="framework",
    value="FastAPI",
    quote="CampusConnect migrated to FastAPI in March 2026.",
    source_id="docs/arch-mar.md",
    source_class=SourceClass.AUTHORITATIVE_USER,
    valid_from="2026-03-05T10:00:00Z",
)

# 2. Multi-turn context-aware QA + 2-hop traversal + semantic contradiction check
r1 = mm.ask("What framework does Rahul's project use?", session_id="dev-1")
r2 = mm.ask("What is its database?", session_id="dev-1")

# 3. Verify an LLM draft before sending
check = mm.verify_draft("CampusConnect runs on Flask.", subject="CampusConnect")
# -> {"grounded": False, "contradictions": [{"kind": "STALE_VALUE_IN_DRAFT", ...}]}
mm.close()`,
      },
    ],
  },
  {
    id: "quickstart",
    num: "02",
    title: "Quickstart & Agent Harnesses",
    badge: "LOCAL FIRST",
    summary:
      "Install MemoryMesh once, wire Antigravity, Claude Code, Cursor, and Codex to one central hidden brain (~/.memorymesh/), and keep repository memory fresh automatically.",
    blocks: [
      {
        heading: "One Central Hidden Home (~/.memorymesh/)",
        body: "Instead of scattering config folders inside every repository, all projects and cross-project user knowledge live inside ~/.memorymesh/memory.db using project:<name> and workspace:global namespaces.",
        image: {
          src: "/docs-assets/diagrams/central-home-harnesses.svg",
          alt: "Central ~/.memorymesh/ Home & Multi-Harness Architecture",
          caption: "Switch from Antigravity to Claude Code or Cursor with instant shared memory and zero re-setup.",
        },
      },
      {
        heading: "1. Installation (Python 3.11+)",
        body: "Core install includes SQLite WAL + FTS5 + HashedNgram vectors + FastAPI/React Web UI + 13 core · 26 full MCP server. Add .[search] for local neural ONNX embeddings (BAAI/bge-small-en-v1.5):",
        code: `pip install -e .

# Optional: Neural ONNX dense embeddings (BAAI/bge-small-en-v1.5)
pip install -e ".[search]"`,
      },
      {
        heading: "2. One-Time Global Harness Setup",
        body: "Run setup once per AI coding harness. Each --global command initializes ~/.memorymesh/memory.db, installs the Global Skill (SKILL.md), and merges the 13 core · 26 full MCP server config:",
        code: `memorymesh setup antigravity --global
memorymesh setup claude-code --global
memorymesh setup cursor --global
memorymesh setup codex --global`,
        table: {
          headers: ["Harness", "Skill / Rules Destination", "MCP Config Destination"],
          rows: [
            ["antigravity", "~/.gemini/antigravity/skills/memorymesh/SKILL.md", "~/.gemini/antigravity/mcp_config.json"],
            ["claude-code", "~/.claude/skills/memorymesh/SKILL.md", "~/.claude.json"],
            ["cursor", "~/.cursor/rules/memorymesh.mdc", "~/.cursor/mcp.json"],
            ["codex", "~/.codex/skills/memorymesh/SKILL.md", "~/.codex/mcp.json"],
          ],
        },
      },
      {
        heading: "3. How the Global Skill Works (Zero Extra LLM API Key)",
        body: "MemoryMesh never requires a second LLM API key for extraction. integrations/skill/SKILL.md equips your host agent with 6 operating protocols:",
        bullets: [
          "Session Boot & Context Gate: Call get_context or ask before answering architecture or project questions.",
          "Confirmed Decision Capture: Call remember with verbatim quotes whenever the user confirms a technical decision or preference.",
          "Proposal Isolation: Tag tentative ideas with UNVERIFIED_CHAT / AMBIGUOUS so they never overwrite active beliefs.",
          "Polyglot & Document Ingestion: Read PDFs, Markdown specs, and multi-language files natively and store distilled, quote-backed facts.",
          "Pre-Edit Impact & Verification Gate: Call impact (blast radius) and verify_project before risky refactors.",
          "Wiki & Conflict Resolution: Surface open DISPUTED claims instead of guessing silently.",
        ],
      },
      {
        heading: "4. Launch Local Explorer & Keep Memory Live",
        body: "Type bare memorymesh in any terminal to open your visual workspace at http://127.0.0.1:8787, or automate updates with git hooks and the file watcher:",
        code: `memorymesh                              # Launch local Web UI (:8787)
memorymesh init                         # Scan configs/docs + build polyglot CodeGraph
memorymesh update                       # Incremental rescan since last commit
memorymesh hooks install --project <id> # Auto-sync on post-commit, post-merge, post-checkout
memorymesh watch --path .               # Background watcher keeping memory & CodeGraph live`,
      },
    ],
  },
  {
    id: "five-pillars",
    num: "03",
    title: "Conflict Engine, Multi-Hop & Context",
    badge: "413 TESTS · VERIFIED",
    summary:
      "Deep dive into all 5 unified pillars: Provenance Tracker, Bi-Temporal Reasoning, Two-Layer Contradiction Engine + Draft Verifier, 2-to-3-Hop Traversal, and Context-Aware Retrieval.",
    blocks: [
      {
        heading: "Pillar 1 · Provenance Tracker & GDPR Tombstones",
        body: "Every claim links to a SHA-256 content-addressed episode and quote blob. Call explain(fact_id) to inspect the exact source_class, agent_id, trust score, rule_id, and quote_verified flag.",
        bullets: [
          "retract_episode(id, reason): Appends a RETRACTION event and runs incremental replay to undo an episode's influence while retaining audit history.",
          "forget_episode(id, reason): Appends a TOMBSTONE event, permanently deletes raw blobs and FTS5 rows, and forces explain() / recall() to return [REDACTED BY TOMBSTONE].",
        ],
      },
      {
        heading: "Pillar 2 · Bi-Temporal Reasoning (Valid Time + Recorded Time)",
        body: "Every fact tracks valid_from -> valid_to (world validity) and recorded_at -> expired_at (system knowledge). Time travel works via intent='as_of' or non-destructive known_at replay:",
        code: `# Current active belief
mm.recall(subject="CampusConnect", predicate="framework")
# -> ["FastAPI"]

# Valid-time travel (requires intent="as_of" when calling recall directly)
mm.recall(
    subject="CampusConnect",
    predicate="framework",
    intent="as_of",
    as_of="2026-01-20T00:00:00Z",
)  # -> ["Flask"]

# Recorded-time travel & point-to-point diff
mm.recall(subject="CampusConnect", known_at="2026-02-01T00:00:00Z")
mm.diff("2026-01-01T00:00:00Z", "2026-03-31T00:00:00Z", subject="CampusConnect")`,
      },
      {
        heading: "Pillar 3 · Two-Layer Contradiction Engine & Draft Verifier",
        body: "Incoming claims pass through the deterministic conflict ladder (core/policy.py), followed by cross-predicate semantic checks (core/semantic_contradiction.py).",
        image: {
          src: "/docs-assets/diagrams/conflict-ladder.svg",
          alt: "Deterministic Conflict Ladder & Semantic Contradiction Engine",
          caption: "Every incoming claim is trust-gated, scope-partitioned, temporally ordered, and semantically checked.",
        },
        bullets: [
          "Layer A (Structured Ladder): Quarantine & Ambiguity gate -> Echo-chamber defense (24h recall_log check) -> Trust gating (tau=0.15) -> Scope partitioning (env=prod vs env=staging) -> Temporal supersession -> Equal-trust dispute abstention (DISPUTED) -> Dependency cascades (INVALIDATED_BY_CASCADE).",
          "Layer B (Cross-Predicate Semantic Clashes): Flags NEGATION_CLASH (auth_policy='no cookies' vs session_storage='HTTP-only cookies') and MUTUAL_EXCLUSION (sync_mode='offline-only' vs telemetry_pipeline='streams to cloud'), with zero false positives across disjoint scopes.",
          "Post-Generation Draft Verifier (verify_draft): Checks LLM output sentence-by-sentence for STALE_VALUE_IN_DRAFT (resurrecting superseded Flask) and DRAFT_NEGATION_CLASH before sending.",
        ],
      },
      {
        heading: "Pillar 4 · Multi-Hop Memory Graph & Polyglot CodeGraph",
        body: "mm.traverse() and mm.ask() run 2-to-3-hop forward and reverse BFS across entity-value links while honoring as_of cutoffs, paired with CodeGraphStore reverse-importer blast radius.",
        code: `# Forward 2-hop: Rahul -> CampusConnect -> FastAPI
mm.traverse("Rahul", target_predicate="framework", max_hops=2)

# Reverse 2-hop: FastAPI <- CampusConnect <- Rahul
mm.traverse("FastAPI", direction="reverse", max_hops=2)

# Bi-temporal 2-hop as of Jan 2026 -> Flask
mm.traverse("Rahul", target_predicate="framework", max_hops=2, as_of="2026-01-20T00:00:00Z")`,
      },
      {
        heading: "Pillar 5 · Context-Aware Retrieval & Contextual Vectors",
        body: "Multi-turn queries resolve pronouns and scope ellipses automatically via session_id, while ws_claim_vec embeds Anthropic-style contextual chunk headers alongside verbatim quotes for FTS5 + cosine RRF search.",
        code: `mm.ask("What backend does CampusConnect use?", session_id="s1")
mm.ask("What is its database?", session_id="s1")   # Rewrites -> CampusConnect's database
mm.ask("and in staging?", session_id="s1")        # Inherits subject + predicate, sets env=staging`,
      },
    ],
  },
  {
    id: "web-ui",
    num: "04",
    title: "Web UI & Knowledge Wiki Tour",
    badge: "12 VIEWS",
    summary:
      "Complete visual walkthrough of all 12 views in the embedded React Workspace: Landing Page, Docs, Graph Explorer, Knowledge Wiki, Memory Vault, Time Travel, Code & Impact, Health & Verify, Disputes & Draft Verifier, Compare Live, Agent Ledger, and Connect & Sync.",
    blocks: [
      {
        heading: "1. Landing Page & Built-in Documentation (#docs)",
        body: "Copyable one-click setup prompts (Setup Prompt, Local UI, Claude Code, Antigravity, Cloud Sync, MCP Server), live fact/dispute counters, and this searchable 10-chapter handbook.",
        image: {
          src: "/docs-assets/screenshots/landing-page.png",
          alt: "MemoryMesh Landing Page",
          caption: "Landing Page with 1-click harness setup prompts and live workspace metrics.",
        },
      },
      {
        heading: "2. Graph Explorer & Provenance Inspector",
        body: "Explore memory entities, polyglot code nodes, Louvain clusters, layer filters (code, config, doc, chat), and the live vecs counter. Asking questions in the bottom QueryBar opens the Provenance Inspector with 2-HOP/3-HOP chains, query rewrites, and cross-predicate clashes.",
        image: {
          src: "/docs-assets/screenshots/graph-multihop.png",
          alt: "Graph Explorer with Multi-Hop Inspector",
          caption: "2-hop traversal (Rahul -> CampusConnect -> FastAPI) with verbatim quotes at every hop.",
        },
      },
      {
        heading: "3. Provenance Inspector: Query Rewriting & Semantic Clashes",
        body: "Follow-up questions like 'What is its database?' show the rewritten query banner, inherited subject/scope, and active semantic contradictions on that entity.",
        image: {
          src: "/docs-assets/screenshots/inspector-rewrite.png",
          alt: "Provenance Inspector with Query Rewrite",
          caption: "Automatic pronoun resolution and semantic contradiction surfacing inside the Inspector.",
        },
      },
      {
        heading: "4. 3-Column Living Knowledge Wiki",
        body: "Automatically synthesizes Living Narrative Overviews, Open Conflicting Claims, Verified Beliefs, Key Symbols, Source Files, and a right-hand On This Page outline with zero extra LLM API cost.",
        image: {
          src: "/docs-assets/screenshots/knowledge-wiki.png",
          alt: "3-Column Knowledge Wiki",
          caption: "Auto-synced Wiki pages for every entity and code subsystem.",
        },
      },
      {
        heading: "5. Memory Vault & Bi-Temporal Time Travel",
        body: "Filter every fact by status, search query, or project; add facts via Remember / Ingest / Connect Repo modals; click Explain for full provenance or Forget for GDPR tombstone redaction. Use Time Travel to replay as_of / known_at snapshots or compute diffs.",
        image: {
          src: "/docs-assets/screenshots/memory-vault.png",
          alt: "Memory Vault View",
          caption: "Searchable Memory Vault with status badges, Explain audit modal, and GDPR Forget.",
        },
      },
      {
        heading: "6. Time Travel Snapshots & Belief Diff",
        body: "Scrub across valid-time (as_of) and transaction-time (known_at) to inspect what the system believed on any date and compare changes between two timestamps.",
        image: {
          src: "/docs-assets/screenshots/time-travel.png",
          alt: "Bi-Temporal Time Travel View",
          caption: "Point-in-time belief replay and added/superseded/disputed diff inspection.",
        },
      },
      {
        heading: "7. Disputes, Semantic Clashes & Live Draft Verifier",
        body: "Resolve equal-trust disputes side-by-side, inspect cross-predicate negation/mutual-exclusion clashes, promote new predicates or merge aliases in the Review Queue, and verify LLM drafts before sending.",
        image: {
          src: "/docs-assets/screenshots/disputes-draft-verifier.png",
          alt: "Disputes & Draft Verifier",
          caption: "Live verification catching superseded Flask and cookie policy violations.",
        },
      },
      {
        heading: "8. Code & Impact, Health & Verify, and Compare Live",
        body: "Three specialized engineering views in the left rail:",
        bullets: [
          "Code & Impact: Inspect polyglot code symbols and compute direct + transitive reverse importers and linked memory claims for any file.",
          "Health & Verify: Detect memory-vs-disk drift (stale lockfiles/configs) and QUARANTINED prompt-injection lines with file:line precision.",
          "Compare Live: Run any question side-by-side on MemoryMesh vs. a Naive Append-Only Baseline to verify 0% stale leakage.",
        ],
      },
      {
        heading: "9. Agent Ledger & Connect/Sync",
        body: "Inspect the chronological multi-agent append-only event log with 1-click Undo rollback, and manage revocable mm_tok_... device tokens for multi-machine sync.",
        image: {
          src: "/docs-assets/screenshots/agent-ledger.png",
          alt: "Multi-Agent Activity Ledger",
          caption: "Per-agent append-only event ledger with 1-click Undo rollback.",
        },
      },
    ],
  },
  {
    id: "cloud-sync",
    num: "05",
    title: "Cloud Sync & Vercel Deployment",
    badge: "VERCEL + SUPABASE",
    summary:
      "Sync ~/.memorymesh/memory.db across multiple laptops using a single Vercel project (React SPA + Python FastAPI) backed by Supabase Auth & RLS Postgres.",
    blocks: [
      {
        heading: "Zero-Rewrite Multi-Machine Set-Union Topology",
        body: "Local agents stay at ~4 ms offline against SQLite while deterministic set-union push/pull merges events and verbatim _blobs across Laptop A, Laptop B, and your Cloud Web Dashboard. Both laptops converge to identical active beliefs and open disputes.",
        image: {
          src: "/docs-assets/diagrams/cloud-sync-topology.svg",
          alt: "Vercel + Supabase Multi-Machine Cloud Sync Topology",
          caption: "Single Vercel project serving web_static/ and api/index.py backed by Supabase RLS Postgres.",
        },
      },
      {
        heading: "Cloud Auth Gate vs. Zero-Friction Local Mode",
        body: "When SUPABASE_URL, SUPABASE_ANON_KEY, and SUPABASE_SERVICE_ROLE_KEY are configured, /api/mode returns mode='cloud' and auth_required=true, enabling GitHub/Google/Email sign-in and mm_tok_... device tokens. Local memorymesh always runs in mode='local' with auth_required=false.",
        image: {
          src: "/docs-assets/screenshots/cloud-auth-gate.png",
          alt: "Cloud Auth Gate",
          caption: "Optional Supabase Auth Gate shown only in Cloud Mode.",
        },
      },
      {
        heading: "5 Environment Variables for Vercel",
        body: "Configure these in Vercel Project Settings -> Environment Variables (never prefix SUPABASE_SERVICE_ROLE_KEY with VITE_):",
        table: {
          headers: ["Variable", "Visibility", "Purpose"],
          rows: [
            ["SUPABASE_URL", "Server", "Supabase Project URL for api/index.py"],
            ["SUPABASE_ANON_KEY", "Server -> /api/mode", "Public anon key for AuthGate & JWT verification"],
            ["SUPABASE_SERVICE_ROLE_KEY", "Secret (Server-only)", "Admin PostgREST access for mm_tokens & mm_events"],
            ["VITE_SUPABASE_URL", "Client build", "Same as SUPABASE_URL"],
            ["VITE_SUPABASE_ANON_KEY", "Client build", "Same as SUPABASE_ANON_KEY"],
          ],
        },
      },
      {
        heading: "Link Any Laptop in One Command",
        body: "Apply supabase/schema.sql in Supabase SQL Editor, deploy to Vercel, generate a per-laptop mm_tok_... token in Connect & Sync, and run:",
        code: `memorymesh cloud login https://<your-app>.vercel.app mm_tok_YOUR_SECRET_TOKEN
memorymesh cloud status
memorymesh cloud sync --json
memorymesh cloud logout`,
        image: {
          src: "/docs-assets/screenshots/cloud-connect-sync.png",
          alt: "Connect & Cloud Sync View",
          caption: "Mint and revoke per-laptop mm_tok_... tokens from Connect & Sync.",
        },
      },
    ],
  },
  {
    id: "cli-mcp",
    num: "06",
    title: "CLI, MCP Tools (13 Core / 26 Full) & REST API",
    badge: "REFERENCE",
    summary:
      "Complete verified reference for all MemoryMesh CLI subcommands, the 24 exact MCP tools (17 core + 7 workspace), and all 33+ FastAPI REST endpoints.",
    blocks: [
      {
        heading: "Essential & Workspace CLI Commands",
        body: "Bare memorymesh launches the local Web UI. All subcommands accept --db and --agent-id overrides:",
        code: `memorymesh                                    # Launch local Web UI (http://127.0.0.1:8787)
memorymesh ui --port 8790 [--classic]         # Alternate port or legacy Streamlit UI
memorymesh ask "What backend...?"             # Context-aware multi-hop bi-temporal QA
memorymesh init [--path .] [--project <id>]   # Scan repo configs/docs + build polyglot CodeGraph
memorymesh update [--project <id>]            # Incremental rescan since last commit
memorymesh verify [--project <id>]            # Drift check + prompt-injection scan
memorymesh pending [--project <id>]           # List queued doc/commit review tasks
memorymesh graph build|impact|explain|export  # CodeGraph build & blast-radius analysis
memorymesh search index|query "<text>"        # Refresh ws_claim_vec or run hybrid FTS5+vector search
memorymesh setup <harness> --global           # Global SKILL.md + MCP config (antigravity|claude-code|cursor|codex)
memorymesh hooks install|status|uninstall     # Git post-commit/merge/checkout hooks
memorymesh watch [--path .] [--interval 1.0]  # Live background file watcher
memorymesh remember --subject S --predicate P --value V --quote Q
memorymesh recall --subject S --intent current|as_of|history|disputes|impact
memorymesh history --subject S | diff --from T1 --to T2 | explain --fact-id ID
memorymesh list-disputes | resolve --winner C1 --losers C2 --reason "..."
memorymesh retract --episode-id ID --reason R | forget --episode-id ID --reason R
memorymesh review-queue | promote-predicate --name N | register-alias --entity E --alias A
memorymesh export --format json|mermaid|graphml|html|wiki-md [--out FILE]
memorymesh cloud login <url> <tok> | cloud sync | cloud status | cloud logout`,
      },
      {
        heading: "MCP Server Tools (13 Core · 26 Full)",
        body: "Start manually via python -m memorymesh.mcp_server.server (17 core tools in mcp_server/server.py + 7 workspace tools in mcp_server/workspace_tools.py):",
        table: {
          headers: ["Category", "Exact Tool Names", "Count"],
          rows: [
            ["Memory Write & Schema", "remember, ingest_transcript, resolve_dispute, retract_episode, forget_episode, promote_predicate, register_alias", "7"],
            ["Recall, QA & Provenance", "ask, recall, history, diff_beliefs, explain, list_disputes", "6"],
            ["CodeGraph & Analytics", "index_codebase, graph_insights, export_graph, sync", "4"],
            ["Workspace & Impact (workspace_tools.py)", "get_context, project_status, init_project, update_project, project_pending, impact, verify_project", "7"],
          ],
        },
      },
      {
        heading: "REST API Endpoints (web_api.py & api/index.py)",
        body: "Served on http://127.0.0.1:8787 locally and by Vercel Serverless api/index.py (with Bearer JWT / mm_tok_... auth in Cloud Mode):",
        table: {
          headers: ["Group", "Method & Path", "Purpose"],
          rows: [
            ["Mode & Overview", "GET /api/mode, GET /api/overview, GET /api/projects, POST /api/projects/connect", "Runtime mode, workspace counts, project list & repo connection"],
            ["Graph & Wiki", "GET /api/graph, GET /api/wiki, GET /api/facts, GET /api/facts/{fact_id}/explain", "Unified graph, 3-col Wiki pages, vault query, provenance audit"],
            ["Temporal", "GET /api/history, GET /api/diff", "Chronological version chains and timestamp diffs"],
            ["Pillars 3, 4 & 5", "POST /api/ask, GET /api/traverse, GET /api/contradictions/semantic, POST /api/verify-draft", "Multi-turn QA, 2-3 hop BFS, semantic clashes, draft verification"],
            ["Search & Compare", "GET /api/search, POST /api/context, POST /api/compare", "Hybrid RRF search, budgeted briefing, MemoryMesh vs Naive comparison"],
            ["Mutations & Queue", "POST /api/remember, POST /api/ingest, POST /api/retract, POST /api/forget, GET /api/disputes, POST /api/disputes/resolve, POST /api/aliases/merge, POST /api/predicates/promote", "Writes, rollbacks, GDPR tombstones, dispute & schema resolution"],
            ["CodeGraph & Verify", "GET /api/verify, POST /api/update, GET /api/codegraph/impact, POST /api/codegraph/rebuild", "Drift/injection scan, incremental update, reverse-importer impact"],
            ["Ledger & Cloud Sync", "GET /api/activity, GET/POST/DELETE /api/tokens, POST /v1/push, GET /v1/pull, GET /api/cloud/overview", "Multi-agent ledger, mm_tok_... tokens, set-union event + blob sync"],
          ],
        },
      },
    ],
  },
  {
    id: "benchmarks",
    num: "07",
    title: "Benchmarks & Honest Comparison",
    badge: "REPRODUCIBLE",
    summary:
      "Verified conflict-resolution benchmark results from python -m memorymesh.eval.report, real-repo QuickCart testing, and an honest trade-off comparison against Graphify and Vector RAG.",
    blocks: [
      {
        heading: "Deterministic Conflict Resolution Suite (python -m memorymesh.eval.report)",
        body: "Internal synthetic policy test suite (320 generated cases + 64 held-out cases) measuring rule determinism — real-world accuracy depends on extractor precision and source quality:",
        table: {
          headers: ["System", "Generated (320)", "Stale Leakage", "Dispute P / R", "Held-Out (64)"],
          rows: [
            ["B1_append_only", "38/320 (11.9%)", "245/264 (92.8%)", "1.00 / 0.00", "16/64 (25.0%)"],
            ["B2_last_write_wins", "76/320 (23.8%)", "189/264 (71.6%)", "1.00 / 0.00", "16/64 (25.0%)"],
            ["B3_max_timestamp", "95/320 (29.7%)", "170/264 (64.4%)", "1.00 / 0.00", "16/64 (25.0%)"],
            ["MemoryMesh (no_trust_gate)", "226/320 (70.6%)", "19/264 (7.2%)", "0.43 / 1.00", "—"],
            ["MemoryMesh (no_disputed_state)", "263/320 (82.2%)", "38/264 (14.4%)", "1.00 / 0.00", "—"],
            ["MemoryMesh (no_cascade)", "282/320 (88.1%)", "38/264 (14.4%)", "1.00 / 1.00", "—"],
            ["MemoryMesh (no_echo_defense)", "301/320 (94.1%)", "19/264 (7.2%)", "1.00 / 0.67", "—"],
            ["MemoryMesh (Synthetic Suite)", "Deterministic replay", "Zero stale leaks (synthetic)", "Calibrated abstention", "Rule-verified"],
          ],
        },
      },
      {
        heading: "Honest Ecosystem Trade-Offs",
        body: "Where MemoryMesh excels vs. where tree-sitter code-only graph tools lead:",
        table: {
          headers: ["Capability", "MemoryMesh", "Graphify", "Standard Vector RAG"],
          rows: [
            ["Conflict & dispute ladder", "100% deterministic + cross-predicate semantic checks", "Repo memory notes; no dispute ladder", "Returns conflicting chunks together"],
            ["Bi-temporal time travel (as_of, diff)", "Valid-time + recorded-time replay", "Mutable snapshot rebuilt on push", "Not supported"],
            ["Proposal vs. confirmed state", "Isolates proposals & unverified chat", "Not built-in", "Treats suggestions as active truth"],
            ["Static code symbols (QuickCart)", "2,193 nodes / 2,620 edges (zero-dep polyglot)", "2,610 nodes / 6,045 edges (40-lang tree-sitter)", "Flat text chunks only"],
            ["GDPR deletion & rollback", "Hard TOMBSTONE redaction + 1-click Undo", "Manual repo/note deletion", "Manual vector deletion"],
          ],
        },
      },
    ],
  },
  {
    id: "config",
    num: "08",
    title: "Configuration & Schema Customization",
    badge: "YAML + ENV",
    summary:
      "Customize predicates, entity aliases, exact SourceClass trust weights, agent identity ceilings, and runtime environment variables in config/*.yaml.",
    blocks: [
      {
        heading: "Custom Predicates (config/predicates.yaml)",
        body: "Control cardinality (single vs. multi), value type (string, semver, int, quantity, bool), aliases, and optional confidence half-life—or click Promote in Disputes & Queue at runtime:",
        code: `predicates:
  framework:
    cardinality: single        # single -> newer authoritative claim supersedes older
    type: string
    aliases: ["web_framework", "backend", "backend_framework"]
  python_version:
    cardinality: single
    type: semver
    half_life_days: 365
  supports_plugin:
    cardinality: multi         # multi -> distinct values coexist as ACTIVE
    type: string`,
      },
      {
        heading: "Exact SourceClass Trust Tiers (config/trust.yaml)",
        body: "Every claim's source_class maps to a numeric trust score. Policy parameters: tau = 0.15 (decisive trust gap), tau_auth = 0.90, epsilon_time_hours = 24, echo_window_hours = 24, max_rejected_per_agent = 50.",
        table: {
          headers: ["SourceClass", "Trust", "Quarantined?", "Typical Origin"],
          rows: [
            ["SYSTEM_OF_RECORD", "1.00", "No", "CI deploy bots, production config DBs, audit archives"],
            ["VERIFIED_TOOL", "0.90", "No", "Deterministic repo scanners (scanner@memorymesh), AST indexers"],
            ["AUTHORITATIVE_USER", "0.80", "No", "Explicit user decisions & engineering ADRs"],
            ["DOCUMENT", "0.70", "No", "Markdown documentation, README.md, ops-wiki"],
            ["UNVERIFIED_CHAT", "0.35", "No", "Casual chat speculation (blocked from overriding higher tiers)"],
            ["AGENT_INFERRED", "0.30", "No", "Agent hypotheses without direct tool/user confirmation"],
            ["EXTERNAL_UNTRUSTED", "0.20", "Yes", "Web scrapers & untrusted external text"],
          ],
        },
      },
      {
        heading: "Agent Identity Ceilings (config/agents.yaml) & Aliases (config/aliases.yaml)",
        body: "Each writer agent has max_trust, can_resolve, and allowed_source_classes. Only admin@local has can_resolve: true (for resolve_dispute, retract_episode, forget_episode, promote_predicate, register_alias). Bind entity synonyms in config/aliases.yaml or POST /api/aliases/merge.",
      },
      {
        heading: "Runtime Environment Variables",
        body: "Override storage paths, embedder backend, or cloud credentials via environment variables:",
        table: {
          headers: ["Variable", "Default", "Purpose"],
          rows: [
            ["MEMORYMESH_HOME", "~/.memorymesh", "Central hidden directory for memory.db & cloud.json"],
            ["MEMORYMESH_DB", "~/.memorymesh/memory.db", "Direct SQLite database path override"],
            ["MEMORYMESH_ROOT", "CWD", "Override workspace root discovery"],
            ["MEMORYMESH_AGENT_ID", "claude-code@laptop", "Default writer agent identity for CLI"],
            ["MEMORYMESH_EMBEDDER", "auto", "auto (ONNX fastembed -> hashed fallback), onnx, or hashed"],
            ["MEMORYMESH_HUB_TOKEN", "(cloud.json)", "Optional env override for personal mm_tok_... sync token"],
            ["SUPABASE_URL / ANON / SERVICE", "(unset in local mode)", "Enables Cloud Mode in api/index.py & AuthGate"],
          ],
        },
      },
    ],
  },
  {
    id: "security",
    num: "09",
    title: "Security, Privacy & Prompt-Injection",
    badge: "ZERO TELEMETRY",
    summary:
      "Local-first data boundaries, hard GDPR TOMBSTONE blob redaction, repository prompt-injection defense, agent trust ceilings, and Supabase RLS isolation.",
    blocks: [
      {
        heading: "Local vs. Cloud Data Boundary",
        body: "Your source code files and Polyglot CodeGraph stay 100% local on your machine. When optional Cloud Sync is enabled, only structured memory events and quote blobs sync to your RLS-isolated Supabase Postgres table.",
        table: {
          headers: ["Security Layer", "How MemoryMesh Protects You"],
          rows: [
            ["GDPR Forget (TOMBSTONE)", "Permanently deletes raw text & quote blobs + FTS rows; explain() and recall() return [REDACTED BY TOMBSTONE]"],
            ["Prompt-Injection Scan", "scan/injection.py flags hidden instruction overrides & Unicode smuggling in repo docs with file:line precision (allows emoji ZWJ)"],
            ["Agent Trust Ceilings", "config/agents.yaml caps each agent's max_trust and restricts destructive admin ops to can_resolve: true identities"],
            ["Token Storage & Revocation", "cloud.json saved with 0600 perms; server stores SHA-256 hash only; 1-click Revoke blocks immediately (HTTP 401)"],
            ["Supabase RLS", "auth.uid() = user_id enforced on both public.mm_tokens and public.mm_events"],
          ],
        },
      },
    ],
  },
  {
    id: "troubleshooting",
    num: "10",
    title: "Troubleshooting & FAQ",
    badge: "HELP",
    summary:
      "Fast fixes for MCP harness discovery, offline/SSL fastembed fallback, Python SDK time-travel usage, port conflicts, DB backups, and Vercel bundle limits.",
    blocks: [
      {
        heading: "Common Fixes & Commands",
        body: "Most local, embedding, and deployment issues are resolved with a single command:",
        code: `# 1. Force instant offline hashed embeddings (skip HuggingFace ONNX download):
export MEMORYMESH_EMBEDDER=hashed      # PowerShell: $env:MEMORYMESH_EMBEDDER="hashed"

# 2. Launch local UI on a different port if 8787 is busy:
memorymesh ui --port 8790

# 3. Verify the MCP server launches cleanly:
python -m memorymesh.mcp_server.server --help

# 4. Backup or reset your central memory database:
cp ~/.memorymesh/memory.db ~/.memorymesh/memory.db.bak

# 5. Keep Vercel Python serverless bundle lean (~25 MB, no streamlit/plotly):
cp requirements-vercel.txt requirements.txt`,
      },
      {
        heading: "Frequently Asked Questions",
        body: "Key operational questions answered from the engine implementation:",
        bullets: [
          "Why did mm.recall(subject='api', as_of='...') return current state? When calling mm.recall() directly in Python, pass intent='as_of' alongside as_of=... (natural-language mm.ask() and /api/facts set this automatically).",
          "Do I need an OpenAI/Anthropic API key? No — deterministic conflict resolution, bi-temporal replay, multi-hop traversal, semantic checks, and local embeddings run 100% on your CPU.",
          "Why does /api/mode return 'local' on Vercel? Ensure SUPABASE_URL, SUPABASE_ANON_KEY, and SUPABASE_SERVICE_ROLE_KEY are set in Vercel Environment Variables for the active environment and redeploy.",
          "What happens if Laptop A and Laptop B edit memory offline? Both write to local SQLite at ~4 ms; running memorymesh cloud sync merges events via deterministic set-union and converges both machines identically.",
        ],
      },
    ],
  },
];

export function DocsView({ onBackLanding, onEnterExplorer }: DocsViewProps) {
  const [activeId, setActiveId] = useState(DOCS[0].id);
  const [searchQuery, setSearchQuery] = useState("");
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const filteredDocs = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return DOCS;
    return DOCS.filter((d) => {
      if (
        d.title.toLowerCase().includes(q) ||
        d.summary.toLowerCase().includes(q) ||
        d.badge.toLowerCase().includes(q)
      ) {
        return true;
      }
      return d.blocks.some(
        (b) =>
          b.heading.toLowerCase().includes(q) ||
          b.body.toLowerCase().includes(q) ||
          (b.code && b.code.toLowerCase().includes(q)) ||
          (b.bullets && b.bullets.some((x) => x.toLowerCase().includes(q))) ||
          (b.table &&
            (b.table.headers.some((h) => h.toLowerCase().includes(q)) ||
              b.table.rows.some((r) => r.some((c) => c.toLowerCase().includes(q))))),
      );
    });
  }, [searchQuery]);

  const currentIdx = DOCS.findIndex((d) => d.id === activeId);
  const current = DOCS[currentIdx >= 0 ? currentIdx : 0];
  const prevSection = currentIdx > 0 ? DOCS[currentIdx - 1] : null;
  const nextSection = currentIdx >= 0 && currentIdx < DOCS.length - 1 ? DOCS[currentIdx + 1] : null;

  const copyCode = (key: string, text: string) => {
    navigator.clipboard?.writeText(text);
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 1500);
  };

  const iconFor = (id: string) => {
    switch (id) {
      case "overview":
        return <Layers size={14} />;
      case "quickstart":
        return <Terminal size={14} />;
      case "five-pillars":
        return <ShieldCheck size={14} />;
      case "web-ui":
        return <BookOpen size={14} />;
      case "cloud-sync":
        return <Cloud size={14} />;
      case "cli-mcp":
        return <Cpu size={14} />;
      case "benchmarks":
        return <BarChart3 size={14} />;
      case "config":
        return <Settings size={14} />;
      case "security":
        return <Lock size={14} />;
      default:
        return <HelpCircle size={14} />;
    }
  };

  return (
    <div style={{ minHeight: "100vh", background: "var(--white)", color: "var(--ink-black)", display: "flex", flexDirection: "column" }}>
      {/* Sticky Top Header */}
      <header
        style={{
          position: "sticky",
          top: 0,
          zIndex: 40,
          background: "#171717",
          color: "#ffffff",
          borderBottom: "1px solid rgba(67, 56, 202, 0.24)",
          padding: "12px 24px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 12,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <button
            type="button"
            onClick={onBackLanding}
            style={{
              background: "rgba(255,255,255,0.08)",
              color: "#ffffff",
              border: "1px solid rgba(255,255,255,0.16)",
              borderRadius: 6,
              padding: "6px 12px",
              fontSize: 12.5,
              cursor: "pointer",
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
            }}
          >
            <ArrowLeft size={14} /> Home
          </button>
          <button
            type="button"
            onClick={onBackLanding}
            title="Return to MemoryMesh Landing Page"
            style={{
              background: "none",
              border: "none",
              padding: 0,
              color: "#ffffff",
              cursor: "pointer",
              display: "flex",
              alignItems: "center",
              gap: 8,
              fontWeight: 700,
              fontSize: 15,
            }}
          >
            <BookOpen size={16} color="#4338ca" />
            <span className="mono">MemoryMesh Documentation</span>
          </button>
        </div>
        <button
          type="button"
          onClick={onEnterExplorer}
          style={{
            background: "#4338ca",
            color: "#171717",
            border: "none",
            borderRadius: 6,
            padding: "7px 14px",
            fontWeight: 700,
            fontSize: 13,
            cursor: "pointer",
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
          }}
        >
          Open Workspace <ArrowRight size={14} />
        </button>
      </header>

      {/* 2-Column Docs Shell */}
      <div style={{ flex: 1, display: "grid", gridTemplateColumns: "305px minmax(0, 1fr)", minHeight: 0 }}>
        {/* Left Sidebar */}
        <aside
          style={{
            borderRight: "1px solid var(--border-subtle)",
            background: "var(--bg-subtle)",
            padding: "18px 14px",
            display: "flex",
            flexDirection: "column",
            gap: 10,
          }}
        >
          <div style={{ position: "relative" }}>
            <Search
              size={13}
              style={{ position: "absolute", left: 10, top: "50%", transform: "translateY(-50%)", color: "var(--text-muted)" }}
            />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filter docs (e.g. mcp, as_of, trust)..."
              style={{
                width: "100%",
                padding: "7px 28px 7px 30px",
                borderRadius: 6,
                border: "1px solid var(--border-subtle)",
                background: "var(--white)",
                fontSize: 12.5,
                color: "var(--ink-black)",
                boxSizing: "border-box",
              }}
            />
            {searchQuery && (
              <button
                type="button"
                onClick={() => setSearchQuery("")}
                aria-label="Clear filter"
                style={{
                  position: "absolute",
                  right: 6,
                  top: "50%",
                  transform: "translateY(-50%)",
                  background: "transparent",
                  border: "none",
                  cursor: "pointer",
                  color: "var(--text-muted)",
                  display: "inline-flex",
                  padding: 2,
                }}
              >
                <X size={13} />
              </button>
            )}
          </div>

          <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", paddingLeft: 10 }}>
            HANDBOOK &amp; REFERENCE ({filteredDocs.length}/{DOCS.length})
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            {filteredDocs.map((d) => {
              const active = d.id === current.id;
              return (
                <button
                  key={d.id}
                  type="button"
                  onClick={() => {
                    setActiveId(d.id);
                    window.scrollTo({ top: 0, behavior: "smooth" });
                  }}
                  style={{
                    textAlign: "left",
                    padding: "9px 11px",
                    borderRadius: 7,
                    border: active ? "1px solid var(--cerulean)" : "1px solid transparent",
                    background: active ? "var(--white)" : "transparent",
                    color: active ? "var(--deep-space-blue)" : "var(--text-secondary)",
                    fontWeight: active ? 700 : 500,
                    fontSize: 13,
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    boxShadow: active ? "0 1px 4px rgba(0,23,31,0.06)" : "none",
                  }}
                >
                  <span style={{ color: active ? "var(--cerulean)" : "var(--text-muted)", display: "inline-flex" }}>
                    {iconFor(d.id)}
                  </span>
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {d.num} · {d.title}
                  </span>
                </button>
              );
            })}
            {filteredDocs.length === 0 && (
              <div style={{ padding: "12px 10px", fontSize: 12.5, color: "var(--text-muted)" }}>
                No sections match &ldquo;{searchQuery}&rdquo;.
              </div>
            )}
          </div>
        </aside>

        {/* Right Article Body */}
        <main style={{ padding: "36px 48px 80px", maxWidth: 980 }}>
          <div style={{ marginBottom: 24 }}>
            <span
              className="mono"
              style={{
                fontSize: 11,
                fontWeight: 700,
                padding: "3px 9px",
                borderRadius: 4,
                background: "rgba(67, 56, 202, 0.14)",
                color: "var(--deep-space-blue)",
              }}
            >
              {current.num} · {current.badge}
            </span>
            <h1 className="mono" style={{ margin: "10px 0 8px", fontSize: 28, letterSpacing: "-0.02em", color: "var(--ink-black)" }}>
              {current.title}
            </h1>
            <p style={{ margin: 0, fontSize: 15, color: "var(--text-secondary)", lineHeight: 1.6 }}>
              {current.summary}
            </p>
          </div>

          <div style={{ display: "flex", flexDirection: "column", gap: 22 }}>
            {current.blocks.map((b, idx) => {
              const key = `${current.id}-${idx}`;
              return (
                <section
                  key={key}
                  style={{
                    border: "1px solid var(--border-subtle)",
                    borderRadius: 10,
                    padding: 20,
                    background: "var(--white)",
                  }}
                >
                  <h2 style={{ margin: "0 0 8px", fontSize: 16.5, color: "var(--deep-space-blue)" }}>
                    {b.heading}
                  </h2>
                  <p style={{ margin: 0, fontSize: 14, color: "var(--text-secondary)", lineHeight: 1.65 }}>
                    {b.body}
                  </p>

                  {b.bullets && b.bullets.length > 0 && (
                    <ul style={{ margin: "12px 0 0", paddingLeft: 20, display: "flex", flexDirection: "column", gap: 6 }}>
                      {b.bullets.map((item, bi) => (
                        <li key={bi} style={{ fontSize: 13.5, color: "var(--text-secondary)", lineHeight: 1.6 }}>
                          {item}
                        </li>
                      ))}
                    </ul>
                  )}

                  {b.image && (
                    <figure style={{ margin: "16px 0 0", padding: 0 }}>
                      <img
                        src={b.image.src}
                        alt={b.image.alt}
                        style={{
                          width: "100%",
                          borderRadius: 8,
                          border: "1px solid var(--border-subtle)",
                          background: "#f8fafc",
                          display: "block",
                        }}
                      />
                      {b.image.caption && (
                        <figcaption style={{ marginTop: 8, fontSize: 12, color: "var(--text-muted)", textAlign: "center" }}>
                          {b.image.caption}
                        </figcaption>
                      )}
                    </figure>
                  )}

                  {b.table && (
                    <div style={{ marginTop: 14, overflowX: "auto" }}>
                      <table className="data-table">
                        <thead>
                          <tr>
                            {b.table.headers.map((h) => (
                              <th key={h}>{h}</th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {b.table.rows.map((row, ri) => (
                            <tr key={ri}>
                              {row.map((cell, ci) => (
                                <td key={ci} className={ci === 0 ? "mono" : undefined} style={{ fontSize: 12.5 }}>
                                  {cell}
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  {b.code && (
                    <div style={{ position: "relative", marginTop: 14 }}>
                      <pre
                        className="mono"
                        style={{
                          margin: 0,
                          padding: "14px 86px 14px 16px",
                          background: "#171717",
                          color: "#eef2ff",
                          borderRadius: 8,
                          fontSize: 12.5,
                          lineHeight: 1.6,
                          overflowX: "auto",
                        }}
                      >
                        {b.code}
                      </pre>
                      <button
                        type="button"
                        onClick={() => copyCode(key, b.code!)}
                        style={{
                          position: "absolute",
                          top: 8,
                          right: 8,
                          background: "rgba(255,255,255,0.1)",
                          color: "#ffffff",
                          border: "1px solid rgba(255,255,255,0.18)",
                          borderRadius: 5,
                          padding: "4px 8px",
                          fontSize: 11,
                          cursor: "pointer",
                          display: "inline-flex",
                          alignItems: "center",
                          gap: 4,
                        }}
                      >
                        {copiedKey === key ? <Check size={12} /> : <Copy size={12} />}
                        {copiedKey === key ? "Copied" : "Copy"}
                      </button>
                    </div>
                  )}
                </section>
              );
            })}
          </div>

          {/* Previous / Next Chapter Navigation */}
          <nav
            style={{
              marginTop: 28,
              paddingTop: 18,
              borderTop: "1px solid var(--border-subtle)",
              display: "flex",
              justifyContent: "space-between",
              gap: 12,
            }}
          >
            {prevSection ? (
              <button
                type="button"
                onClick={() => {
                  setActiveId(prevSection.id);
                  window.scrollTo({ top: 0, behavior: "smooth" });
                }}
                style={{
                  background: "var(--bg-subtle)",
                  border: "1px solid var(--border-subtle)",
                  borderRadius: 8,
                  padding: "10px 14px",
                  cursor: "pointer",
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  fontSize: 13,
                  color: "var(--deep-space-blue)",
                  fontWeight: 600,
                }}
              >
                <ArrowLeft size={14} /> {prevSection.num} · {prevSection.title}
              </button>
            ) : (
              <span />
            )}
            {nextSection && (
              <button
                type="button"
                onClick={() => {
                  setActiveId(nextSection.id);
                  window.scrollTo({ top: 0, behavior: "smooth" });
                }}
                style={{
                  background: "var(--bg-subtle)",
                  border: "1px solid var(--border-subtle)",
                  borderRadius: 8,
                  padding: "10px 14px",
                  cursor: "pointer",
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 8,
                  fontSize: 13,
                  color: "var(--deep-space-blue)",
                  fontWeight: 600,
                }}
              >
                {nextSection.num} · {nextSection.title} <ArrowRight size={14} />
              </button>
            )}
          </nav>
        </main>
      </div>
    </div>
  );
}
