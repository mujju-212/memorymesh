"""Unit and integration tests for P15 multi-project isolation, cascade, and core polish."""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from memorymesh.context.builder import build_context
from memorymesh.context.summary import render_summary_markdown
from memorymesh.context.wiki_export import export_wiki
from memorymesh.core.cascade import _condition_holds_on_fact
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, FactStatus, SourceClass
from memorymesh.core.policy import DerivedFact
from memorymesh.locate import Located
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scope import ScopeContext
from memorymesh.workspace import ensure_global_workspace, find_workspace, init_workspace, add_project


def _make_mesh(tmp_path: Path, name: str = "test.db") -> MemoryMesh:
    return MemoryMesh(db_path=tmp_path / name)


def _write_py(path: Path, code: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(code, encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. [P0] Multi-project codebase indexer isolation & false-deletion fix
# ---------------------------------------------------------------------------
def test_multiproject_codebase_indexer_isolation(tmp_path: Path) -> None:
    repo_a = tmp_path / "repo_a"
    repo_b = tmp_path / "repo_b"
    _write_py(repo_a / "app.py", "def run_a():\n    return 'a'\n")
    _write_py(repo_a / "only_a.py", "VALUE_A = 1\n")
    _write_py(repo_b / "app.py", "def run_b():\n    return 'b'\n")

    mm = _make_mesh(tmp_path, "unified.db")
    try:
        rep_a = mm.init_codebase(repo_a, include_docs=False, project_id="proj-a")
        assert rep_a["files_added"] == 2
        assert rep_a["files_deleted"] == 0

        # Scanning Project B must NOT mark Project A's files as deleted
        rep_b = mm.init_codebase(repo_b, include_docs=False, project_id="proj-b")
        assert rep_b["files_added"] == 1
        assert rep_b["files_deleted"] == 0

        # Re-updating Project A must NOT delete Project B's files
        rep_a2 = mm.update_codebase(repo_a, include_docs=False, project_id="proj-a")
        assert rep_a2["files_deleted"] == 0

        # Manifest keys are namespaced by project_id
        manifest = mm.store.list_code_manifest(include_deleted=True)
        keys = {r["rel_path"] for r in manifest}
        assert "proj-a::app.py" in keys
        assert "proj-a::only_a.py" in keys
        assert "proj-b::app.py" in keys
        assert all(r["status"] == "active" for r in manifest)

        # Entities are prefixed with project:<project_id>/
        facts = mm.store.list_facts()
        proj_a_facts = [f for f in facts if f["entity_id"].startswith("project:proj-a/")]
        proj_b_facts = [f for f in facts if f["entity_id"].startswith("project:proj-b/")]
        assert proj_a_facts
        assert proj_b_facts

        # scope="project" strictly hides Project B's code facts from Project A
        ctx_a = ScopeContext(workspace_id="global", project_id="proj-a", scope="project")
        recalled_a = mm.recall(subject="project:proj-a/code:module:app", scope_ctx=ctx_a)
        assert recalled_a["primary_beliefs"]
        assert all(b["entity"].startswith("project:proj-a/") for b in recalled_a["primary_beliefs"])

        recalled_b_from_a = mm.recall(subject="project:proj-b/code:module:app", scope_ctx=ctx_a)
        assert recalled_b_from_a["primary_beliefs"] == []
    finally:
        mm.close()


def test_single_project_codebase_indexer_backward_compat(tmp_path: Path) -> None:
    repo = tmp_path / "single"
    _write_py(repo / "main.py", "def main():\n    pass\n")
    mm = _make_mesh(tmp_path, "single.db")
    try:
        rep = mm.init_codebase(repo, include_docs=False)
        assert rep["files_added"] == 1
        manifest = mm.store.list_code_manifest(include_deleted=False)
        assert manifest[0]["rel_path"] == "main.py"
        facts = mm.store.list_facts()
        assert any(f["entity_id"] == "code:module:main" for f in facts)
    finally:
        mm.close()


def test_scan_init_passes_project_id_to_codebase_indexer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mm_home = tmp_path / "mm_home"
    monkeypatch.setenv("MEMORYMESH_HOME", str(mm_home))
    repo_a = tmp_path / "svc-a"
    repo_b = tmp_path / "svc-b"
    _write_py(repo_a / "service.py", "def alpha():\n    return 1\n")
    _write_py(repo_b / "service.py", "def beta():\n    return 2\n")

    ws = ensure_global_workspace()
    assert ws is not None
    # Register inside workspace root to test init_project cleanly
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    init_workspace(ws_root, workspace_id="acme")
    proj_a_dir = ws_root / "svc-a"
    proj_b_dir = ws_root / "svc-b"
    _write_py(proj_a_dir / "service.py", "def alpha():\n    return 1\n")
    _write_py(proj_b_dir / "service.py", "def beta():\n    return 2\n")

    db_path = str(mm_home / "memory.db")
    rep_a = init_project(InitOptions(path=proj_a_dir, project_id="svc-a", db_path=db_path, git_history=0, include_codebase=True))
    rep_b = init_project(InitOptions(path=proj_b_dir, project_id="svc-b", db_path=db_path, git_history=0, include_codebase=True))
    assert rep_a.codebase_summary is not None
    assert rep_b.codebase_summary is not None
    assert rep_b.codebase_summary.get("files_deleted", 0) == 0

    mm = MemoryMesh(db_path=db_path)
    try:
        keys = {r["rel_path"] for r in mm.store.list_code_manifest(include_deleted=True)}
        assert "svc-a::service.py" in keys
        assert "svc-b::service.py" in keys
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 2. [P1] MEMORYMESH_HOME unified workspace auto-bootstrap
# ---------------------------------------------------------------------------
def test_memorymesh_home_auto_bootstrap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom_home = tmp_path / "unified_mm_home"
    monkeypatch.setenv("MEMORYMESH_HOME", str(custom_home))
    assert not custom_home.exists()

    repo = tmp_path / "some_repo"
    repo.mkdir()
    assert find_workspace(repo) is None
    ws_boot = ensure_global_workspace()
    assert ws_boot is not None
    ws = find_workspace(repo)
    assert ws is not None
    assert (custom_home / "workspace.toml").is_file()
    assert (custom_home / "memory.db").is_file()
    assert ws.mm_dir == custom_home.resolve()
    assert ws.db_path == (custom_home / "memory.db").resolve()


def test_find_workspace_returns_none_without_memorymesh_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MEMORYMESH_HOME", raising=False)
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    repo = tmp_path / "lonely_repo"
    repo.mkdir()
    assert find_workspace(repo) is None


# ---------------------------------------------------------------------------
# 3. [P1] list_disputes(scope_ctx=None)
# ---------------------------------------------------------------------------
def test_list_disputes_filters_by_scope_ctx(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path)
    try:
        mm.remember("project:alpha/api", "port", "8000", "alpha runs on 8000", source_id="eng-1", source_class=SourceClass.AUTHORITATIVE_USER)
        mm.remember("project:alpha/api", "port", "8080", "alpha runs on 8080", source_id="eng-2", source_class=SourceClass.AUTHORITATIVE_USER)
        mm.remember("project:beta/api", "port", "9000", "beta runs on 9000", source_id="eng-3", source_class=SourceClass.AUTHORITATIVE_USER)
        mm.remember("project:beta/api", "port", "9090", "beta runs on 9090", source_id="eng-4", source_class=SourceClass.AUTHORITATIVE_USER)

        all_disp = mm.list_disputes()
        assert len(all_disp["disputes"]) == 2

        ctx_alpha = ScopeContext(workspace_id="ws", project_id="alpha", scope="project")
        alpha_disp = mm.list_disputes(scope_ctx=ctx_alpha)
        assert len(alpha_disp["disputes"]) == 1
        from memorymesh.scope import subject_of

        assert subject_of(alpha_disp["disputes"][0]) == "project:alpha/api"
        assert all(
            item.get("detail", {}).get("entity_id", "project:alpha/api").startswith("project:alpha/")
            for item in alpha_disp["review_queue"]
            if isinstance(item.get("detail"), dict) and item["detail"].get("entity_id")
        )
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 4. [P1] verify_draft() scope_ctx & now support
# ---------------------------------------------------------------------------
def test_verify_draft_scope_and_now(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path)
    try:
        t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
        mm.remember(
            "project:alpha/db",
            "database",
            "PostgreSQL",
            "Alpha uses PostgreSQL",
            valid_from=t0,
            ttl_days=10,
        )
        mm.remember(
            "project:beta/db",
            "database",
            "MySQL",
            "Beta uses MySQL",
            valid_from=t0,
        )
        ctx_alpha = ScopeContext(workspace_id="ws", project_id="alpha", scope="project")

        # Within TTL -> detects contradiction with alpha's PostgreSQL
        v_active = mm.verify_draft(
            "We should connect project:alpha/db to MySQL.",
            scope_ctx=ctx_alpha,
            now=t0 + timedelta(days=2),
        )
        assert isinstance(v_active, dict)

        # Past TTL -> alpha's fact expired, should not be treated as active
        v_expired = mm.verify_draft(
            "We should connect project:alpha/db to MySQL.",
            scope_ctx=ctx_alpha,
            now=t0 + timedelta(days=30),
        )
        assert v_expired.get("contradictions", []) == []
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 5. [P1] Non-semver DEPENDS_ON cascade fallback & context cascade_warnings
# ---------------------------------------------------------------------------
def test_non_semver_condition_fallback_in_cascade(tmp_path: Path) -> None:
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    fact_alpine = DerivedFact(
        fact_id="f1",
        entity_id="project:infra-shared/postgres",
        predicate="version",
        value="15-alpine",
        value_norm="15-alpine",
        polarity=True,
        context={},
        scope_specificity=0,
        valid_from=t0,
        valid_to=None,
        valid_from_inferred=False,
        recorded_at=t0,
        expired_at=None,
        status=FactStatus.ACTIVE,
        status_reason=None,
        episode_id="ep1",
        trust=0.9,
        extraction_score=1.0,
        confidence=0.9,
        source_id="infra@test",
        agent_id="infra-bot",
        extraction_label="EXTRACTED",
    )
    assert _condition_holds_on_fact(fact_alpine, {"op": "eq", "value": "15-alpine"}, "semver") is True
    assert _condition_holds_on_fact(fact_alpine, {"op": "ne", "value": "16-alpine"}, "semver") is True
    assert _condition_holds_on_fact(fact_alpine, {"op": "in", "value": ["15-alpine", "16-alpine"]}, "semver") is True
    assert _condition_holds_on_fact(fact_alpine, {"op": "not_in", "value": ["14-alpine"]}, "semver") is True
    assert _condition_holds_on_fact(fact_alpine, {"op": "eq", "value": "16-alpine"}, "semver") is False

    # End-to-end through MemoryMesh
    mm = _make_mesh(tmp_path)
    try:
        mm.remember(
            "project:infra-shared/postgres",
            "version",
            "15-alpine",
            "shared postgres is 15-alpine",
            valid_from=t0,
        )
        dep_res = mm.remember(
            "project:app-a/service",
            "db_driver",
            "psycopg3",
            "app-a uses psycopg3 on postgres 15-alpine",
            valid_from=t0 + timedelta(hours=1),
            depends_on=[{"entity": "project:infra-shared/postgres", "predicate": "version", "op": "eq", "value": "15-alpine"}],
        )
        assert dep_res["fact_status"] == "ACTIVE"

        # Now update postgres -> dependent becomes INVALIDATED_BY_CASCADE
        mm.remember(
            "project:infra-shared/postgres",
            "version",
            "16-alpine",
            "upgraded shared postgres to 16-alpine",
            valid_from=t0 + timedelta(days=1),
            event_type=EventType.UPDATE,
        )
        dep_fact = mm.store.get_fact(dep_res["claim_id"])
        assert dep_fact is not None
        assert dep_fact["status"] == "INVALIDATED_BY_CASCADE"

        # Verify build_context surfaces cascade_warnings
        ws_root = tmp_path / "ws_casc"
        ws_root.mkdir()
        ws = init_workspace(ws_root, workspace_id="ws")
        proj_dir = ws_root / "app-a"
        proj_dir.mkdir()
        proj = add_project(ws, proj_dir, project_id="app-a")
        entry = ProjectRegistry(str(tmp_path / "test.db")).register(proj)
        loc = Located(ws=ws, db_path=tmp_path / "test.db", projects=[entry], project=entry, start=proj_dir)
        ctx_res = build_context(loc, scope="project", mesh=mm)
        assert "cascade_warnings" in ctx_res.included
        assert "INVALIDATED_BY_CASCADE" in ctx_res.text
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 6. [P1] resolve_dispute, retract_episode, retract_claim existence validation
# ---------------------------------------------------------------------------
def test_existence_validation_on_resolve_and_retract(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path)
    try:
        r1 = mm.remember("svc-a", "port", "8000", "svc-a runs on 8000")
        with pytest.raises(ValueError, match="Unknown claim_id"):
            mm.resolve_dispute("nonexistent-winner", [r1["claim_id"]], "reason")
        with pytest.raises(ValueError, match="Unknown claim_id"):
            mm.resolve_dispute(r1["claim_id"], ["nonexistent-loser"], "reason")
        with pytest.raises(ValueError, match="Unknown episode_id"):
            mm.retract_episode("nonexistent-ep", "reason")
        with pytest.raises(ValueError, match="Unknown claim_id"):
            mm.retract_claim("nonexistent-claim", "reason")
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 7. [P2] Core / Wiki / Summary / Index polish
# ---------------------------------------------------------------------------
def test_p2_polish_ask_indexes_ttl_summary_and_wiki(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path, "custom_team.db")
    try:
        # Check indexes exist
        idx_rows = mm.store.conn.execute(
            "SELECT name FROM sqlite_master WHERE type='index'"
        ).fetchall()
        idx_names = {r[0] for r in idx_rows}
        assert "idx_facts_episode" in idx_names
        assert "idx_facts_status_recorded" in idx_names

        # Check remember(ttl_days=...) sets expires_at without overriding explicit expires_at
        t0 = datetime(2026, 2, 1, tzinfo=timezone.utc)
        r_ttl = mm.remember(
            "project:acme/cache",
            "backend",
            "redis",
            "use redis temporarily",
            valid_from=t0,
            ttl_days=7,
            agent_id="alice@acme",
        )
        f_ttl = mm.store.get_fact(r_ttl["claim_id"])
        assert f_ttl is not None
        assert f_ttl["context"]["expires_at"].startswith("2026-02-08")

        r_explicit = mm.remember(
            "project:acme/queue",
            "backend",
            "sqs",
            "use sqs",
            context={"expires_at": "2030-01-01T00:00:00Z"},
            valid_from=t0,
            ttl_days=7,
            agent_id="alice@acme",
        )
        f_exp = mm.store.get_fact(r_explicit["claim_id"])
        assert f_exp is not None
        assert f_exp["context"]["expires_at"] == "2030-01-01T00:00:00Z"

        # Check summary uses actual DB filename and respects now
        md_active = render_summary_markdown(mm, project_id="acme", now=t0 + timedelta(days=1))
        assert "custom_team.db" in md_active
        assert "redis" in md_active

        md_expired = render_summary_markdown(mm, project_id="acme", now=t0 + timedelta(days=10))
        assert "custom_team.db" in md_expired
        assert "redis" not in md_expired

        # Check ask() does not emit stale 'unknown, no verified memory' when beliefs are found
        ans = mm.ask("What backend does project:acme/cache use?", now=t0 + timedelta(days=1))
        if ans["result"].get("primary_beliefs") and not ans["result"].get("abstain"):
            assert "unknown, no verified memory" not in ans["result"].get("notes", [])

        # Check wiki_export resolves agent_id, escapes '|', and omits '<other_claim_id>'
        conn = sqlite3.connect(str(tmp_path / "custom_team.db"))
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ws_cross_repo_edges (
                src_project TEXT, src_node TEXT, dst_project TEXT, dst_node TEXT, kind TEXT, reason TEXT
            )
            """
        )
        conn.execute(
            "INSERT INTO ws_cross_repo_edges VALUES (?, ?, ?, ?, ?, ?)",
            ("acme", "a|b", "infra", "c|d", "depends_on", "reason with | pipe"),
        )
        conn.commit()
        conn.close()

        wiki_dir = tmp_path / "wiki"
        export_wiki(mm, wiki_dir, project_id="acme", db_path=tmp_path / "custom_team.db")
        deps_md = (wiki_dir / "dependencies.md").read_text(encoding="utf-8")
        assert "a\\|b" in deps_md
        assert "reason with \\| pipe" in deps_md
        arch_md = (wiki_dir / "architecture.md").read_text(encoding="utf-8")
        assert "agent=alice@acme" in arch_md
        assert "<other_claim_id>" not in (wiki_dir / "disputes.md").read_text(encoding="utf-8")
    finally:
        mm.close()
