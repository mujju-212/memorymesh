import os
import subprocess
import time
from pathlib import Path

from memorymesh.context.builder import build_context
from memorymesh.eval.real_eval import (
    GoldFact,
    RealRepoCase,
    check_performance_budgets,
    evaluate_context_recall,
    evaluate_history_replay,
    evaluate_scanner_gold,
)
from memorymesh.locate import locate
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.update import update_project


def test_scanner_gold_eval_and_budgets(tmp_path):
    repo = tmp_path / "sample"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname = "sample"\nrequires-python = ">=3.11"\n', encoding="utf-8")
    case = RealRepoCase(
        name="sample",
        repo_path=repo,
        gold_facts=(
            GoldFact("", "project_name", "sample"),
            GoldFact("", "python_requires", ">=3.11"),
        ),
    )
    res = evaluate_scanner_gold([case])
    assert res["precision"] == 1.0 and res["recall"] == 1.0

    budgets = check_performance_budgets(init_seconds=12.4, noop_update_seconds=0.35, context_p95_ms=85.0)
    assert budgets["all_passed"] is True


def test_history_replay_and_context_recall_and_budgets_e2e(tmp_path: Path):
    repo = tmp_path / "origin"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "eval@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Eval"], check=True)

    commits = []

    def _commit(msg: str, date_iso: str) -> None:
        env = dict(os.environ, GIT_AUTHOR_DATE=date_iso, GIT_COMMITTER_DATE=date_iso)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True, env=env)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", msg], check=True, env=env)
        sha = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
        commits.append(sha)

    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nrequires-python = ">=3.11"\n', encoding="utf-8")
    (repo / "requirements.txt").write_text("flask>=3.0\n", encoding="utf-8")
    _commit("c1: init", "2026-01-01T00:00:00Z")

    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nrequires-python = ">=3.12"\n', encoding="utf-8")
    (repo / "requirements.txt").write_text("fastapi>=0.110\n", encoding="utf-8")
    _commit("c2: upgrade", "2026-02-01T00:00:00Z")

    (repo / "requirements.txt").write_text("# emptied\n", encoding="utf-8")
    _commit("c3: drop reqs", "2026-03-01T00:00:00Z")

    hist_res = evaluate_history_replay(repo, commits)
    assert hist_res["accuracy"] == 1.0, hist_res
    assert hist_res["exact_matches"] == 3

    # Context recall & performance budgets check
    t0 = time.perf_counter()
    init_project(InitOptions(path=repo, project_id="demo"))
    init_s = time.perf_counter() - t0

    loc = locate(path=repo, env={})
    ctx_eval = evaluate_context_recall(loc, [("requires-python", ">=3.12"), ("demo", "demo")])
    assert ctx_eval["recall"] == 1.0
    assert check_performance_budgets(
        init_seconds=init_s,
        noop_update_seconds=0.1,
        context_p95_ms=ctx_eval["p95_ms"],
    )["all_passed"]
