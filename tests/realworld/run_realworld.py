"""Run real-world scenario transcripts through MemoryMesh end-to-end.

Usage:
  # offline / deterministic (rule extractor only):
  python -m tests.realworld.run_realworld

  # live LLM extraction (credentials come ONLY from env vars, never files):
  MEMORYMESH_LLM_BASE_URL=https://... MEMORYMESH_LLM_API_KEY=... \
      python -m tests.realworld.run_realworld --llm

Results are written to tests/realworld/results/report.md
"""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from memorymesh.capture.extractor import ingest_transcript
from memorymesh.core.engine import MemoryMesh

from tests.realworld.llm_client import make_llm_fn
from tests.realworld.scenarios import SCENARIOS

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _write_transcript(tmp: Path, name: str, messages: list[dict]) -> Path:
    p = tmp / f"{name}.jsonl"
    p.write_text("\n".join(json.dumps(m) for m in messages), encoding="utf-8")
    return p


def run(use_llm: bool) -> dict:
    llm_fn = make_llm_fn() if use_llm else None
    if use_llm and llm_fn is None:
        print("MEMORYMESH_LLM_BASE_URL / MEMORYMESH_LLM_API_KEY not set -> falling back to rule extractor")

    report_rows = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for sc in SCENARIOS:
            mm = MemoryMesh(":memory:")
            try:
                tpath = _write_transcript(tmp, sc["name"], sc["messages"])
                ing = ingest_transcript(mm, tpath, agent_id="claude-code@laptop", llm_fn=llm_fn)
                query_hits = []
                for q in sc["queries"]:
                    res = mm.recall(
                        subject=q["subject"],
                        predicate=q.get("predicate"),
                        context=q.get("context"),
                        now="2026-12-10T00:00:00Z",
                        log_recall=False,
                    )
                    got = {b["value"] for b in res["primary_beliefs"]}
                    hit = bool(got & set(q["expect_any"]))
                    query_hits.append(
                        {
                            "query": q,
                            "got": sorted(got),
                            "abstain": res["abstain"],
                            "hit": hit,
                        }
                    )
                n_hit = sum(1 for h in query_hits if h["hit"])
                report_rows.append(
                    {
                        "scenario": sc["name"],
                        "episodes_processed": ing["episodes_processed"],
                        "skipped_assistant": ing["skipped_assistant"],
                        "claims_ingested": ing["claims_ingested"],
                        "queries": query_hits,
                        "query_hits": f"{n_hit}/{len(query_hits)}",
                    }
                )
                print(
                    f"[{sc['name']}] episodes={ing['episodes_processed']} "
                    f"skipped_assistant={ing['skipped_assistant']} claims={ing['claims_ingested']} "
                    f"query_hits={n_hit}/{len(query_hits)}"
                )
            finally:
                mm.close()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / "report.json"
    out.write_text(json.dumps(report_rows, indent=2), encoding="utf-8")

    lines = [
        "# Real-World Scenario Run Report",
        "",
        f"LLM extraction: {'enabled' if llm_fn else 'offline rule extractor'}",
        "",
        "| Scenario | Episodes | Skipped (assistant) | Claims | Query hits |",
        "|---|---|---|---|---|",
    ]
    total_hits = 0
    total_q = 0
    for r in report_rows:
        h, t = r["query_hits"].split("/")
        total_hits += int(h)
        total_q += int(t)
        lines.append(
            f"| {r['scenario']} | {r['episodes_processed']} | {r['skipped_assistant']} | {r['claims_ingested']} | {r['query_hits']} |"
        )
    lines += ["", f"**Overall query accuracy: {total_hits}/{total_q}**", ""]
    for r in report_rows:
        lines.append(f"## {r['scenario']}")
        for qh in r["queries"]:
            lines.append(f"- `{qh['query'].get('subject')}` / `{qh['query'].get('predicate')}` ctx={qh['query'].get('context')} -> got={qh['got']} abstain={qh['abstain']} hit={qh['hit']}")
        lines.append("")
    (RESULTS_DIR / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\nOverall query accuracy: {total_hits}/{total_q}")
    print(f"Wrote {out} and {RESULTS_DIR / 'report.md'}")
    return {"rows": report_rows, "hits": total_hits, "total": total_q}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="use live LLM extractor from env vars")
    args = ap.parse_args()
    run(use_llm=args.llm)
