# Deploying MemoryMesh Cloud (Vercel + Supabase — Free Tier)

Deploy both the React Web UI (`web_ui/`) and the Python FastAPI Cloud Sync backend (`api/index.py`) inside **one single Vercel project**, backed by **Supabase** for user authentication and permanent Postgres event storage.

Local AI agents (Antigravity, Claude Code, Cursor, Codex) keep reading and writing `~/.memorymesh/memory.db` at **~4 ms offline**, while `memorymesh cloud sync` merges events across all your laptops and your Cloud Web Dashboard via deterministic set-union sync.

## Architecture at a Glance

1. **Local Machine (`~/.memorymesh/memory.db`)**: 24-tool MCP server + Global Skill (`SKILL.md`) + `memorymesh` local UI. Works 100% offline.
2. **Vercel Single Project (`vercel.json`)**:
   - Serves the built React + Vite frontend (`web_static/`).
   - Routes `/api/*` and `/v1/*` to `api/index.py` (Python FastAPI serverless function).
3. **Supabase Free Tier (`supabase/schema.sql`)**:
   - **Supabase Auth**: GitHub OAuth, Google OAuth, and Email/Password login.
   - **Supabase Postgres**: Stores SHA-256 hashed device tokens (`mm_tokens`) and append-only synced events (`mm_events`) isolated per user with Row-Level Security (RLS).

## Step 1 · Set Up Supabase (2 Minutes)

1. Create a free project at `https://supabase.com`.
2. Open **SQL Editor → New Query**, paste the entire contents of `supabase/schema.sql`, and click **Run**.
   - Creates `public.mm_tokens`, `public.mm_events`, indexes, and per-user RLS policies.
3. Configure Authentication (**Authentication → Providers**):
   - **Email**: Enabled by default.
   - **GitHub / Google OAuth** (optional): Enable your preferred providers, then open **Authentication → URL Configuration** and add your Vercel URL to **Redirect URLs**:
     - `https://<your-app>.vercel.app/#explorer`
4. Open **Project Settings → API** and copy your 3 keys:
   - **Project URL** (`https://<project-ref>.supabase.co`)
   - **`anon` public key**
   - **`service_role` secret key** (keep private — server-side only)

## Step 2 · Environment Variables to Paste into Vercel

In your Vercel project, go to **Settings → Environment Variables** and add these **5 variables** (applied to **Production**, **Preview**, and **Development**):

| Variable Name | Value | Scope / Visibility | Used By |
|---|---|---|---|
| `SUPABASE_URL` | `https://<project-ref>.supabase.co` | Server | `api/index.py` + `sync/supabase_store.py` |
| `SUPABASE_ANON_KEY` | `<your-supabase-anon-key>` | Server (returned by `/api/mode`) | `api/index.py` (JWT verification + AuthGate config) |
| `SUPABASE_SERVICE_ROLE_KEY` | `<your-supabase-service-role-key>` | **Secret (Server-only)** | `api/index.py` (admin PostgREST access for `mm_tokens` & `mm_events`) |
| `VITE_SUPABASE_URL` | `https://<project-ref>.supabase.co` | Client build (same as `SUPABASE_URL`) | `web_ui/` Vite build (optional fallback) |
| `VITE_SUPABASE_ANON_KEY` | `<your-supabase-anon-key>` | Client build (same as `SUPABASE_ANON_KEY`) | `web_ui/` Vite build (optional fallback) |

> **Security Note:** Never expose `SUPABASE_SERVICE_ROLE_KEY` with a `VITE_` prefix. Only the Python serverless function (`api/index.py`) reads it.

## Step 3 · Deploy to Vercel (2 Minutes)

1. Push your `memorymesh-main` repository to GitHub.
2. Open `https://vercel.com/new` and import your repository.
3. **Important (Keep Serverless Bundle Lean):** Vercel automatically installs from root `requirements.txt`. If you want the leanest Python serverless build (~25 MB, excluding `streamlit` and `plotly`), replace root `requirements.txt` on your deploy branch with `requirements-vercel.txt`:
   ```bash
   cp requirements-vercel.txt requirements.txt
   ```
   (`requirements-vercel.txt` includes only `pydantic`, `networkx`, `pyyaml`, `fastapi`, and `httpx`.)
4. Vercel reads `vercel.json` automatically:
   - **Build Command:** `cd web_ui && npm install && npm run build`
   - **Output Directory:** `web_static`
   - **Rewrites:** `/api/*` and `/v1/*` → `/api/index.py`, all other routes → `/index.html`
5. Paste the 5 environment variables from Step 2 and click **Deploy**.

## Step 4 · Post-Deploy Smoke Test (30 Seconds)

1. Verify Cloud Mode is active:
   ```bash
   curl https://<your-app>.vercel.app/api/mode
   ```
   Confirm the JSON response includes `"mode": "cloud"` and `"auth_required": true`.
2. Open `https://<your-app>.vercel.app` in your browser:
   - Click **Docs** to verify the built-in guides load.
   - Click **Open Workspace** → verify the **Sign in to MemoryMesh** Cloud Login Gate appears.
   - Sign in with GitHub, Google, or Email/Password.
3. Open the **Connect & Sync** tab in the left sidebar → enter a device label (e.g., `MacBook Pro`) → click **Generate Token** → copy your one-time `mm_tok_...` secret.

## Step 5 · Link Your Laptops & AI Agent Harnesses

Run these commands once on **Laptop A** and **Laptop B** (you can also copy them directly from the **Connect & Sync** tab):

```bash
pip install -e ./memorymesh-main
memorymesh cloud login https://<your-app>.vercel.app mm_tok_YOUR_SECRET_TOKEN
memorymesh setup antigravity --global
memorymesh setup claude-code --global
memorymesh cloud sync
```

### Useful Multi-Machine CLI Commands

| Command | What It Does |
|---|---|
| `memorymesh cloud login <url> <token>` | Verifies token against the hub, saves `~/.memorymesh/cloud.json` (`0600`), and runs initial sync |
| `memorymesh cloud sync` | Pushes local events + verbatim quote blobs and pulls remote events + deterministic replay |
| `memorymesh cloud status` | Shows hub URL, masked token prefix, `last_sync`, local event/fact/dispute counts, and reachability |
| `memorymesh cloud logout` | Removes `~/.memorymesh/cloud.json` from the current machine |
| `memorymesh` | Launches the local visual explorer at `http://127.0.0.1:8787` |

## Troubleshooting

| Symptom | Cause & Fix |
|---|---|
| `/api/mode` returns `"mode": "local"` on Vercel | `SUPABASE_URL` or `SUPABASE_SERVICE_ROLE_KEY` is missing in Vercel Environment Variables. Add them and redeploy. |
| Vercel build fails on Python bundle size (>250 MB) | Run `cp requirements-vercel.txt requirements.txt` before pushing so `streamlit`/`plotly` are excluded from the serverless function. |
| `memorymesh cloud login` returns `HTTP 401` | Token was mistyped or revoked. Generate a fresh token in **Connect & Sync**. |
| OAuth redirects back to landing page without signing in | Add `https://<your-app>.vercel.app/#explorer` to **Supabase → Authentication → URL Configuration → Redirect URLs**. |
