# 04 · Web UI & Knowledge Wiki Guide

Launch the embedded React explorer from any terminal by running bare `memorymesh` (opens `http://127.0.0.1:8787`), or open your deployed Vercel Cloud URL. The workspace spans **12 views** (Landing Page, Built-in Docs, and 10 Explorer tabs).

---

## 1. Landing Page & Built-in Documentation (`#docs`)
- **Landing Page:** Provides 1-click copyable Setup Prompts (`Setup Prompt`, `Local UI`, `Claude Code`, `Antigravity`, `Cloud Sync`, `MCP Server`), live workspace fact/dispute counts, and interactive feature previews.
- **Built-in Documentation:** Searchable 10-chapter handbook with copyable code snippets, architecture diagrams, CLI/MCP/API tables, and screenshots.

![Landing Page](assets/screenshots/landing-page.png)

![Built-in Documentation Page](assets/screenshots/docs-view.png)

---

## 2. Graph Explorer & Provenance Inspector
Visualizes both memory entities and polyglot code nodes with Louvain community clusters, filterable layers (`code`, `config`, `doc`, `chat`), and a live `vecs` counter in the top bar.

- **Multi-Hop Graph Paths:** Asking a relational question in the bottom `QueryBar` (`Ask` mode) opens the right-hand **Provenance Inspector** with `2-HOP` / `3-HOP` arrow chains and verbatim quotes at every hop.
- **Context-Aware Query Rewrite:** Following up with *"What is its database?"* displays the live rewrite banner and any active cross-predicate contradictions on that entity.

![Graph Explorer with Multi-Hop Paths](assets/screenshots/graph-multihop.png)

![Provenance Inspector with Query Rewrite & Semantic Contradictions](assets/screenshots/inspector-rewrite.png)

---

## 3. 3-Column Auto-Generated Knowledge Wiki
Automatically synthesizes a living Wiki page for every entity and code subsystem—grouping **Living Narrative Overview**, **Open Conflicting Claims**, **Verified Beliefs**, **Key Symbols**, **Source Files**, and a right-hand **On This Page** table of contents with zero extra LLM API cost. Projects can also maintain a distilled **`SUMMARY.md`** briefing refreshed alongside wiki exports.

![3-Column Knowledge Wiki](assets/screenshots/knowledge-wiki.png)

---

## 4. Memory Vault & Bi-Temporal Time Travel
- **Memory Vault:** Search and filter every fact by entity, predicate, status, or quote; use **Remember** (supporting optional `ttl_days` expiration) / **Ingest** / **Connect Repo** modals; click **Explain** for the full JSON audit trail, **Retract Claim** (`retract_claim`) to withdraw a single claim without tombstoning unrelated facts in the same episode, or **Forget** to retract and GDPR-tombstone an entire episode.
- **Time Travel:** Replay the exact belief state at any `as_of` (world validity) or `known_at` (system knowledge) timestamp, or click **Compute Diff** to inspect every belief added, superseded, cascade-invalidated, or disputed between two dates.

![Memory Vault](assets/screenshots/memory-vault.png)

![Bi-Temporal Time Travel](assets/screenshots/time-travel.png)

---

## 5. Code & Impact + Health & Verify
- **Code & Impact:** Browse polyglot code graph symbols (`ws_code_nodes`) and pick any source file to compute its direct + transitive reverse importers, affected tests, and linked memory facts.
- **Health & Verify:** Run non-destructive drift detection (`memorymesh verify`) comparing active beliefs against live repository files, and inspect any `QUARANTINED` prompt-injection findings (`file:line`).

---

## 6. Disputes & Queue + Semantic Contradictions + Draft Verifier
The **Disputes & Queue** tab combines all conflict guardrails in one screen:
1. **Open Equal-Trust Disputes:** Side-by-side cards with confidence scores, verbatim quotes, and 1-click **Select as Winner**.
2. **Cross-Predicate Semantic Contradictions:** Highlights `NEGATION_CLASH` and `MUTUAL_EXCLUSION` conflicts across different predicates on the same entity.
3. **Verify LLM Draft Against Active Memory:** Paste any drafted answer and click **Verify Draft** to catch superseded stale values (`STALE_VALUE_IN_DRAFT`) or policy violations (`DRAFT_NEGATION_CLASH`) before sending.
4. **Schema & Entity Review Queue:** One-click **Promote** for newly discovered predicates and **Merge Alias** for entities.

![Disputes, Semantic Contradictions & Draft Verifier](assets/screenshots/disputes-draft-verifier.png)

---

## 7. Compare Live + Agent Ledger + Connect & Sync
- **Compare Live:** Side-by-side playground running your query through **MemoryMesh** vs. a **Naive Append-Only Baseline** to inspect stale leakage and dispute handling live.
- **Agent Ledger:** Chronological append-only audit log filterable by `agent_id`, with 1-click **Undo** rollback on episodes.
- **Connect & Sync:** Generate revocable `mm_tok_...` device tokens, copy the laptop + harness connect snippet, and manage connected machines.

![Multi-Agent Activity Ledger](assets/screenshots/agent-ledger.png)

![Connect & Cloud Sync](assets/screenshots/cloud-connect-sync.png)

---

Next: **[05 · Multi-Machine Cloud Sync & Deployment →](05-cloud-sync-and-deployment.md)**
