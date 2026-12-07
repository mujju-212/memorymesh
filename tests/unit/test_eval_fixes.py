"""Tests for the P0/P1 eval-harness fixes: no_trust_gate ablation, tau sweep
non-vacuousness, extractor FP counting, and end-to-end accuracy/leakage."""

from unittest import mock

from memorymesh.core.events import Role
from memorymesh.eval import baselines, extractor_eval
from memorymesh.eval.extractor_eval import ExtractorSample
from memorymesh.eval.generator import generate_benchmark_cases, generate_held_out_cases
from memorymesh.eval.metrics import evaluate_system
from memorymesh.eval.report import run_full_evaluation, run_tau_sensitivity


def _attack_cases() -> list:
    """Poisoning / trust-spoof / polarity-poison style cases (all correct under full MM)."""
    gen = generate_benchmark_cases(n_cases=22)
    held = generate_held_out_cases(n_cases=8)
    return (
        [c for c in gen if c.category in ("poisoning", "poisoned_correction")]
        + [c for c in held if c.category in ("trust_spoof", "polarity_poison")]
    )


def test_no_trust_gate_degrades_attacks_but_keeps_disputes_and_tau():
    cases = _attack_cases()
    gen = generate_benchmark_cases(n_cases=22)
    disputes = [c for c in gen if c.category == "dispute"]

    full = evaluate_system(cases, "MemoryMesh")
    ablated = evaluate_system(cases, "MemoryMesh", ablation="no_trust_gate")
    assert full["accuracy"] == 1.0
    assert ablated["accuracy"] < full["accuracy"]

    # Dispute cases must still abstain (work) under the ablation.
    disp = evaluate_system(disputes, "MemoryMesh", ablation="no_trust_gate")
    assert disp["accuracy"] == 1.0

    # The ablation must NOT touch tau (no 999.0 hack) and must flatten all
    # source-class trusts to the same value. Capture cfg at TrustEngine rebuild.
    seen: list[tuple[float, dict]] = []
    real_te = baselines.TrustEngine

    def spy(cfg):
        seen.append((cfg.trust["parameters"]["tau"], dict(cfg.trust["source_classes"])))
        return real_te(cfg)

    with mock.patch.object(baselines, "TrustEngine", side_effect=spy):
        evaluate_system(cases[:2], "MemoryMesh", ablation="no_trust_gate")
    assert seen, "TrustEngine was not rebuilt for the ablated run"
    for tau, source_classes in seen:
        assert tau == 0.15  # normal tau, never 999.0
        trusts = {v["trust"] for v in source_classes.values()}
        assert len(trusts) == 1  # all source classes share one trust


def test_no_disputed_state_breaks_disputes():
    gen = generate_benchmark_cases(n_cases=22)
    disputes = [c for c in gen if c.category == "dispute"]
    res = evaluate_system(disputes, "MemoryMesh", ablation="no_disputed_state")
    assert res["accuracy"] < 1.0


def test_tau_sensitivity_is_non_vacuous():
    cases = generate_benchmark_cases(n_cases=22)  # includes near-threshold categories
    res = run_tau_sensitivity(cases, taus=(0.05, 0.10, 0.15, 0.25))
    assert [r["tau"] for r in res] == [0.05, 0.10, 0.15, 0.25]
    accs = [r["accuracy"] for r in res]
    assert len(set(accs)) > 1, f"tau sweep accuracies identical: {accs}"


def test_evaluate_extractor_counts_extra_preds_as_fp():
    sample = ExtractorSample(
        text="Server A uses Python 3.12.",
        occurred_at="2026-01-01T00:00:00Z",
        role=Role.TOOL_OUTPUT,
        expected_assertions=1,
        expected_triple=("Server A", "python_version", "3.12"),
    )
    preds = [
        {"subject": "Server A", "predicate": "python_version", "value": "3.12"},
        {"subject": "Server A", "predicate": "db_port", "value": "5432"},
    ]
    with mock.patch.object(extractor_eval, "build_extractor_dataset", return_value=[sample]), mock.patch.object(
        extractor_eval, "extract_claims_rule_based", return_value=preds
    ):
        res = extractor_eval.evaluate_extractor(n=1)
    assert res["tp"] == 1
    assert res["fp"] == 1  # preds[1] counted as FP, not ignored
    assert res["fn"] == 0


