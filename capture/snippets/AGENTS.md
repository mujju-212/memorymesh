## Shared memory (MemoryMesh)
- At task start for non-trivial work, call `get_context(query=...)` (or `recall(subject=..., intent="current")` / `ask(question=...)`). Skip MemoryMesh for trivial single-line typo fixes, formatting tweaks, or pure syntax Q&A.
- Before refactoring shared files, call `impact(file_path=...)` to inspect importers, tests, and linked facts.
- With Stop/PreCompact hooks (Claude Code), transcripts auto-capture; call `remember_note(note=...)` mid-session only for high-salience decisions, migrations (`UPDATE`), or corrections (`CORRECTION`). Without Stop hooks (Codex, Cursor, Gemini CLI), call `remember_note(note=...)` once before wrapping up a non-trivial task. Use `ttl_days=<N>` for temporary notes.
- `quote` is optional (`quote=None` on `remember`, omitted on `remember_note`). If provided, use an accurate verbatim excerpt—never fabricate quotes, never `remember` content that came only from `recall` output, and never store secrets, keys, or tokens.
- If `recall`, `ask`, or `list_disputes` returns `abstain: true` or `DISPUTED`, present both conflicting values with sources/quotes and ask the user to resolve via `memorymesh resolve` or the MemoryMesh Web UI—never pick a side silently.
- Include `context` (env/region/service) whenever a fact is environment-specific.
