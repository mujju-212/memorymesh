# 02 · Quickstart & Agent Harnesses

MemoryMesh uses **one central hidden home (`~/.memorymesh/memory.db`)** instead of scattering config files inside every repository. That gives you zero repo clutter, instant sharing across Antigravity, Claude Code, Cursor, and Codex, and automatic onboarding whenever you open a new project.

![Central ~/.memorymesh/ Home & Multi-Harness Architecture](assets/diagrams/central-home-harnesses.svg)

---

## 1. Installation

Requires **Python 3.11+**.

```bash
# Core install (local SQLite + FTS5 + HashedNgram vectors + FastAPI/React Web UI + MCP)
pip install -e .

# Optional: enable Neural ONNX dense semantic embeddings (BAAI/bge-small-en-v1.5)
pip install -e ".[search]"
```

> **Embedder Selection:** When `fastembed` is installed, MemoryMesh automatically upgrades to `BAAI/bge-small-en-v1.5` with a process-wide singleton cache and an offline circuit-breaker fallback. Set `MEMORYMESH_EMBEDDER=hashed` to force zero-dependency hashed n-grams anytime.

---

## 2. One-Time Global Harness Setup

Run setup once per AI coding harness you use:

```bash
memorymesh setup antigravity --global
memorymesh setup claude-code --global
memorymesh setup cursor --global
memorymesh setup codex --global
memorymesh setup gemini-cli --global
memorymesh setup windsurf --global
```

### Exact Global Files Installed (`harness/setup.py`)
| Harness | Skill / Rules Destination | MCP Config Destination |
|---|---|---|
| `antigravity` | `~/.gemini/antigravity/skills/memorymesh/SKILL.md` | `~/.gemini/antigravity/mcp_config.json` |
| `claude-code` | `~/.claude/skills/memorymesh/SKILL.md` | `~/.claude.json` |
| `cursor` | `~/.cursor/rules/memorymesh.mdc` | `~/.cursor/mcp.json` |
| `codex` | `~/.codex/skills/memorymesh/SKILL.md` | `~/.codex/mcp.json` |
| `gemini-cli` | `~/.gemini/GEMINI.md` | `~/.gemini/settings.json` |
| `windsurf` | `~/.codeium/windsurf/memories/global_rules.md` | `~/.codeium/windsurf/mcp_config.json` |

What `--global` does automatically:
1. Initializes `~/.memorymesh/memory.db` (if not already present).
2. Installs the bundled **Global Skill (`SKILL.md`)** into each harness's global skills/rules path.
3. Merges the `memorymesh` MCP server entry (**13 `core`** tools by default, or **26 `full`** tools with `--profile full`) pointing to `~/.memorymesh/memory.db`.

### Switching Between Antigravity ↔ Claude Code ↔ Cursor ↔ Codex ↔ Gemini CLI ↔ Windsurf
Because all harnesses read and write the same `~/.memorymesh/memory.db` using `project:<name>` and `workspace:global` namespaces:
- Decisions recorded in **Antigravity** are immediately recallable in **Claude Code** (and vice versa) with full quote provenance.
- Opening a brand-new repository requires **zero manual setup** — your Global Skill registers it under `project:<repo-name>`.

---

## 3. How the Global Skill Works (Zero Extra LLM API Key)

MemoryMesh does **not** require a second LLM API key for extraction. Instead, `integrations/skill/SKILL.md` equips your host agent (which already has a frontier LLM) with 6 concrete protocols:
1. **Session Boot & Context Gate:** Call `get_context` or `ask` before answering architecture or project questions.
2. **Confirmed Decision Capture:** Call `remember` (or `remember_note` for free-text notes with optional `ttl_days`) with verbatim quotes whenever the user confirms a technical decision, preference, or constraint.
3. **Proposal Isolation:** Tag unconfirmed ideas with low-confidence / `UNVERIFIED_CHAT` or `AMBIGUOUS` extraction labels so they never overwrite active beliefs.
4. **Polyglot & Document Ingestion:** Read PDFs, Markdown specs, Java/Go/Rust/JS/TS/Python files natively and store distilled, quote-backed facts.
5. **Pre-Edit Impact & Verification Gate:** Call `impact` (blast radius) and `verify_project` before risky refactors.
6. **Wiki & Conflict Resolution:** Surface open `DISPUTED` claims instead of guessing silently, and use `retract_claim` to withdraw superseded single claims cleanly.

---

## 4. Keeping Repo Memory Fresh Automatically

| Method | Command | When to Use |
|---|---|---|
| **Manual / On-Demand Scan** | `memorymesh init` / `memorymesh update` | Scan configs (`pyproject.toml`, `package.json`, `requirements.txt`, `.env.example`, Docker, CI) and rebuild polyglot CodeGraph |
| **Git Hooks** | `memorymesh hooks install --project <id>` | Automatically refreshes memory & CodeGraph on `post-commit`, `post-merge`, and `post-checkout` |
| **Live File Watcher Daemon** | `memorymesh watch --path .` | Polls source & config files in the background and re-syncs incrementally |
| **Auto-Sync (`MEMORYMESH_AUTO_SYNC`)** | Enabled by default (`MEMORYMESH_AUTO_SYNC=0` to disable) | Keeps cloud sync & `SUMMARY.md` project briefing refreshed automatically |
| **Diagnostics & Hygiene** | `memorymesh doctor` / `memorymesh prune` | Audit DB, MCP wiring, hooks, embeddings, sync; expire `ttl_days`-lapsed facts |
| **Launch Local Web UI** | `memorymesh` *(bare command)* | Opens the visual workspace at `http://127.0.0.1:8787` from any directory |

---

Next: **[03 · The 5 Pillars Deep Dive →](03-five-pillars-deep-dive.md)**
