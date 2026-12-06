# MemoryMesh (project memory)


1. At the start of every session call MCP tool `get_context` with `path=<absolute path of the project you are working in>`.
2. If it says there is no workspace or the project is not scanned, call `init_project` with the same
   `path` (add `create_workspace=true` if there is no workspace). Then read the docs it lists and record
   durable facts (decisions, conventions, constraints) with `remember`, quoting the source. Then call
   `project_pending` with `ack=["enrichment"]`.
3. If `get_context` lists pending items, handle them, then `project_pending` with `ack=[refs]`.
4. When the user makes or confirms a decision, convention or constraint, call `remember` right away.
   Never store secrets, tokens or credentials.
5. After large changes (dependencies, CI, Docker, config) call `update_project`.
6. Pass `path` on every MemoryMesh tool call.
