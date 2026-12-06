"""Real-repo evaluation: gold-fact precision/recall, history replay, context eval, and latency budgets."""
from __future__ import annotations

import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from memorymesh.context.builder import build_context
from memorymesh.core.engine import MemoryMesh
from memorymesh.locate import Located
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.emit import MemoryMeshGateway
from memorymesh.scan.init import run_init
from memorymesh.scan.runner import scan_project
from memorymesh.scan.update import update_project
from memorymesh.scope import qualify
from memorymesh.workspace import Project, init_workspace


@dataclass(frozen=True)
class GoldFact:
    local: str
    predicate: str
    value: str


@dataclass(frozen=True)
class RealRepoCase:
    name: str
    repo_path: Path
    gold_facts: tuple[GoldFact, ...]
    context_queries: tuple[tuple[str, str], ...] = ()


def evaluate_scanner_gold(cases: Sequence[RealRepoCase]) -> dict:
    """Measure deterministic scanner precision, recall, and F1 on hand-labeled real repos."""
    tp = fp = fn = 0
    per_repo: list[dict] = []
    for case in cases:
        res = scan_project(case.repo_path, case.name)
        got = {(f.local, f.predicate, f.value) for fs in res.files for f in fs.findings}
        gold = {(g.local, g.predicate, g.value) for g in case.gold_facts}
        r_tp = len(got & gold)
        r_fp = len(got - gold)
        r_fn = len(gold - got)
        tp += r_tp
        fp += r_fp
        fn += r_fn
        per_repo.append({
            "repo": case.name,
            "tp": r_tp,
            "fp": r_fp,
            "fn": r_fn,
            "precision": round(r_tp / (r_tp + r_fp), 4) if (r_tp + r_fp) else 1.0,
            "recall": round(r_tp / (r_tp + r_fn), 4) if (r_tp + r_fn) else 1.0,
        })
    prec = round(tp / (tp + fp), 4) if (tp + fp) else 1.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) else 1.0
    f1 = round(2 * prec * rec / (prec + rec), 4) if (prec + rec) else 0.0
    return {"precision": prec, "recall": rec, "f1": f1, "tp": tp, "fp": fp, "fn": fn, "repos": per_repo}


def evaluate_history_replay(repo_path: Path, commits: Sequence[str]) -> dict:
    """Automatic zero-label eval: replay update_project across N commits and compare vs manifest ground truth."""
    repo_path = Path(repo_path).resolve()
    if len(commits) < 2:
        raise ValueError("Need at least 2 commits for history replay evaluation")

    with tempfile.TemporaryDirectory(prefix="mm_hist_eval_") as tmp:
        tmp_path = Path(tmp)
        work = tmp_path / "repo"
        subprocess.run(["git", "clone", "-q", str(repo_path), str(work)], check=True)
        ws = init_workspace(tmp_path, "evalws")
        reg = ProjectRegistry(ws.db_path)
        reg.register(Project("repo", "repo", "repo"))
        mm = MemoryMesh(db_path=str(ws.db_path))
        gw = MemoryMeshGateway(mm)

        matches = 0
        steps: list[dict] = []
        try:
            for idx, sha in enumerate(commits):
                subprocess.run(["git", "-C", str(work), "checkout", "-q", sha], check=True)
                if idx == 0:
                    run_init(work, "repo", gateway=gw, registry=reg)
                else:
                    update_project(work, "repo", gateway=gw, registry=reg, force=True)

                truth_scan = scan_project(work, "repo")
                expected = {
                    (qualify("project", "repo", f.local), f.predicate, f.value)
                    for fs in truth_scan.files
                    for f in fs.findings
                }
                actual = {
                    (f["entity_id"], f["predicate"], f["value"])
                    for f in mm.store.list_facts(statuses=["ACTIVE"])
                    if str(f["entity_id"]).startswith("project:repo")
                }
                ok = expected == actual
                if ok:
                    matches += 1
                steps.append({
                    "commit": sha[:10],
                    "exact_match": ok,
                    "missing": len(expected - actual),
                    "extra": len(actual - expected),
                })
        finally:
            mm.close()

    return {
        "commits": len(commits),
        "exact_matches": matches,
        "accuracy": round(matches / len(commits), 4),
        "steps": steps,
    }


def evaluate_context_recall(
    loc: Located,
    queries: Sequence[tuple[str, str]],
    *,
    budget_tokens: int = 1500,
) -> dict:
    """Check whether build_context(query=...) surfaces expected facts within budget and p95 latency."""
    hits = 0
    latencies_ms: list[float] = []
    tokens_used: list[int] = []
    for query, expected_substr in queries:
        t0 = time.perf_counter()
        res = build_context(loc, query=query, budget_tokens=budget_tokens)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        tokens_used.append(res.tokens)
        if expected_substr.lower() in res.text.lower() and res.tokens <= budget_tokens:
            hits += 1

    lat_sorted = sorted(latencies_ms)
    p95 = round(lat_sorted[int(0.95 * (len(lat_sorted) - 1))], 2) if lat_sorted else 0.0
    avg_tok = round(sum(tokens_used) / len(tokens_used), 1) if tokens_used else 0.0
    return {
        "queries": len(queries),
        "hits": hits,
        "recall": round(hits / len(queries), 4) if queries else 1.0,
        "avg_tokens": avg_tok,
        "p95_ms": p95,
        "within_300ms_budget": p95 < 300.0,
    }


def check_performance_budgets(
    *,
    init_seconds: float,
    noop_update_seconds: float,
    context_p95_ms: float,
) -> dict[str, bool]:
    """Verify Phase 5 performance budgets: init < 60s, no-change update < 2s, get_context p95 < 300ms."""
    return {
        "init_under_60s": init_seconds < 60.0,
        "noop_update_under_2s": noop_update_seconds < 2.0,
        "context_p95_under_300ms": context_p95_ms < 300.0,
        "all_passed": init_seconds < 60.0 and noop_update_seconds < 2.0 and context_p95_ms < 300.0,
    }
