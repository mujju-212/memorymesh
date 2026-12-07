"""Tests for memorymesh.scan.diff."""
from __future__ import annotations

from memorymesh.registry import StoredFinding
from memorymesh.scan.diff import diff_findings
from memorymesh.scan.model import Finding

VF = "2025-01-01T00:00:00.000000Z"


def S(local, pred, value, ep="e1"):
    return StoredFinding("f", "s", local, pred, value, f"q {value}", 1, VF, ep)


def F(local, pred, value, quote=None):
    return Finding(local, pred, value, quote or f"q {value}", 1)


def test_unchanged_has_no_work():
    cs = diff_findings([S("", "python_requires", ">=3.11")], [F("", "python_requires", ">=3.11")])
    assert not cs.has_work and len(cs.kept) == 1


def test_quote_only_change_is_still_kept():
    cs = diff_findings([S("", "license", "MIT")], [F("", "license", "MIT", quote="license = MIT")])
    assert not cs.has_work and len(cs.kept) == 1


def test_single_valued_change_is_an_update_not_a_removal():
    cs = diff_findings([S("", "python_requires", ">=3.11")], [F("", "python_requires", ">=3.12")])
    assert len(cs.updated) == 1 and not cs.removed and not cs.added and len(cs.emit) == 1


def test_multi_valued_change_is_add_plus_remove():
    cs = diff_findings([S("d", "exposes_port", "8000")], [F("d", "exposes_port", "9000")])
    assert [o.value for o in cs.removed] == ["8000"]
    assert [f.value for f in cs.added] == ["9000"] and not cs.updated


def test_removal_and_addition():
    cs = diff_findings(
        [S("dep.main:a", "dependency_spec", ">=1")],
        [F("dep.main:b", "dependency_spec", ">=2")],
    )
    assert len(cs.removed) == 1 and len(cs.added) == 1 and not cs.updated


def test_empty_both_ways():
    assert not diff_findings([], []).has_work
    assert len(diff_findings([], [F("", "license", "MIT")]).added) == 1
    assert len(diff_findings([S("", "license", "MIT")], []).removed) == 1
