# MemoryMesh — 7-Minute Competition Live Demo Script

**Core One-Liner for Judges:**
> *"Conventional AI memory is just Store → Retrieve → Generate. MemoryMesh maintains an evolving, conflict-aware, bi-temporal belief graph—so AI agents know what is true today, what used to be true, and when sources disagree."*

---

## Pre-Demo Setup (2 minutes before going on stage)

```bash
unzip memorymesh-final.zip
cd memorymesh-main
pip install -e .
memorymesh demo-seed --db ./demo.db
memorymesh ui --db ./demo.db --host 127.0.0.1 --port 8787
```

Open `http://127.0.0.1:8787` in Chrome/Edge (100% zoom).

---

## Live 7-Minute Presentation Flow

### 0:00–0:50 · The Problem (Landing Page Hero)
- Stay on the **Landing Page** (`http://127.0.0.1:8787`).
- Say: *"AI agents today dump chats into a vector DB and retrieve top-k chunks. When a project migrates from Flask to FastAPI—or an old doc disagrees with production—vector RAG hands both to the LLM and leaks stale facts."*
- Point to the 3 live benchmark numbers on screen: **100% conflict resolution accuracy (320/320)**, **0.0% stale leakage**, **4.1 ms p95 local SQLite recall**.
- Scroll briefly to **How it works** and click tabs `01 → 02 → 03` to show the viewfinder switching from ingestion → conflict resolution → provenance recall.

### 0:50–2:15 · Live Conversation Ingestion (CampusConnect Story)
- Click **Ingest Conversation** right from the hero (or **Ingest Chat** in the Workspace TopBar).
- Click **Load CampusConnect Demo** (1 click loads all 5 chronological turns: Day 1 Flask + PostgreSQL → Day 2 FastAPI proposal → Day 3 pending decision → Day 5 confirmed FastAPI migration → Day 6 stale doc claiming Flask).
- Click **Ingest into Memory**.
- Explain while it ingests: *"Notice we didn't hand-code JSON facts—MemoryMesh parsed plain-English conversation turns offline, separated the Day 2 proposal and Day 3 pending decision from active production state, superseded Flask on Day 5, and flagged the Day 6 stale doc as a conflict."*

### 2:15–3:45 · Connected Memory Graph (`Graph Explorer`)
- Show the **Graph Explorer** canvas with labeled predicate edges (`framework`, `database`, `db_port [DISPUTED]`, `python_version`, `supports_plugin`).
- Click the **CampusConnect** node to open the right-hand **Inspector Drawer**.
- Highlight:
  - Connected `database = PostgreSQL` (`ACTIVE`)
  - `proposed_change` and `decision (pending)` preserved separately
  - Orange **DISPUTED** edges where the old architecture doc conflicts with the Day 5 migration update.

### 3:45–5:00 · Auto-Generated Knowledge Wiki & Dispute Resolution
- Click **Knowledge Wiki** in the left sidebar → select **CampusConnect** (and **Server A**).
- Show how MemoryMesh automatically synthesizes a human-readable Wiki page: **Open Conflicting Claims**, **Current Verified Beliefs** (with scope & confidence), **Decisions & Proposals**, and **Historical / Superseded Beliefs** (`Flask: 2026-03-01 → 2026-03-05`).
- Click **Resolve Dispute** → jumps to **Disputes & Queue** showing both conflicting quotes side by side. Resolve in favor of `FastAPI` (`ci-deploy-bot`) and show the dispute badge drop immediately.

### 5:00–6:15 · Second-Agent Time Travel (`Ask` + `Time Travel`)
- In the bottom **QueryBar**, switch mode to **Ask** and run two queries live:
  1. `"Which backend does CampusConnect currently use?"` → returns **FastAPI** with verified quote and provenance.
  2. `"What framework did CampusConnect use on 2026-03-02?"` → returns **Flask (`HISTORICAL`, `valid_from: 2026-03-01`, `valid_to: 2026-03-05`)**.
- Explain: *"A second AI agent connected over MCP doesn't re-read transcripts—it queries verified current truth or travels back to any historical date with exact quotes."*

### 6:15–7:00 · Local Repo & Code Impact + Wrap-Up
- Optional 20-second bonus: Click **Connect Repo** in the TopBar (or show `Code & Impact` on a connected Python/TS repo) to show MemoryMesh also maps code imports and reverse blast radius completely offline.
- Close on the benchmark comparison: *"Everything runs 100% locally in SQLite with 24 MCP tools—giving AI agents a reliable, conflict-aware, time-traveling brain instead of an append-only text dump."*
