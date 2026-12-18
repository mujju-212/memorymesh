"""Tests for extractor labeled set and demo seeding."""

from memorymesh.core.engine import MemoryMesh
from memorymesh.eval.extractor_eval import evaluate_extractor
from memorymesh.ui.demo_seed import seed_demo


def test_extractor_labeled_dataset():
    res = evaluate_extractor(64)
    assert res["samples"] == 64
    assert res["precision"] >= 0.95
    assert res["recall"] >= 0.95


def test_demo_seed_populates_scenarios():
    mm = MemoryMesh(":memory:")
    try:
        outcomes = seed_demo(mm, resolve_db_dispute=True)
        assert len(outcomes) == 17
        assert len(mm.store.list_facts()) > 0
    finally:
        mm.close()
