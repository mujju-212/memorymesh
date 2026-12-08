# 07 · Benchmarks & Verification

MemoryMesh publishes **only reproducible, runnable numbers**—no synthetic hype and honest reporting of where other tools lead.

---

## 1. Deterministic Conflict Resolution Suite (`eval/report.py`)

Run locally anytime with:
```bash
python3 -m memorymesh.eval.report
```

### Generated Conflict Suite (320 Cases)
| System | Accuracy (95% Wilson CI) | Stale Leakage | Dispute P / R | p95 Latency |
|---|---:|---:|---:|---:|
| `B1_append_only` | 38/320 (11.9%) | 245/264 (92.8%) | 1.00 / 0.00 | 0.62 ms |
| `B2_last_write_wins` | 76/320 (23.8%) | 189/264 (71.6%) | 1.00 / 0.00 | 0.61 ms |
| `B3_max_timestamp` | 95/320 (29.7%) | 170/264 (64.4%) | 1.00 / 0.00 | 0.63 ms |
| MemoryMesh (`no_trust_gate`) | 226/320 (70.6%) | 19/264 (7.2%) | 0.43 / 1.00 | 4.64 ms |
| MemoryMesh (`no_cascade`) | 282/320 (88.1%) | 38/264 (14.4%) | 1.00 / 1.00 | 4.44 ms |
| MemoryMesh (`no_disputed_state`) | 263/320 (82.2%) | 38/264 (14.4%) | 1.00 / 0.00 | 4.60 ms |
| MemoryMesh (`no_bitemporal`) | 302/320 (94.4%) | 18/264 (6.8%) | 1.00 / 1.00 | 4.24 ms |
| MemoryMesh (`no_echo_defense`) | 301/320 (94.1%) | 19/264 (7.2%) | 1.00 / 0.67 | 4.27 ms |
| **MemoryMesh (Full Engine)** | **320/320 (100.0%)** | **0/264 (0.0%)** | **1.00 / 1.00** | **4.26 ms** |

### Held-Out Conflict Suite (64 Separate Cases)
| System | Accuracy (95% Wilson CI) | Stale Leakage |
|---|---:|---:|
| `B1_append_only` | 16/64 (25.0%) | 32/32 (100.0%) |
| `B2_last_write_wins` | 16/64 (25.0%) | 32/32 (100.0%) |
| `B3_max_timestamp` | 16/64 (25.0%) | 32/32 (100.0%) |
| **MemoryMesh** | **64/64 (100.0%)** | **0/32 (0.0%)** |

---

## 2. Real-World Repository Test (QuickCart)

Tested against a full-stack polyglot repository (`quickcart`: Python Flask backend + React web + 2 React Native mobile apps):
- **Initial Config & Doc Scan:** `5` files / `48` verified claims (automatically caught a real contradiction where `README.md` claimed `Flask 3.0` while `backend/requirements.txt` pinned `Flask 2.3.3`).
- **Polyglot CodeGraph:** **2,193 code nodes / 2,620 edges** (honest comparison: Graphify's 40-language tree-sitter parser extracts **2,610 nodes / 6,045 edges** on the same repo—Graphify leads on deep static AST edge density; MemoryMesh leads on bi-temporal truth-keeping, conflict resolution, and zero-dependency local execution).
- **Blast Radius (`impact backend/utils/database.py`):** **17 direct reverse importers** identified deterministically.
- **Auto-Generated Wiki:** **20 pages** (`2` Memory & Entities + `18` Code Subsystems).

---

## 3. Test Suite and External QA Benchmark

| Suite | Command | What It Verifies |
|---|---|---|
| **Pytest regression suite** | `python -m pytest tests/ -v` | Core memory/policy, bi-temporal retrieval, extractor fallback, graph, REST/MCP smoke checks, codebase indexing, latency guard, eval adapters, and benchmark metric handling |
| **Conflict Benchmark** | `python -m memorymesh.eval.report` | 320 generated + 64 held-out conflict-resolution cases and ablations |
| **LoCoMo-10 diagnostic adapter** | `python -m memorymesh.eval.industry_benchmark --locomo-path /path/to/locomo10.json --no-llm` | Full 1,986-question offline lexical/extractive diagnostic plus evidence recall@k. This adapter is not the production hybrid retriever and is not directly comparable to published LLM-judge scores. |
| **LongMemEval adapter** | `python -m memorymesh.eval.industry_benchmark --longmemeval-path /path/to/longmemeval_s.json` | Runs token-F1/EM on a local upstream JSON dataset; dataset is not vendored. |
