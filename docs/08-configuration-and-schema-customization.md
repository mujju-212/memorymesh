# 08 · Configuration & Schema Customization

MemoryMesh works out of the box with zero configuration, and lets you customize predicates, entity aliases, source trust tiers, agent ceilings, and runtime environment variables in `config/*.yaml`.

---

## 1. Customizing Predicates (`config/predicates.yaml`)

Predicates define cardinality, type validation, optional half-life decay, and aliases inside the deterministic conflict ladder (`core/policy.py`):

```yaml
predicates:
  framework:
    cardinality: single        # single -> newer authoritative claim supersedes older to HISTORICAL
    type: string
    aliases: ["web_framework", "backend", "backend_framework", "backend technology"]

  database:
    cardinality: single
    type: string
    aliases: ["db_engine"]

  python_version:
    cardinality: single
    type: semver
    half_life_days: 365
    aliases: ["python", "py_version", "python version"]

  supports_plugin:
    cardinality: multi         # multi -> multiple values coexist as ACTIVE simultaneously
    type: string
    aliases: ["supports", "plugin"]
```

### Runtime Promotion (Zero File Edits)
Whenever an agent or user records a fact with a brand-new predicate (e.g., `cache_backend`), MemoryMesh queues it in **Disputes & Queue → Schema & Entity Review Queue**. Click **Promote** (or call `mm.promote_predicate("cache_backend", cardinality="single")`) to register it permanently into SQLite runtime schema and replay deterministically.

---

## 2. Entity Aliases (`config/aliases.yaml`)

Bind multiple surface names to a single canonical entity so queries and conflict resolution never fragment across synonyms:

```yaml
entities:
  project:quickcart:
    type: Project
    aliases: ["QuickCart", "quickcart", "qc-app"]
  person:rahul:
    type: Person
    aliases: ["Rahul", "rahul@team"]
```

You can also merge aliases live via `mm.register_alias("project:quickcart", "qc-app")`, `memorymesh register-alias`, or `POST /api/aliases/merge`.

---

## 3. Source Trust Tiers (`config/trust.yaml` & `config/sources.yaml`)

MemoryMesh gates every claim by its `SourceClass` weight (`core/events.py` & `config/trust.yaml`) so low-trust rumors cannot overwrite confirmed engineering decisions or lockfiles:

| `SourceClass` | Trust Weight | Quarantined? | Typical Use |
|---|---:|---|---|
| `SYSTEM_OF_RECORD` | `1.00` | No | CI deploy bots, production config DBs, audit archives |
| `VERIFIED_TOOL` | `0.90` | No | Deterministic repo scanners (`scanner@memorymesh`), AST indexers |
| `AUTHORITATIVE_USER` | `0.80` | No | Direct user decisions, engineering ADRs (`eng-alice`, `eng-bob`) |
| `DOCUMENT` | `0.70` | No | Markdown specs, `README.md`, `ops-wiki` |
| `UNVERIFIED_CHAT` | `0.35` | No | Casual Slack speculation, unconfirmed chat (`slack-anon`) |
| `AGENT_INFERRED` | `0.30` | No | Agent hypotheses without direct tool/user confirmation |
| `EXTERNAL_UNTRUSTED` | `0.20` | **Yes** | Web scrapers, untrusted third-party text (`web-scraper`) |

### Policy Parameters (`config/trust.yaml`)
| Parameter | Default | Meaning |
|---|---|---|
| `tau` | `0.15` | Decisive trust gap required for a higher-trust source to override a lower-trust source |
| `tau_auth` | `0.90` | Authority threshold for automatic dispute settlement |
| `epsilon_time_hours` | `24` | Window below which inferred timestamps count as simultaneous (triggering `DISPUTED`) |
| `echo_window_hours` | `24` | Lookback window in `recall_log` to block recall-echo self-corroboration |
| `max_rejected_per_agent` | `50` | Rejection cap guard per agent |

---

## 4. Agent Trust Ceilings (`config/agents.yaml`)

Each writer identity has a `max_trust` ceiling, `can_resolve` permission, and `allowed_source_classes` list:
- **`admin@local`**: `max_trust: 1.00`, `can_resolve: true` (permitted to run `resolve_dispute`, `retract_episode`, `forget_episode`, `promote_predicate`, `register_alias`).
- **`ci-bot@prod`**: `max_trust: 1.00`, `can_resolve: false`, allowed: `SYSTEM_OF_RECORD`, `VERIFIED_TOOL`.
- **`scanner@memorymesh`**: `max_trust: 0.90`, `can_resolve: false`, allowed: `VERIFIED_TOOL`.
- **`antigravity@laptop` / `claude-code@laptop` / `cursor` / `codex-cli@laptop`**: `max_trust: 0.80`, `can_resolve: false`.

---

## 5. Environment Variables Reference

| Variable | Default | Purpose |
|---|---|---|
| `MEMORYMESH_HOME` | `~/.memorymesh` | Central hidden directory storing `memory.db` and `cloud.json` |
| `MEMORYMESH_DB` | `~/.memorymesh/memory.db` | Override exact SQLite database path |
| `MEMORYMESH_ROOT` | Current working directory | Override workspace root discovery |
| `MEMORYMESH_AGENT_ID` | `claude-code@laptop` | Default writer agent identity for CLI operations |
| `MEMORYMESH_EMBEDDER` | `auto` | `auto` (ONNX `BAAI/bge-small-en-v1.5` if `fastembed` installed, else hashed n-grams), `onnx`, or `hashed` |
| `MEMORYMESH_HUB_TOKEN` | *(read from `cloud.json`)* | Optional env override for personal sync token (`mm_tok_...`) |
| `SUPABASE_URL` | *(unset in local mode)* | Supabase Project URL (enables Cloud Mode on Vercel) |
| `SUPABASE_ANON_KEY` | *(unset in local mode)* | Supabase public anon key (used by `AuthGate` + JWT check) |
| `SUPABASE_SERVICE_ROLE_KEY` | *(secret, server-only)* | Supabase admin PostgREST key used strictly inside `api/index.py` |
| `VITE_SUPABASE_URL` / `VITE_SUPABASE_ANON_KEY` | *(unset)* | Client-side Vite build env vars for Cloud AuthGate |

---

Next: **[09 · Security, Privacy & Prompt-Injection Defense →](09-security-and-privacy.md)**
