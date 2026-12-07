# 09 · Security, Privacy & Prompt-Injection Defense

MemoryMesh is designed **local-first by default** with defense-in-depth protections for both local developer machines and optional Vercel + Supabase cloud deployments.

---

## 1. What Stays Local vs. What Syncs to Cloud

| Data | Local Mode (Default) | Cloud Sync Enabled (`memorymesh cloud login`) |
|---|---|---|
| Source code files & Polyglot CodeGraph | 100% local (`~/.memorymesh/memory.db`) | **Stays local** (never uploaded to Supabase) |
| Memory events & verbatim quote blobs | 100% local SQLite | Synced to your private Supabase `mm_events` table (RLS isolated by `user_id`) |
| Telemetry & analytics | **Zero telemetry** | **Zero telemetry** |
| Extra LLM API keys | **None required** | **None required** |

---

## 2. GDPR Hard Redaction (`Forget` / `TOMBSTONE`)

Because `events` is an immutable append-only log, MemoryMesh separates raw episode text and verbatim quotes into content-addressed SHA-256 `blobs`:
- Clicking **Forget** in the Memory Vault (or calling `mm.forget_episode(episode_id, reason)`) appends a `TOMBSTONE` event, **permanently deletes the underlying `blobs` rows**, and replays the belief store so every derived fact is removed.
- Any subsequent call to `explain()` returns `[REDACTED BY TOMBSTONE]` — zero raw text or quote survives on disk.

---

## 3. Prompt-Injection Defense (`scan/injection.py`)

Repositories often contain untrusted Markdown docs, issues, or third-party READMEs that could smuggle hidden prompt-injection payloads into an AI agent's context window.
- `memorymesh verify` and **Health & Verify** scan repository docs for hidden instruction overrides (e.g., *"ignore previous instructions"*, zero-width Unicode smuggling, malicious system-tag spoofing) while safely allowing standard emoji ZWJ sequences (`\u200d`).
- Flagged lines are surfaced with exact `file:line` coordinates and `QUARANTINED` badges before they can poison agent prompts.

---

## 4. Cloud Sync Auth & Credential Hardening

- **Row-Level Security (`supabase/schema.sql`):** Both `public.mm_tokens` and `public.mm_events` enforce `auth.uid() = user_id` policies in Postgres.
- **SHA-256 Token Hashing:** Personal laptop tokens (`mm_tok_...`) are shown only once on creation; only their SHA-256 digest is stored server-side.
- **Instant Revocation:** Clicking **Revoke** in **Connect & Sync** immediately invalidates that laptop's token (`HTTP 401` on next sync).
- **Local File Permissions:** `memorymesh cloud login` writes `~/.memorymesh/cloud.json` with `0600` (owner read/write only) permissions and refuses to save a token if the hub rejects it with `401`/`403`.
- **Server-Only Secrets:** `SUPABASE_SERVICE_ROLE_KEY` is never prefixed with `VITE_` and never sent to the browser.

---

Next: **[10 · Troubleshooting & FAQ →](10-troubleshooting-and-faq.md)**
