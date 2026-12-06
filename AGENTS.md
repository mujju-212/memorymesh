## Shared memory (MemoryMesh)
- At the start of a task, call `recall(subject=..., intent="current")` for entities involved.
- When you observe a durable fact in tool output (version, config, owner, endpoint, decision), or
  the user states one, call `remember` with the exact quote and `evidence_basis`.
- Never `remember` something you only know from `recall` output (set `evidence_basis=FROM_MEMORY_RECALL`
  or skip it).
- Do not remember questions, plans, hypotheticals, or your own guesses as facts.
- If `recall` returns `abstain: true` or disputes, tell the user instead of picking a side.
- Include `context` (env/region/service) whenever the fact is environment-specific.
