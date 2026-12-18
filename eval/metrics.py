"""Evaluation metrics and 95% Wilson score confidence intervals (PRD §15.3 & §15.4)."""

from __future__ import annotations

import math
import time
from typing import Any

from memorymesh.eval.baselines import (
    run_b1_append_only_detailed,
    run_b2_last_write_wins_detailed,
    run_b3_max_timestamp_detailed,
    run_memorymesh,
)
from memorymesh.eval.generator import EvalCase


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float, float]:
    """Return (proportion, lower_95, upper_95) via Wilson score interval."""
    if total == 0:
        return 0.0, 0.0, 0.0
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return round(p, 4), round(max(0.0, center - half), 4), round(min(1.0, center + half), 4)


def _score_case(case: EvalCase, vals: set[str], abstain: bool, extra: dict[str, Any] | None = None) -> dict[str, Any]:
    ex = extra or {}
    polarities_ok = ex.get("polarities_ok", True)
    review_ok = ex.get("review_ok", True)
    confidence_ok = ex.get("confidence_ok", True)
    correct = (
        (abstain == case.expected_abstain)
        and (vals == case.expected_values)
        and polarities_ok
        and review_ok
        and confidence_ok
    )
    stale_leaked = bool(vals & case.expected_stale_values)
    minimal_ok = ex.get("unrelated_ok", True)
    return {
        "correct": correct,
        "stale_leaked": stale_leaked,
        "minimal_ok": minimal_ok,
        "abstain_pred": abstain,
        "abstain_gold": case.expected_abstain,
    }


def _baseline_extra(case: EvalCase, vals: set[str], raw_extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """Evaluate baseline outputs fairly based on what the baseline actually returned."""
    raw = raw_extra or {}
    extra: dict[str, Any] = {}
    if "unrelated_ok" in raw:
        extra["unrelated_ok"] = bool(raw["unrelated_ok"])
    if case.expected_polarities is not None:
        expected_pairs = {(v, bool(p)) for v, p in case.expected_polarities.items()}
        if "returned_polarities" in raw:
            extra["polarities_ok"] = set(raw["returned_polarities"]) == expected_pairs
        else:
            # If no polarity metadata was supplied, evaluate on value match only rather than forcing True
            extra["polarities_ok"] = vals == set(case.expected_polarities.keys())
    if case.expected_review_kinds or case.expected_ambiguous:
        review_ok = True
        rq_kinds = set(raw.get("review_kinds") or ())
        if case.expected_review_kinds and not case.expected_review_kinds.issubset(rq_kinds):
            review_ok = False
        if case.expected_ambiguous and not bool(raw.get("has_ambiguous", False)):
            review_ok = False
        extra["review_ok"] = review_ok
    return extra


def evaluate_system(cases: list[EvalCase], system_name: str, ablation: str | None = None) -> dict[str, Any]:
    latencies_ms: list[float] = []
    rows: list[tuple[EvalCase, dict[str, Any]]] = []

    for case in cases:
        t0 = time.perf_counter()
        if system_name == "B1_append_only":
            vals, abst, raw_extra = run_b1_append_only_detailed(case)
            extra = _baseline_extra(case, vals, raw_extra)
        elif system_name == "B2_last_write_wins":
            vals, abst, raw_extra = run_b2_last_write_wins_detailed(case)
            extra = _baseline_extra(case, vals, raw_extra)
        elif system_name == "B3_max_timestamp":
            vals, abst, raw_extra = run_b3_max_timestamp_detailed(case)
            extra = _baseline_extra(case, vals, raw_extra)
        else:
            vals, abst, extra = run_memorymesh(case, ablation=ablation)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
        rows.append((case, _score_case(case, vals, abst, extra)))

    total = len(rows)
    correct = sum(1 for _, s in rows if s["correct"])
    stale_eligible = [r for r in rows if r[0].expected_stale_values]
    stale_leaks = sum(1 for _, s in stale_eligible if s["stale_leaked"])

    def _cat_ci(cat: str) -> dict[str, Any]:
        sub = [r for r in rows if r[0].category == cat]
        hits = sum(1 for _, s in sub if s["correct"])
        p, lo, hi = wilson_ci(hits, len(sub))
        return {"hits": hits, "total": len(sub), "rate": p, "ci95": [lo, hi]}

    overall_p, overall_lo, overall_hi = wilson_ci(correct, total)
    stale_p, stale_lo, stale_hi = wilson_ci(stale_leaks, len(stale_eligible))

    lat_sorted = sorted(latencies_ms)
    p50 = round(lat_sorted[len(lat_sorted) // 2], 3) if lat_sorted else 0.0
    p95 = round(lat_sorted[int(0.95 * (len(lat_sorted) - 1))], 3) if lat_sorted else 0.0

    # Dispute precision/recall
    tp = sum(1 for _, s in rows if s["abstain_pred"] and s["abstain_gold"])
    fp = sum(1 for _, s in rows if s["abstain_pred"] and not s["abstain_gold"])
    fn = sum(1 for _, s in rows if not s["abstain_pred"] and s["abstain_gold"])
    disp_prec = round(tp / (tp + fp), 4) if (tp + fp) else 1.0
    disp_rec = round(tp / (tp + fn), 4) if (tp + fn) else 1.0

    min_viol = sum(1 for c, s in rows if c.unrelated_check is not None and not s["minimal_ok"])

    return {
        "system": system_name if not ablation else f"{system_name} ({ablation})",
        "total": total,
        "correct": correct,
        "accuracy": overall_p,
        "accuracy_ci95": [overall_lo, overall_hi],
        "stale_leaks": stale_leaks,
        "stale_total": len(stale_eligible),
        "stale_leakage_rate": stale_p,
        "stale_ci95": [stale_lo, stale_hi],
        "dispute_precision": disp_prec,
        "dispute_recall": disp_rec,
        "minimal_change_violations": min_viol,
        "p50_ms": p50,
        "p95_ms": p95,
        "by_category": {cat: _cat_ci(cat) for cat in sorted({c.category for c in cases})},
    }
