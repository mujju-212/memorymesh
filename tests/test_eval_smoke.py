"""Eval smoke: the deterministic conflict suite must stay at 100%.

Runs a small subset (not the full 320) so CI stays fast; the full report
is available via ``python3 -m memorymesh.eval.report``.
"""

from __future__ import annotations

from memorymesh.eval.generator import generate_benchmark_cases, generate_held_out_cases
from memorymesh.eval.metrics import evaluate_system


def test_generated_subset_perfect():
    cases = generate_benchmark_cases(n_cases=32, seed=2026)
    res = evaluate_system(cases, "MemoryMesh")
    assert res["accuracy"] == 1.0
    assert res["stale_leakage_rate"] == 0.0


def test_held_out_subset_perfect():
    cases = generate_held_out_cases(n_cases=16)
    res = evaluate_system(cases, "MemoryMesh")
    assert res["accuracy"] == 1.0
