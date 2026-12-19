"""Unit tests for P6 polish pass and zero-config global UX:
- _refresh_summary() in remember_note() reuses open MemoryMesh via write_summary_file (0 calls to write_summary_for_db).
- remember_note() mode="extracted" reports saved/failed/errors accurately when inner remember fails.
- hybrid_search() filters expired context["expires_at"] facts directly; build_context() avoids N+1 get_fact() loop.
- retract_episode() and forget_episode() prune retracted/tombstoned facts from ws_claim_vec.
- get_context() in an uninitialized dir with global workspace returns global notes + init_project hint.
- cli_doctor._resolve_db_candidate() respects MEMORYMESH_HOME via global_home_dir().
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

import memorymesh.context.summary as summary_mod
import memorymesh.mcp_server.server as server_mod
import memorymesh.mcp_server.workspace_tools as ws_tools_mod
from memorymesh.cli_doctor import _resolve_db_candidate
from memorymesh.context.builder import build_context
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.locate import locate
from memorymesh.search.hybrid import VectorIndex, hybrid_search
from memorymesh.workspace import ensure_global_workspace, init_workspace


def _get_tool(mcp, name: str):
    return mcp._tool_manager._tools[name].fn


def test_remember_note_refresh_summary_reuses_open_mesh(tmp_path: Path) -> None:
    init_workspace(tmp_path, workspace_id="ws-p6-sum", exist_ok=True)
    mm_dir = tmp_path / ".memorymesh"
    db_path = mm_dir / "memory.db"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        mcp, srv_mm = server_mod.create_mcp_server(db_path=str(db_path))
        try:
            remember_note = _get_tool(mcp, "remember_note")
            seen_meshes: list[Any] = []
            for_db_calls: list[Any] = []

            orig_write_summary_file = summary_mod.write_summary_file

            def spy_write_summary_file(mesh, project_root, project_id=None, *, create_dir=False):
                seen_meshes.append((mesh, Path(project_root), create_dir))
                return orig_write_summary_file(mesh, project_root, project_id=project_id, create_dir=create_dir)

            def spy_write_summary_for_db(*args, **kwargs):
                for_db_calls.append((args, kwargs))
                return None

            with (
                patch("memorymesh.context.summary.write_summary_file", side_effect=spy_write_summary_file),
                patch("memorymesh.context.summary.write_summary_for_db", side_effect=spy_write_summary_for_db),
            ):
                res = remember_note(note="We always use strict mypy checks in CI.", path=str(tmp_path))

            assert res["saved"] >= 1
            assert len(for_db_calls) == 0, "write_summary_for_db must not be called while smm is open"
            assert len(seen_meshes) >= 1
            assert seen_meshes[0][1].resolve() == tmp_path.resolve()
            assert seen_meshes[0][2] is False
            assert (mm_dir / "SUMMARY.md").is_file()
        finally:
            srv_mm.close()
    finally:
        mm.close()


def test_remember_note_extracted_reports_saved_and_failed_counts(tmp_path: Path) -> None:
    db_path = tmp_path / "extracted_err.db"
    mcp, srv_mm = server_mod.create_mcp_server(db_path=str(db_path))
    try:
        remember_note = _get_tool(mcp, "remember_note")

        fake_extracted = [
            {"subject": "service:api", "predicate": "database", "value": "PostgreSQL", "event_type": "STATE"},
        ]
        with (
            patch("memorymesh.capture.rule_extractor.extract_claims_rule_based", return_value=fake_extracted),
            patch("memorymesh.mcp_server.server.MemoryMesh.remember", side_effect=RuntimeError("boom")),
            patch("memorymesh.context.summary.write_summary_file") as spy_summary,
        ):
            res = remember_note(note="api database is PostgreSQL")

        assert res["mode"] == "extracted"
        assert res["saved"] == 0
        assert res["failed"] == 1
        assert len(res["errors"]) == 1
        assert spy_summary.call_count == 0
    finally:
        srv_mm.close()


def test_hybrid_search_filters_expired_and_build_context_no_n_plus_1(tmp_path: Path) -> None:
    db_path = tmp_path / "hybrid_ttl.db"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        r_exp = mm.remember(
            subject="service:auth",
            predicate="token_note",
            value="expired_token_policy_alpha",
            quote="Temporary token policy expired",
            source_class=SourceClass.AUTHORITATIVE_USER,
            context={"expires_at": "2020-01-01T00:00:00Z"},
        )
        r_live = mm.remember(
            subject="service:auth",
            predicate="signing_note",
            value="active_token_policy_beta",
            quote="Active token policy live",
            source_class=SourceClass.AUTHORITATIVE_USER,
            context={"expires_at": "2099-01-01T00:00:00Z"},
        )
        vi = VectorIndex(str(db_path))
        mm.sync_vectors()
        hits = hybrid_search(mm, vi, "token policy", limit=10)
        hit_ids = {h["fact_id"] for h in hits}
        assert r_exp["claim_id"] not in hit_ids
        assert r_live["claim_id"] in hit_ids
    finally:
        mm.close()

    # Ensure build_context does not perform per-fact store.get_fact() TTL loop
    init_workspace(tmp_path, workspace_id="ws-p6", exist_ok=True)
    ws_db = tmp_path / ".memorymesh" / "memory.db"
    wmm = MemoryMesh(db_path=str(ws_db))
    try:
        wmm.remember(
            subject="project:demo",
            predicate="decision",
            value="use redis cache",
            quote="use redis cache",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        get_fact_calls = 0
        orig_get_fact = wmm.store.get_fact

        def counting_get_fact(fid: str):
            nonlocal get_fact_calls
            get_fact_calls += 1
            return orig_get_fact(fid)

        from memorymesh.registry import Project, ProjectRegistry

        ProjectRegistry(ws_db).register(Project(project_id="demo", rel_path=".", name="demo"))
        loc = locate(path=str(tmp_path), project_id="demo")
        with patch.object(wmm.store, "get_fact", side_effect=counting_get_fact):
            ctx = build_context(loc, query=None, budget_tokens=1000, scope="project", mesh=wmm)
        assert "redis cache" in ctx.text
        assert get_fact_calls == 0
    finally:
        wmm.close()


def _vec_fact_ids(db_path: Path) -> set[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        tables = {
            r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if "ws_claim_vec" not in tables:
            return set()
        return {r[0] for r in conn.execute("SELECT fact_id FROM ws_claim_vec").fetchall()}
    finally:
        conn.close()


def test_retract_episode_and_forget_episode_prune_vectors(tmp_path: Path) -> None:
    db_path = tmp_path / "vec_prune.db"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        ep1 = mm.add_episode(
            raw_text="service api uses GraphQL",
            source_id="alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        r1 = mm.remember(
            subject="service:api",
            predicate="protocol",
            value="GraphQL",
            quote="service api uses GraphQL",
            episode_id=ep1,
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        ep2 = mm.add_episode(
            raw_text="service billing uses Stripe",
            source_id="alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        r2 = mm.remember(
            subject="service:billing",
            predicate="provider",
            value="Stripe",
            quote="service billing uses Stripe",
            episode_id=ep2,
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        mm.sync_vectors()
        before = _vec_fact_ids(db_path)
        assert r1["claim_id"] in before
        assert r2["claim_id"] in before

        mm.retract_episode(ep1, reason="superseded")
        after_retract = _vec_fact_ids(db_path)
        assert r1["claim_id"] not in after_retract
        assert r2["claim_id"] in after_retract

        mm.forget_episode(ep2, reason="privacy removal")
        after_forget = _vec_fact_ids(db_path)
        assert r2["claim_id"] not in after_forget
    finally:
        mm.close()


def test_get_context_uninitialized_dir_returns_global_notes_and_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    fake_mm_home = fake_home / ".memorymesh"
    uninit_dir = tmp_path / "random_repo"
    uninit_dir.mkdir(parents=True)

    monkeypatch.setenv("MEMORYMESH_HOME", str(fake_mm_home))
    ws = ensure_global_workspace()
    global_db = fake_mm_home / "memory.db"
    mm = MemoryMesh(db_path=str(global_db))
    try:
        mm.remember(
            subject=f"workspace:{ws.workspace_id}",
            predicate="editor_pref",
            value="prefer pytest over unittest",
            quote="prefer pytest over unittest",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
    finally:
        mm.close()

    class _FakeMCP:
        def __init__(self):
            self.tools = {}

        def tool(self, *args, **kwargs):
            def _dec(fn):
                self.tools[fn.__name__] = fn
                return fn
            return _dec

    fake_mcp = _FakeMCP()
    ws_tools_mod.register_workspace_tools(fake_mcp)
    out = fake_mcp.tools["get_context"](path=str(uninit_dir))

    assert "prefer pytest over unittest" in out
    assert "not initialized as a project yet" in out
    assert "init_project(path=<project dir>, create_workspace=true)" in out


def test_cli_doctor_respects_memorymesh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom_home = tmp_path / "custom_mm_home"
    custom_home.mkdir(parents=True)
    custom_db = custom_home / "memory.db"
    custom_db.write_bytes(b"")

    uninit_dir = tmp_path / "empty_dir"
    uninit_dir.mkdir(parents=True)

    monkeypatch.delenv("MEMORYMESH_DB", raising=False)
    monkeypatch.setenv("MEMORYMESH_HOME", str(custom_home))

    found_path, source = _resolve_db_candidate(uninit_dir, db_override=None)
    assert source == "global"
    assert found_path == custom_db
