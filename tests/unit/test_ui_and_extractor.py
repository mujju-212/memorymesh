"""Tests for extractor labeled set, demo seeding, and UI helper functions."""

import json
import sqlite3
from pathlib import Path

import pytest

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, SourceClass
from memorymesh.eval.extractor_eval import evaluate_extractor
from memorymesh.ui import app as ui_app
from memorymesh.ui.app import (
    _close_cached_engine,
    _compute_agent_stats,
    _flatten_eval_rows,
    _get_engine,
    _parse_json_dict,
    _query_timeline_facts,
    _remove_db_files,
    _render_graph,
    _render_timeline,
    _reset_engine,
)
from memorymesh.ui.demo_seed import seed_demo


def test_extractor_labeled_dataset():
    res = evaluate_extractor(64)
    assert res["samples"] == 64
    assert res["precision"] >= 0.95
    assert res["recall"] >= 0.95


def test_demo_seed_and_graph_render():
    mm = MemoryMesh(":memory:")
    outcomes = seed_demo(mm, resolve_db_dispute=True)
    assert len(outcomes) == 17
    fig = _render_graph(mm)
    assert len(fig.data) > 0
    assert len(fig.layout.annotations) > 0  # directional arrow markers
    mm.close()


def test_ui_get_engine_caching_and_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake_state: dict = {}
    monkeypatch.setattr(ui_app.st, "session_state", fake_state)

    e1 = _get_engine(":memory:")
    e1.remember(
        subject="Server A",
        predicate="owner",
        value="Platform",
        quote="Server A owned by Platform",
        valid_from="2026-01-01T00:00:00Z",
    )
    e2 = _get_engine(":memory:")
    assert e1 is e2
    assert len(e2.store.list_facts()) == 1

    db_file = tmp_path / "ui_cache.db"
    e3 = _get_engine(str(db_file))
    assert e3 is not e1
    with pytest.raises(sqlite3.ProgrammingError):
        e1.store.list_facts()

    e3.remember(
        subject="Server A",
        predicate="owner",
        value="Core",
        quote="Server A owned by Core",
        valid_from="2026-01-01T00:00:00Z",
    )
    assert len(e3.store.list_facts()) == 1

    e4 = _reset_engine(str(db_file), delete_file=True)
    assert e4 is not e3
    assert len(e4.store.list_facts()) == 0

    # Verify _remove_db_files removes DB + WAL/SHM sidecars once closed
    _close_cached_engine()
    _remove_db_files(str(db_file))
    assert not db_file.exists()
    assert not (tmp_path / "ui_cache.db-wal").exists()
    assert not (tmp_path / "ui_cache.db-shm").exists()


def test_ui_timeline_alias_known_at_and_rendering():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A uses 3.10",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-01-01T00:00:00Z",
            recorded_at="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="owner",
            value="TempOwner",
            quote="Zero-width owner",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-02-01T00:00:00Z",
            valid_to="2026-02-01T00:00:00Z",
            recorded_at="2026-02-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A migrated to 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            context={"env": "prod"},
            valid_from="2026-06-01T00:00:00Z",
            recorded_at="2026-06-15T00:00:00Z",
            event_type=EventType.UPDATE,
        )

        # Alias "server-a" resolves to "Server A"; known_at excludes Jun 15 update
        facts_kn = _query_timeline_facts(
            mm,
            subject="server-a",
            context={"env": "prod"},
            known_at="2026-06-05T00:00:00Z",
        )
        assert {f["value"] for f in facts_kn} == {"3.10", "TempOwner"}

        facts_all = _query_timeline_facts(mm, subject="server-a", context={"env": "prod"})
        assert {f["value"] for f in facts_all} == {"3.10", "TempOwner", "3.12"}

        fig = _render_timeline(facts_all, as_of="2026-06-01T00:00:00Z")
        assert len(fig.layout.shapes) == 1  # as_of vline
        shown_legends = [tr.name for tr in fig.data if tr.showlegend]
        assert len(shown_legends) == len(set(shown_legends))  # deduplicated legend
        assert any(tr.mode == "markers" for tr in fig.data)  # zero-width interval marker
    finally:
        mm.close()


def test_ui_invalid_json_and_iso_error_handling():
    assert _parse_json_dict("") == {}
    assert _parse_json_dict('{"env": "prod"}') == {"env": "prod"}
    with pytest.raises(json.JSONDecodeError):
        _parse_json_dict("{bad json")
    with pytest.raises(ValueError):
        _parse_json_dict("[1, 2]")

    mm = MemoryMesh(":memory:")
    try:
        with pytest.raises(ValueError):
            _query_timeline_facts(mm, subject="Server A", known_at="not-an-iso-date")
        with pytest.raises(ValueError):
            _render_timeline([], as_of="not-an-iso-date")
    finally:
        mm.close()


def test_ui_agent_stats_and_flatten_eval_rows():
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A uses 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="2.7",
            quote="rumor 2.7",
            source_id="slack-anon",
            source_class=SourceClass.UNVERIFIED_CHAT,
            agent_id="claude-code@laptop",
            valid_from="2026-02-01T00:00:00Z",
        )
        stats = {r["agent_id"]: r for r in _compute_agent_stats(mm)}
        assert stats["ci-bot@prod"]["claims"] == 1
        assert stats["ci-bot@prod"]["rejected"] == 0
        assert stats["claude-code@laptop"]["claims"] == 1
        assert stats["claude-code@laptop"]["rejected"] == 1
    finally:
        mm.close()

    sample_rows = [
        {
            "system": "MemoryMesh",
            "total": 10,
            "correct": 10,
            "accuracy": 1.0,
            "accuracy_ci95": [0.72, 1.0],
            "stale_ci95": [0.0, 0.28],
            "by_category": {
                "update": {"hits": 5, "total": 5, "rate": 1.0, "ci95": [0.56, 1.0]},
                "scope": {"hits": 5, "total": 5, "rate": 1.0, "ci95": [0.56, 1.0]},
            },
        }
    ]
    summary, cats = _flatten_eval_rows(sample_rows)
    assert "by_category" not in summary[0]
    assert len(cats) == 2
    assert {c["category"] for c in cats} == {"update", "scope"}
