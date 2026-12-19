## Shared memory (MemoryMesh)
- At task start, call `get_context(query=...)` (or `recall(subject=..., intent="current")` / `ask(question=...)`).
- Before refactoring shared files, call `impact(file_path=...)` to inspect importers, tests, and linked facts.
- `Stop` and `PreCompact` hooks auto-capture transcripts; call `remember(...)` mid-session only for high-salience decisions, migrations (`UPDATE`), or corrections (`CORRECTION`) with an exact `quote` and `evidence_basis`.
- Never `remember` content that came only from `recall` output, and never store secrets, keys, or tokens.
- If `recall`, `ask`, or `list_disputes` returns `abstain: true` or `DISPUTED`, present both conflicting values with sources/quotes and ask the user to resolve via `memorymesh resolve` or the MemoryMesh Web UI—never pick a side silently.
- Include `context` (env/region/service) whenever a fact is environment-specific.
