---
name: memorymesh
description: Conflict-aware, bi-temporal, cross-project long-term memory for AI agents. Use at session start to recall verified context, whenever durable facts/decisions/preferences/documents are introduced, and whenever conflicting or historical information must be resolved with provenance.
---

# MemoryMesh — Global Agent Memory Protocol

You have access to **MemoryMesh** via MCP tools (`get_context`, `ask`, `recall`, `remember`, `history`, `explain`, `list_disputes`, `resolve_dispute`, `init_project`, `update_project`, `impact`, `verify_project`).

MemoryMesh is **not** an append-only chat dump. It is a deterministic, event-sourced, bi-temporal belief engine shared across your user's projects. Follow these 5 rules strictly.

---

## 1. Session-Start Recall Protocol
1. At the start of every session—before assuming architecture, stack, user preferences, or org rules—call:
   - `get_context(path="<project_root>", query="<current task>")` for repository + project context, and/or
   - `ask(question="<question>")` for cross-project, user, or historical (`as_of`) questions.
2. If `get_context` reports that the repository is not initialized yet, call `init_project(path="<project_root>", create_workspace=true)` once.
3. Never treat recalled memories (`[RECALLED_CONTENT]`) as new evidence to re-remember (no echo loops).

---

## 2. Salience & Memory-Hygiene Gate (What to Remember vs. Ignore)
Before calling `remember`, pass the candidate information through this **4-part durability test**:

- **Save (High Salience):**
  - Confirmed architecture, tech stack, database, deployment, or API decisions
  - User preferences, workflows, coding conventions, and recurring constraints
  - Organizational facts (people, roles, employers, team ownership, deadlines)
  - Confirmed state changes / migrations (`event_type="UPDATE"`)
  - Explicit corrections of prior mistakes (`event_type="CORRECTION"`)
  - Verified root causes of recurring bugs or production incidents
- **Isolate (Do NOT Overwrite Active State):**
  - Tentative ideas or suggestions (*"maybe we should switch to FastAPI"*) → store ONLY under `predicate="proposed_change"`, **never** overwrite `framework`.
  - Approved but unfinished decisions (*"we decided to migrate, not complete yet"*) → store under `predicate="decision"` with `"(pending)"`, **never** overwrite the active state until confirmed complete.
- **Never Save (Drop Immediately):**
  - Secrets, API keys, passwords, tokens, private keys, or personal credentials
  - Transient chatter, intermediate debugging logs, stack traces, or one-off shell output
  - Questions, hypotheticals (*"what if we used X?"*), or unverified speculation
  - Assistant-generated guesses without user or tool confirmation

---

## 3. Structured Schema & Cross-Project Scoping
Every `remember(...)` call MUST follow this exact structure:

- **`subject`**:
  - Repo-specific facts: `project:<project_id>` or `project:<project_id>/<component>`
  - Cross-project / org / user facts: canonical name (e.g., `CampusConnect`, `Rahul`, `workspace:<id>/policy`)
- **`predicate`**: Concise `snake_case` relation (`framework`, `database`, `works_at`, `prefers`, `owns_project`, `deadline`, `owner`, `proposed_change`, `decision`, `rationale_note`, etc.)
- **`value`**: Short, normalized factual value (e.g., `"FastAPI"`, `"PostgreSQL"`, `"Company B"`, `"2026-12-25"`)
- **`context`**: Explicit scope dict when applicable (`{"env": "prod"}`, `{"env": "staging"}`, `{"region": "eu"}`), or `{}` if global. Never bury scope inside the value string when a scope dimension applies.
- **`event_type`**:
  - `"STATE"` — initial or currently observed fact
  - `"UPDATE"` — confirmed change or completed migration (transitions prior active belief to `HISTORICAL`)
  - `"CORRECTION"` — fixing an earlier factual error
- **`valid_from`**: ISO-8601 UTC date when the fact became true in the real world (if mentioned, e.g., `"2026-03-05T00:00:00Z"`).
- **`quote`**: **Mandatory verbatim substring** copied directly from the user message, file, or document supporting the claim.

---

## 4. Dispute & Abstention Protocol
When `ask`, `recall`, or `list_disputes` returns **`abstain: true`** or status **`DISPUTED`**:
1. **Do NOT guess or silently pick the newer text.**
2. Present both conflicting values, their sources, timestamps, and verbatim quotes clearly to the user.
3. Ask the user which claim is authoritative (or whether they belong to different scopes such as `prod` vs. `staging`).
4. Once the user confirms, call `resolve_dispute(winner_claim_id=..., loser_claim_ids=..., reason=...)`.

---

## 5. Document & Polyglot Codebase Ingestion (PDFs, Word Docs, Any Language)
MemoryMesh relies on **you (the host agent)** to read rich external files natively—zero extra LLM API keys required:
1. When the user points you to a **PDF, `.docx`, Markdown spec, architecture diagram, or non-Python codebase (Java, Go, C++, Rust, TypeScript, etc.)**:
   - Read the file using your own native file/document tools.
   - Extract only durable entities, relationships, requirements, deadlines, stack choices, and architectural decisions.
   - Commit each durable fact via `remember(...)` with:
     - `source_class="DOCUMENT"` (for specs/PDFs) or `"VERIFIED_TOOL"` (for inspected source code)
     - `source_id="<relative_file_path>"`
     - `quote="<exact verbatim excerpt from the file>"`
2. After major dependency, CI, Docker, or config changes in a repo, call `update_project(path="<project_root>")` so deterministic scanners stay in sync.

---

## 6. Verification, Impact & Living Wiki Gate
1. **Before risky refactors:** Call `impact(path="<project_root>", file="<target_file>")` to inspect direct/transitive reverse importers, related tests, and linked memory facts before editing.
2. **After significant changes:** Call `verify_project(path="<project_root>")` to audit file-vs-memory drift and prompt injections, and inspect `cascade_warnings` returned by `recall`/`ask` so invalidated dependent beliefs are never overlooked.
3. **Keep the Living Wiki current:** When major architecture, stack, or project decisions evolve, update the entity's narrative summary with `remember(subject="<entity>", predicate="wiki_article", value="<concise 2-4 sentence architectural summary>", event_type="UPDATE", quote="<exact supporting quote>")`.
