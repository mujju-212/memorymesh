"""Bi-temporal retrieval: as_of / known_at / history / diff + footgun fix."""

from __future__ import annotations

import pytest


@pytest.fixture
def bitemporal(mm):
    mm.remember(subject="CampusConnect", predicate="framework", value="Flask",
                quote="Flask", source_id="jan", source_class="DOCUMENT", agent_id="admin@local",
                valid_from="2026-01-01T00:00:00Z", recorded_at="2026-01-01T00:00:00Z")
    mm.remember(subject="CampusConnect", predicate="framework", value="FastAPI",
                quote="FastAPI", source_id="mar", source_class="DOCUMENT", agent_id="admin@local",
                valid_from="2026-03-01T00:00:00Z", recorded_at="2026-03-01T00:00:00Z")
    return mm


def test_as_of_with_explicit_intent(bitemporal):
    rec = bitemporal.recall(subject="CampusConnect", predicate="framework",
                            intent="as_of", as_of="2026-02-01T00:00:00Z")
    assert [b["value"] for b in rec["primary_beliefs"]] == ["Flask"]


def test_as_of_without_intent_infers_as_of(bitemporal):
    """Regression: as_of alone must not be silently ignored (footgun fix)."""
    rec = bitemporal.recall(subject="CampusConnect", predicate="framework",
                            as_of="2026-02-01T00:00:00Z")
    assert [b["value"] for b in rec["primary_beliefs"]] == ["Flask"]
    assert any("inferred" in n for n in rec["notes"])


def test_current_unaffected(bitemporal):
    rec = bitemporal.recall(subject="CampusConnect", predicate="framework")
    assert [b["value"] for b in rec["primary_beliefs"]] == ["FastAPI"]


def test_known_at_transaction_time(bitemporal):
    rec = bitemporal.recall(subject="CampusConnect", predicate="framework",
                            known_at="2026-02-01T00:00:00Z")
    assert [b["value"] for b in rec["primary_beliefs"]] == ["Flask"]


def test_history_and_diff(bitemporal):
    hist = bitemporal.history(subject="CampusConnect", predicate="framework")
    assert len(hist["primary_beliefs"]) == 2
    d = bitemporal.diff(from_time="2026-01-01T00:00:00Z", to_time="2026-12-31T00:00:00Z")
    assert isinstance(d, dict) and "added" in d
