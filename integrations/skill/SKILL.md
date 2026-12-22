---
name: memorymesh
description: Persistent temporal project memory via MemoryMesh MCP. Use to load project context, recall decisions or history, check file-change impact, record key decisions/corrections, and surface memory disputes without guessing.
---

# MemoryMesh

Use the `core` MemoryMesh MCP tools to keep decisions grounded across sessions. Works uniformly across Claude Code, OpenAI Codex CLI, Cursor, Gemini CLI, and Antigravity.

## Core Rules

1. **Ground first (skip trivial edits)**: Call `get_context` at task start for non-trivial project work, refactors, debugging, or architecture questions. **Skip** MemoryMesh for trivial single-line typo fixes, formatting tweaks, or pure syntax Q&A.
2. **Check impact before refactors**: Before editing shared or architectural files, call `impact(file_path=...)` (parameter is `file_path`, not `file`).
3. **Never resolve disputes yourself**: Coding agents have `can_resolve: false`. If any response returns `DISPUTED` or `abstain: true`:
   - Stop and do not pick a side silently.
   - Present both conflicting values with their **source**, **timestamp**, and **quote**.
   - Direct the user to resolve via `memorymesh resolve` (CLI) or the MemoryMesh Web UI.
4. **Write selectively & respect harness hooks**:
   - **Harnesses with Stop/PreCompact hooks (Claude Code)**: Full transcripts are auto-captured at compaction/session end. Call `remember_note(note=...)` mid-session only for high-salience decisions, migrations (`event_type="UPDATE"`), or corrections (`event_type="CORRECTION"`).
   - **Harnesses without Stop hooks (Codex, Cursor, Gemini CLI)**: Call `remember_note(note=...)` once before wrapping up any non-trivial task so key decisions and conventions persist across sessions.
   - Use `ttl_days=<N>` on `remember_note` for temporary branch/debugging notes (cleanable via `memorymesh prune`).
   - **Quotes policy**: `quote` is optional (`quote=None` is valid on `remember` and omitted on `remember_note`). When you do supply a `quote`, it must be an accurate verbatim excerpt—never fabricate quotes and never store secrets or tokens.
5. **Respect provenance**: Use `explain(fact_id)` to verify citations/confidence and `history(subject, predicate)` when timelines matter.

## Workflow

1. **Start**: `get_context(query="<task>", budget_tokens=2000, scope="project")`
2. **Targeted lookup**: `recall(subject, predicate, intent="current")` or `ask(question="<q>")`
3. **Pre-edit check**: `impact(file_path="<path>")`
4. **Key moment / handoff**: `remember_note(note="<decision/convention>", ttl_days=None)` or `remember(subject, predicate, value, event_type="STATE"|"UPDATE"|"CORRECTION")`
5. **Verify / maintain** (when asked or stale): `list_disputes()`, `verify_project()`, `update_project(plan=True)`, `init_project()`

## Tool Reference (`core` — 13 tools)

| Tool | Use when | Key parameters |
| :--- | :--- | :--- |
| `get_context` | Session start or broad task briefing | `query`, `budget_tokens=2000`, `path`, `project`, `scope="project"`, `refresh=False` |
| `ask` | Natural-language question over memory | `question`, `path`, `project`, `scope` |
| `recall` | Structured lookup (`current`, historical, scoped) | `subject`, `predicate`, `query`, `intent="current"`, `as_of`, `known_at`, `context`, `include_rejected=False`, `context_mode="applicable"`, `path`, `project`, `scope` |
| `remember_note` | Zero-friction natural-language decision/convention note | `note`, `subject`, `predicate`, `context`, `event_type="STATE"`, `source_class="AUTHORITATIVE_USER"`, `path`, `project`, `level`, `ttl_days=None` |
| `remember` | Structured high-salience write (`quote` optional) | `subject`, `predicate`, `value`, `quote=None`, `evidence_basis="OBSERVED"`, `source_id=None`, `source_class="AUTHORITATIVE_USER"`, `context`, `valid_from`, `valid_to`, `event_type="STATE"` |
| `retract_claim` | Retract a single claim/fact by ID (admin/authorized) | `claim_id`, `reason`, `path` |
| `history` | Full evolution of a fact over time | `subject`, `predicate`, `path`, `project`, `scope` |
| `explain` | Evidence, quote, and confidence for a fact | `fact_id`, `path` |
| `list_disputes` | Inspect unresolved conflicting facts | `path` |
| `impact` | Find facts/decisions affected by a file edit | `file_path`, `path`, `project` |
| `init_project` | Bootstrap MemoryMesh in a repo | `path`, `project`, `force=False`, `create_workspace=False`, `git_history=30`, `include_codebase=False` |
| `update_project` | Sync/backfill index (`plan=True` to preview) | `path`, `project`, `plan=False`, `force=False`, `backfill_history=30`, `include_codebase=False` |
| `verify_project` | Audit project memory integrity | `path`, `project` |
