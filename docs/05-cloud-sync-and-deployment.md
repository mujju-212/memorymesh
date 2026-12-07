# 05 · Multi-Machine Cloud Sync & Deployment

Because MemoryMesh is **event-sourced with deterministic content-addressed IDs**, syncing memory across multiple machines (Laptop A ↔ Cloud ↔ Laptop B) is clean **set-union event sync** with zero merge conflicts.

![Multi-Machine Vercel + Supabase Cloud Sync Topology](assets/diagrams/cloud-sync-topology.svg)

---

## How Multi-Machine Sync Works

1. **Local Speed Stays 4 ms Offline:** AI agents on Laptop A and Laptop B always read/write their local `~/.memorymesh/memory.db` SQLite database directly—no network latency on tool calls.
2. **Verbatim Quote & Episode Blob Transport:** `memorymesh cloud sync` bundles each event's referenced `blobs` (`content_sha256` / `quote_sha256`) inside `_blobs` on push and restores them on pull so every machine has full quote provenance.
3. **Deterministic Convergence:** Both laptops replay the union of all events through the exact same `core/policy.py` conflict ladder—converging to **identical active beliefs, historical timelines, and open disputes** (verified by `tests/test_cloud_sync_e2e.py`).
4. **Optional Cloud Login Gate:** When deployed to Vercel with Supabase credentials, `/api/mode` returns `"mode": "cloud", "auth_required": true`, automatically enabling the **Cloud Auth Gate** (GitHub OAuth, Google OAuth, Email/Password, or direct `mm_tok_...` unlock). Local `memorymesh` runs with `"mode": "local", "auth_required": false` and zero login friction.

![Cloud Mode Supabase Auth Gate](assets/screenshots/cloud-auth-gate.png)

---

## Security Model (Supabase RLS + Revocable `mm_tok_...` Tokens)

- **Row-Level Security (`supabase/schema.sql`):** Every row in `public.mm_tokens` and `public.mm_events` is scoped to `user_id = auth.uid()`.
- **SHA-256 Hashed Tokens:** Raw `mm_tok_...` tokens are shown **only once** at creation time. Only `token_hash` (SHA-256) and `token_prefix` are stored in Postgres.
- **Instant Revocation:** Revoking a laptop's token in **Connect & Sync** immediately blocks its next `cloud sync` with HTTP `401`.
- **Local File Permissions:** `memorymesh cloud login` writes `~/.memorymesh/cloud.json` with `0600` (owner read/write only) permissions and verifies the token against the hub before saving.

---

## Deploying to Vercel + Supabase (5-Minute Free-Tier Setup)

For the full copy-paste deployment runbook (including the exact 5 Vercel environment variables `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `VITE_SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY`, OAuth redirect URL, and troubleshooting), see **[`DEPLOY_VERCEL_SUPABASE.md`](../DEPLOY_VERCEL_SUPABASE.md)**.

### Quick Laptop Link Commands
```bash
# 1. Verify token, save ~/.memorymesh/cloud.json (0600), and run initial sync
memorymesh cloud login https://<your-app>.vercel.app mm_tok_YOUR_SECRET_TOKEN

# 2. Check hub reachability, last sync timestamp, and local event/fact/dispute counts
memorymesh cloud status

# 3. Push local events + pull remote events + deterministic replay
memorymesh cloud sync
memorymesh cloud sync --json   # machine-readable output for scripts/hooks

# 4. Disconnect this laptop cleanly
memorymesh cloud logout
```

---

Next: **[06 · CLI, MCP & REST API Reference →](06-cli-and-mcp-reference.md)**