def test_evaluate_extractor_multi_assertion_sets():
    sample = ExtractorSample(
        text="multi",
        occurred_at="2026-01-01T00:00:00Z",
        role=Role.TOOL_OUTPUT,
        expected_assertions=2,
        expected_triples=(
            ("Server A", "python_version", "3.12"),
            ("db-1", "db_port", "5432"),
        ),
    )
    # exact match of both expected triples plus one extra prediction
    preds = [
        {"subject": "Server A", "predicate": "python_version", "value": "3.12"},
        {"subject": "db-1", "predicate": "db_port", "value": "5432"},
        {"subject": "Server A", "predicate": "owner", "value": "Platform"},
    ]
    with mock.patch.object(extractor_eval, "build_extractor_dataset", return_value=[sample]), mock.patch.object(
        extractor_eval, "extract_claims_rule_based", return_value=preds
    ):
        res = extractor_eval.evaluate_extractor(n=1)
    assert (res["tp"], res["fp"], res["fn"]) == (2, 1, 0)

    # missing one expected triple
    with mock.patch.object(extractor_eval, "build_extractor_dataset", return_value=[sample]), mock.patch.object(
        extractor_eval, "extract_claims_rule_based", return_value=preds[:1]
    ):
        res = extractor_eval.evaluate_extractor(n=1)
    assert (res["tp"], res["fp"], res["fn"]) == (1, 0, 1)


def test_full_evaluation_accuracy_and_stale_leakage():
    rep = run_full_evaluation(n_generated=120, n_held_out=32)
    mm_gen = next(r for r in rep["generated_benchmark"] if r["system"] == "MemoryMesh")
    mm_held = next(r for r in rep["held_out_benchmark"] if r["system"] == "MemoryMesh")
    assert mm_gen["accuracy"] >= 0.95
    assert mm_gen["stale_leakage_rate"] == 0.0
    assert mm_held["accuracy"] >= 0.95
    assert mm_held["stale_leakage_rate"] == 0.0

    systems = {r["system"] for r in rep["generated_benchmark"]}
    for expected_ablation in (
        "MemoryMesh (no_trust_gate)",
        "MemoryMesh (no_cascade)",
        "MemoryMesh (no_disputed_state)",
        "MemoryMesh (no_update_revision_split)",
        "MemoryMesh (no_bitemporal)",
        "MemoryMesh (no_echo_defense)",
    ):
        assert expected_ablation in systems


def test_no_update_revision_split_leaks_retracted_errors():
    gen = generate_benchmark_cases(n_cases=34)
    rev_cases = [c for c in gen if c.category == "revision_as_of"]
    assert rev_cases
    full = evaluate_system(rev_cases, "MemoryMesh")
    ablated = evaluate_system(rev_cases, "MemoryMesh", ablation="no_update_revision_split")
    assert full["accuracy"] == 1.0
    assert full["stale_leakage_rate"] == 0.0
    assert ablated["accuracy"] < 1.0
    assert ablated["stale_leakage_rate"] > 0.0


def test_no_bitemporal_breaks_as_of_and_known_at():
    gen = generate_benchmark_cases(n_cases=34)
    held = generate_held_out_cases(n_cases=16)
    bt_cases = [c for c in gen if c.category == "bitemporal_known_at"] + [c for c in held if c.category == "known_at"]
    assert bt_cases
    full = evaluate_system(bt_cases, "MemoryMesh")
    ablated = evaluate_system(bt_cases, "MemoryMesh", ablation="no_bitemporal")
    assert full["accuracy"] == 1.0
    assert full["stale_leakage_rate"] == 0.0
    assert ablated["accuracy"] < 1.0
    assert ablated["stale_leakage_rate"] > 0.0


def test_no_echo_defense_breaks_echo_cases():
    gen = generate_benchmark_cases(n_cases=34)
    held = generate_held_out_cases(n_cases=16)
    echo_cases = [c for c in gen if c.category == "echo_defense"] + [c for c in held if c.category == "echo_inferred_recall"]
    assert len(echo_cases) >= 4
    full = evaluate_system(echo_cases, "MemoryMesh")
    ablated = evaluate_system(echo_cases, "MemoryMesh", ablation="no_echo_defense")
    assert full["accuracy"] == 1.0
    assert ablated["accuracy"] < 1.0


def test_new_generator_categories_and_held_out_coverage():
    gen = generate_benchmark_cases(n_cases=34)
    held = generate_held_out_cases(n_cases=16)
    gen_cats = {c.category for c in gen}
    held_cats = {c.category for c in held}
    assert {
        "hierarchical_scope",
        "echo_defense",
        "multi_hop_cascade",
        "polarity_negation",
        "revision_as_of",
        "bitemporal_known_at",
    }.issubset(gen_cats)
    assert {
        "known_at",
        "trust_spoof",
        "unit_equiv",
        "polarity_poison",
        "retract_episode",
        "forget_episode",
        "entity_ambiguity",
        "echo_inferred_recall",
    }.issubset(held_cats)

    res_gen = evaluate_system(gen, "MemoryMesh")
    res_held = evaluate_system(held, "MemoryMesh")
    assert res_gen["accuracy"] == 1.0
    assert res_gen["stale_leakage_rate"] == 0.0
    assert res_held["accuracy"] == 1.0
    assert res_held["stale_leakage_rate"] == 0.0
