# 10 · Troubleshooting & FAQ

Quick solutions for the most common local, MCP, embedding, and Vercel deployment issues.

---

## Common Issues & Fixes

### 1. MCP Server Doesn't Appear in Claude Code or Antigravity
- Re-run global setup and inspect the merged config:
  ```bash
  memorymesh setup claude-code --global
  memorymesh setup antigravity --global
  ```
- Fully restart your IDE / CLI session after running `setup` so the harness reloads its MCP server registry.
- Verify the MCP server launches cleanly from your terminal:
  ```bash
  python3 -m memorymesh.mcp_server.server --help
  ```

### 2. `fastembed` Slow or Failing Behind a Corporate / SSL Proxy
When `fastembed` is installed, its first run downloads `BAAI/bge-small-en-v1.5` (~130 MB) from HuggingFace.
- If you are offline or behind a self-signed SSL proxy, MemoryMesh automatically circuit-breaks after the first failure and falls back to `HashedNgramEmbedder` with zero retries.
- To skip ONNX model loading entirely and stay 100% instant offline:
  ```bash
  export MEMORYMESH_EMBEDDER=hashed
  ```

### 3. Port `8787` Already in Use When Running `memorymesh`
Launch the local Web UI on an alternate port:
```bash
memorymesh ui --port 8790
```

### 4. Backing Up or Resetting `~/.memorymesh/memory.db`
Because everything lives inside one SQLite database:
```bash
# Instant backup
cp ~/.memorymesh/memory.db ~/.memorymesh/memory.db.bak

# Full clean reset (removes all local memory)
rm -f ~/.memorymesh/memory.db ~/.memorymesh/memory.db-wal ~/.memorymesh/memory.db-shm
```

### 5. Vercel Deployment Hitting 250 MB Python Bundle Limit
Root `requirements.txt` includes optional local tools (`streamlit`, `plotly`). Before deploying to Vercel, swap in the lean serverless requirements file (~25 MB):
```bash
cp requirements-vercel.txt requirements.txt
```

### 6. `/api/mode` Still Returns `"mode": "local"` on Vercel
Verify that `SUPABASE_URL`, `SUPABASE_ANON_KEY`, and `SUPABASE_SERVICE_ROLE_KEY` are saved in **Vercel Project Settings → Environment Variables** for the active environment (Production / Preview) and trigger a fresh redeploy.

---

## Frequently Asked Questions

**Q: Do I need to run `memorymesh init` in every single project?**
No. Running `memorymesh setup <harness> --global` once points your agents to `~/.memorymesh/memory.db`. New projects are automatically namespaced under `project:<name>` as your agent works. Run `memorymesh init` only when you want a deep static config scan + polyglot CodeGraph for a specific repo.

**Q: Does MemoryMesh need an OpenAI or Anthropic API key?**
No. All conflict resolution, bi-temporal replay, multi-hop graph traversal, cross-predicate contradiction checks, and local embeddings run 100% deterministically on your CPU. When used via MCP, your host agent (Claude Code, Antigravity, Cursor) handles natural-language extraction using its own built-in model.

**Q: What happens if Laptop A and Laptop B both edit memory offline?**
Both laptops write to their local `~/.memorymesh/memory.db` at ~4 ms. When they run `memorymesh cloud sync`, deterministic event IDs merge via set-union and replay through `core/policy.py`—converging both laptops to identical active beliefs and flagging any equal-trust conflicts as `DISPUTED`.
