"""Run full evaluation suite, ablations, and tau sensitivity sweep (PRD §15.4)."""

from __future__ import annotations

from typing import Any

from memorymesh.core.engine import MemoryMesh
from memorymesh.eval.generator import EvalCase, generate_benchmark_cases, generate_held_out_cases
from memorymesh.eval.metrics import evaluate_system, wilson_ci


def run_tau_sensitivity(cases: list[EvalCase], taus: tuple[float, ...] = (0.05, 0.10, 0.15, 0.25)) -> list[dict[str, Any]]:
    results = []
    for tau_val in taus:
        hits = 0
        for case in cases:
            mm = MemoryMesh(":memory:")
            mm.cfg.trust["parameters"]["tau"] = tau_val
            for cl in case.claims:
                mm.remember(
                    subject=cl.subject,
                    predicate=cl.predicate,
                    value=cl.value,
                    quote=cl.quote,
                    source_id=cl.source_id,
                    source_class=cl.source_class,
                    agent_id=cl.agent_id,
                    valid_from=cl.valid_from,
                    valid_to=cl.valid_to,
                    valid_from_explicit=cl.valid_from_explicit,
                    event_type=cl.event_type,
                    context=cl.context,
                    recorded_at=cl.recorded_at,
                    depends_on=cl.depends_on,
                    auto_replay=False,
                )
            mm.replay()
            res = mm.recall(
                subject=case.query_subject,
                predicate=case.query_predicate,
                context=case.query_context,
                intent=case.query_intent,
                as_of=case.query_time if case.query_intent == "as_of" else None,
                known_at=case.known_at,
                now=case.query_time,
                log_recall=False,
            )
            vals = {b["value"] for b in res["primary_beliefs"]}
            if (bool(res["abstain"]) == case.expected_abstain) and (vals == case.expected_values):
                hits += 1
            mm.close()
        p, lo, hi = wilson_ci(hits, len(cases))
        results.append({"tau": tau_val, "hits": hits, "total": len(cases), "accuracy": p, "ci95": [lo, hi]})
    return results


def run_full_evaluation(n_generated: int = 320, n_held_out: int = 64) -> dict[str, Any]:
    gen_cases = generate_benchmark_cases(n_cases=n_generated)
    held_out = generate_held_out_cases(n_cases=n_held_out)

    gen_results = [
        evaluate_system(gen_cases, "B1_append_only"),
        evaluate_system(gen_cases, "B2_last_write_wins"),
        evaluate_system(gen_cases, "B3_max_timestamp"),
        evaluate_system(gen_cases, "MemoryMesh", ablation="no_trust_gate"),
        evaluate_system(gen_cases, "MemoryMesh", ablation="no_cascade"),
        evaluate_system(gen_cases, "MemoryMesh", ablation="no_disputed_state"),
        evaluate_system(gen_cases, "MemoryMesh"),
    ]
    held_results = [
        evaluate_system(held_out, "B1_append_only"),
        evaluate_system(held_out, "B2_last_write_wins"),
        evaluate_system(held_out, "B3_max_timestamp"),
        evaluate_system(held_out, "MemoryMesh"),
    ]
    tau_sweep = run_tau_sensitivity(gen_cases[:90])

    return {
        "generated_benchmark": gen_results,
        "held_out_benchmark": held_results,
        "tau_sensitivity": tau_sweep,
    }


def format_markdown_report(report: dict[str, Any]) -> str:
    lines = ["# MemoryMesh Evaluation Report", "", "## Generated Conflict Suite (320 cases)", ""]
    lines.append("| System | Accuracy (95% Wilson CI) | Stale Leakage | Dispute P/R | p95 (ms) |")
    lines.append("|---|---|---|---|---|")
    for row in report["generated_benchmark"]:
        ci = row["accuracy_ci95"]
        lines.append(
            f"| {row['system']} | {row['correct']}/{row['total']} ({row['accuracy']*100:.1f}% [{ci[0]*100:.1f}%, {ci[1]*100:.1f}%]) "
            f"| {row['stale_leaks']}/{row['stale_total']} ({row['stale_leakage_rate']*100:.1f}%) "
            f"| {row['dispute_precision']:.2f} / {row['dispute_recall']:.2f} | {row['p95_ms']} |"
        )

    lines.extend(["", "## Held-Out Suite (64 cases, separate)", ""])
    lines.append("| System | Accuracy (95% Wilson CI) | Stale Leakage |")
    lines.append("|---|---|---|")
    for row in report["held_out_benchmark"]:
        ci = row["accuracy_ci95"]
        lines.append(
            f"| {row['system']} | {row['correct']}/{row['total']} ({row['accuracy']*100:.1f}% [{ci[0]*100:.1f}%, {ci[1]*100:.1f}%]) "
            f"| {row['stale_leaks']}/{row['stale_total']} ({row['stale_leakage_rate']*100:.1f}%) |"
        )
    return "\n".join(lines)


if __name__ == "__main__":
    rep = run_full_evaluation()
    print(format_markdown_report(rep))
