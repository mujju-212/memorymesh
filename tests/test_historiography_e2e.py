"""End-to-end tests for automatic git-history timelines, cascades, unmapped policy, routing, and compound ask."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from memorymesh.capture.extractor import ingest_transcript
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.locate import locate
from memorymesh.mcp_server.server import create_mcp_server
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.emit import MemoryMeshGateway
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.update import update_project
from memorymesh.scan.verify import verify_project
from memorymesh.sync.hub import create_hub_app
from memorymesh.workspace import DEFAULT_IGNORE, ensure_global_workspace


def _git(repo: Path, *args: str, env_date: str | None = None) -> str:
    env = dict(os.environ)
    env.setdefault("GIT_AUTHOR_NAME", "Test User")
    env.setdefault("GIT_AUTHOR_EMAIL", "test@example.com")
    env.setdefault("GIT_COMMITTER_NAME", "Test User")
    env.setdefault("GIT_COMMITTER_EMAIL", "test@example.com")
    if env_date:
        env["GIT_AUTHOR_DATE"] = env_date
        env["GIT_COMMITTER_DATE"] = env_date
    p = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return p.stdout.strip()


def _payload(res):
    if isinstance(res, dict):
        return res
    structured = getattr(res, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    items = getattr(res, "content", res[0] if isinstance(res, tuple) else res)
    txt = getattr(items[0], "text", None) if items else None
    if txt is None:
        return res
    try:
        return json.loads(txt)
    except ValueError:
        return txt


def test_git_history_manifest_backfill_and_branch_evolution(tmp_path: Path):
    repo = tmp_path / "nexlab"
    repo.mkdir()
    _git(repo, "init", "-b", "main")

    # Commit 1 (Oct): Python 3.10 + FastAPI 0.100 + uvicorn + python:3.10-slim Dockerfile + frontend package.json
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "nexlab"\nrequires-python = ">=3.10"\ndependencies = ["fastapi==0.100.0"]\n',
        encoding="utf-8",
    )
    (repo / "backend" / "docker").mkdir(parents=True)
    (repo / "backend" / "docker" / "api.Dockerfile").write_text(
        "FROM python:3.10-slim\nEXPOSE 8000\n",
        encoding="utf-8",
    )
    (repo / "backend" / "requirements.txt").write_text("fastapi==0.100.0\nuvicorn==0.23.0\n", encoding="utf-8")
    (repo / "apps" / "web").mkdir(parents=True)
    (repo / "apps" / "web" / "package.json").write_text(
        '{"name": "nexlab-web", "dependencies": {"react": "^18.2.0", "zustand": "^4.5.0"}}',
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "initial nexlab setup", env_date="2026-10-05T10:00:00Z")

    # Feature branch mobile-view merged into main
    _git(repo, "checkout", "-b", "mobile-view")
    (repo / "apps" / "web" / "package.json").write_text(
        '{"name": "nexlab-web", "dependencies": {"react": "^19.0.0", "zustand": "^5.0.0"}}',
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "upgrade web deps on mobile-view", env_date="2026-10-20T12:00:00Z")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "mobile-view", "-m", "Merge branch 'mobile-view'", env_date="2026-10-21T12:00:00Z")

    # Commit 3 (Nov): Upgrade Python 3.10 -> 3.12, upgrade fastapi, remove uvicorn
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "nexlab"\nrequires-python = ">=3.12"\ndependencies = ["fastapi==0.115.0"]\n',
        encoding="utf-8",
    )
    (repo / "backend" / "docker" / "api.Dockerfile").write_text(
        "FROM python:3.12-slim\nEXPOSE 8000\n",
        encoding="utf-8",
    )
    (repo / "backend" / "requirements.txt").write_text("fastapi==0.115.0\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "upgrade to Python 3.12 and FastAPI 0.115", env_date="2026-11-15T09:00:00Z")

    report = init_project(InitOptions(path=repo, git_history=30))
    assert report.commits_replayed >= 3
    assert report.historical_transitions >= 4

    mm = MemoryMesh(db_path=str(report.db_path))
    try:
        facts = mm.store.list_facts()
        # Verify true HISTORICAL -> ACTIVE chain for python_requires (3.10 -> 3.12)
        py_reqs = [f for f in facts if f["entity_id"] == "project:nexlab" and f["predicate"] == "python_requires"]
        statuses = {f["value"]: f["status"] for f in py_reqs}
        assert statuses.get(">=3.10") == "HISTORICAL"
        assert statuses.get(">=3.12") == "ACTIVE"

        # Verify Dockerfile upgrade chain & monorepo package.json depth=3 coverage
        docker_facts = [
            f for f in facts
            if f["entity_id"] == "project:nexlab/dockerfile:backend/docker/api.Dockerfile"
            and f["predicate"] == "docker_base_image"
        ]
        assert {f["value"]: f["status"] for f in docker_facts} == {
            "python:3.10-slim": "HISTORICAL",
            "python:3.12-slim": "ACTIVE",
        }
        assert any(
            f["entity_id"] == "project:nexlab/dep.npm-apps-web:zustand" and f["status"] == "ACTIVE"
            for f in facts
        )
        assert any(
            f["predicate"] == "branch_merged" and f["value"] == "mobile-view" and f["status"] == "ACTIVE"
            for f in facts
        )

        # Verify project reports ZERO drift and ZERO false ORPHANs from removed uvicorn
        vrep = verify_project(repo, "nexlab", mm, last_commit=report.commit)
        assert vrep.ok, f"Unexpected drifts: {vrep.drifts}"

        # Verify compound/historical ask() aggregates project:<id> + project:<id>/*
        ans_all = mm.ask("How did NexLab evolve historically?")
        assert ans_all["parsed"]["intent"] == "history"
        assert len(ans_all["evolution_timeline"]) >= 3
        vals_all = {(b["predicate"], b["value"], b["status"]) for b in ans_all["result"]["primary_beliefs"]}
        assert ("python_requires", ">=3.10", "HISTORICAL") in vals_all
        assert ("python_requires", ">=3.12", "ACTIVE") in vals_all
        assert ("branch_merged", "mobile-view", "ACTIVE") in vals_all

        ans_scoped = mm.ask("How did NexLab evolve historically across Python and Docker?")
        assert ans_scoped["parsed"]["intent"] == "history"
        vals_scoped = {(b["predicate"], b["value"], b["status"]) for b in ans_scoped["result"]["primary_beliefs"]}
        assert ("python_requires", ">=3.10", "HISTORICAL") in vals_scoped
        assert ("python_requires", ">=3.12", "ACTIVE") in vals_scoped
        assert ("docker_base_image", "python:3.10-slim", "HISTORICAL") in vals_scoped
        assert ("docker_base_image", "python:3.12-slim", "ACTIVE") in vals_scoped
    finally:
        mm.close()


def test_manifest_dependency_cascade_when_dockerfile_not_updated(tmp_path: Path):
    repo = tmp_path / "svc"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    (repo / "pyproject.toml").write_text('[project]\nname = "svc"\nrequires-python = ">=3.10"\n', encoding="utf-8")
    (repo / "Dockerfile").write_text("FROM python:3.10-slim\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "v1 python 3.10", env_date="2026-10-01T10:00:00Z")

    # Upgrade pyproject.toml to >=3.12 WITHOUT updating Dockerfile
    (repo / "pyproject.toml").write_text('[project]\nname = "svc"\nrequires-python = ">=3.12"\n', encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "bump python to >=3.12", env_date="2026-11-01T10:00:00Z")

    report = init_project(InitOptions(path=repo, git_history=30))
    mm = MemoryMesh(db_path=str(report.db_path))
    try:
        docker_facts = [
            f for f in mm.store.list_facts()
            if f["predicate"] == "docker_base_image" and f["value"] == "python:3.10-slim"
        ]
        assert len(docker_facts) == 1
        assert docker_facts[0]["status"] == "INVALIDATED_BY_CASCADE"
    finally:
        mm.close()


def test_prose_from_to_and_depends_on_extraction(tmp_path: Path):
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "role": "USER",
                        "source_id": "chat-1",
                        "source_class": "AUTHORITATIVE_USER",
                        "occurred_at": "2026-10-10T10:00:00Z",
                        "text": "We are building NexLab. NexLab frontend uses React, which requires Python 3.10.",
                    }
                ),
                json.dumps(
                    {
                        "role": "USER",
                        "source_id": "chat-2",
                        "source_class": "AUTHORITATIVE_USER",
                        "occurred_at": "2026-11-10T10:00:00Z",
                        "text": "NexLab upgraded Python from 3.10 to 3.12.",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    mm = MemoryMesh(":memory:")
    try:
        res = ingest_transcript(mm, transcript)
        assert res["claims_ingested"] >= 3
        facts = mm.store.list_facts()
        py_vals = {f["value"]: f["status"] for f in facts if f["predicate"] == "python_version"}
        assert py_vals.get("3.10") == "HISTORICAL"
        assert py_vals.get("3.12") == "ACTIVE"
        # React frontend depended on Python 3.10 -> invalidated by cascade when upgraded to 3.12!
        fe_facts = [f for f in facts if f["predicate"] == "frontend_framework" and f["value"] == "React"]
        assert fe_facts and fe_facts[0]["status"] == "INVALIDATED_BY_CASCADE"
    finally:
        mm.close()


def test_nonstrict_unmapped_predicates_and_builtin_schema(tmp_path: Path):
    mm = MemoryMesh(db_path=str(tmp_path / "m.db"))
    try:
        # Built-in predicates (previously unmapped!) resolve cleanly with zero unmapped prefix
        r1 = mm.remember(
            subject="project:nexlab",
            predicate="overlay_fix",
            value="fixed z-index modal stacking",
            quote="overlay_fix: fixed z-index modal stacking",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        r2 = mm.remember(
            subject="project:nexlab",
            predicate="profile_nav",
            value="added profile dropdown link",
            quote="profile_nav: added profile dropdown link",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        assert mm.store.get_fact(r1["claim_id"])["predicate"] == "ui_fix"
        assert mm.store.get_fact(r2["claim_id"])["predicate"] == "navigation"

        # Truly custom predicate from AUTHORITATIVE_USER does not pollute review_queue in default non-strict mode
        r3 = mm.remember(
            subject="project:nexlab",
            predicate="custom_rollout_flag",
            value="beta-cohort",
            quote="custom_rollout_flag set to beta-cohort",
            source_class=SourceClass.AUTHORITATIVE_USER,
        )
        assert mm.store.get_fact(r3["claim_id"])["predicate"] == "unmapped:custom_rollout_flag"
        unmapped_rq = [i for i in mm.store.list_review_queue() if i["kind"] == "UNMAPPED_PREDICATE"]
        assert all(i["detail"].get("strict") is False for i in unmapped_rq)
        vrep = verify_project(tmp_path, "nexlab", mm)
        assert vrep.unmapped_predicates == []
    finally:
        mm.close()


def test_external_connect_locate_mcp_and_project_delete(tmp_path: Path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home_mm = fake_home / ".memorymesh"
    fake_home_mm.mkdir(parents=True)
    monkeypatch.setenv("MEMORYMESH_HOME", str(fake_home_mm))
    ensure_global_workspace()
    global_db = fake_home_mm / "memory.db"
    MemoryMesh(db_path=str(global_db)).close()

    ext_repo = tmp_path / "major-project"
    ext_repo.mkdir()
    (ext_repo / "pyproject.toml").write_text('[project]\nname = "major-project"\nrequires-python = ">=3.12"\n', encoding="utf-8")

    # Add a second project so len(projects) > 1
    demo_repo = tmp_path / "demo"
    demo_repo.mkdir()
    (demo_repo / "pyproject.toml").write_text('[project]\nname = "demo"\n', encoding="utf-8")

    monkeypatch.chdir(fake_home)
    app, mm = create_hub_app(str(global_db), insecure_dev=True, include_web_ui=True)
    tc = TestClient(app)
    try:
        c1 = tc.post("/api/projects/connect", json={"path": str(ext_repo), "name": "Major Project"})
        assert c1.status_code == 200
        c2 = tc.post("/api/projects/connect", json={"path": str(demo_repo), "name": "Demo"})
        assert c2.status_code == 200

        # locate() on externally connected repo must NOT crash with WorkspaceError
        loc = locate(path=str(ext_repo))
        assert loc.project_id == "major-project"
        assert loc.project_dir == ext_repo.resolve()

        # /api/context works cleanly for externally connected project
        ctx_res = tc.post("/api/context", json={"project": "major-project"})
        assert ctx_res.status_code == 200
        assert "major-project" in ctx_res.json()["text"]

        # MCP get_context & project_status & scoped ask work cleanly for external project
        server, srv_mm = create_mcp_server(db_path=None, agent_id="antigravity@laptop")
        try:
            st = _payload(asyncio.run(server.call_tool("project_status", {"path": str(ext_repo)})))
            assert st["ok"] is True and st["project"] == "major-project"
            assert st["code_stale"] is False

            gctx = str(_payload(asyncio.run(server.call_tool("get_context", {"path": str(ext_repo)}))))
            assert "major-project" in gctx and ">=3.12" in gctx

            ask_res = _payload(
                asyncio.run(
                    server.call_tool(
                        "ask",
                        {"question": "What Python version does major-project use?", "path": str(ext_repo)},
                    )
                )
            )
            assert any(b["value"] == ">=3.12" for b in ask_res["result"]["primary_beliefs"])
        finally:
            srv_mm.close()

        # Cross-process runtime schema sync: promote predicate on one MemoryMesh, visible on another
        mm_other = MemoryMesh(db_path=str(global_db))
        try:
            mm_other.remember(
                subject="project:major-project",
                predicate="smoke_flag",
                value="enabled",
                quote="smoke_flag is enabled",
            )
            mm.promote_predicate("smoke_flag", cardinality="single", value_type="string")
            assert mm_other._sync_runtime_schema_if_needed() is True
            assert mm_other._predicate_registry.resolve("smoke_flag").mapped is True
        finally:
            mm_other.close()

        # Delete temp project via DELETE /api/projects/{id}
        del_res = tc.delete("/api/projects/demo")
        assert del_res.status_code == 200
        projs = tc.get("/api/projects").json()["projects"]
        assert [p["project_id"] for p in projs] == ["major-project"]
    finally:
        mm.close()


def test_latest_pkg_mtime_excludes_caches_and_node_modules(tmp_path: Path, monkeypatch):
    from memorymesh.mcp_server import workspace_tools as wt

    fake_pkg = tmp_path / "pkg"
    (fake_pkg / "core").mkdir(parents=True)
    (fake_pkg / "web_ui" / "node_modules" / "x").mkdir(parents=True)
    (fake_pkg / ".pytest_cache" / "v").mkdir(parents=True)
    py_file = fake_pkg / "core" / "mod.py"
    py_file.write_text("x = 1\n", encoding="utf-8")
    nm_file = fake_pkg / "web_ui" / "node_modules" / "x" / "fake.py"
    nm_file.write_text("y = 2\n", encoding="utf-8")
    cache_file = fake_pkg / ".pytest_cache" / "v" / "cached.py"
    cache_file.write_text("z = 3\n", encoding="utf-8")

    os.utime(py_file, (1_700_000_000, 1_700_000_000))
    os.utime(nm_file, (1_900_000_000, 1_900_000_000))
    os.utime(cache_file, (1_900_000_000, 1_900_000_000))

    monkeypatch.setattr(wt, "_PKG_ROOT", fake_pkg)
    assert wt._latest_pkg_mtime() == pytest.approx(1_700_000_000, abs=1.0)


def test_update_project_backfills_missing_history_even_at_head(tmp_path: Path):
    repo = tmp_path / "app"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.email", "dev@example.com")
    _git(repo, "config", "user.name", "Dev")

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "app"\nrequires-python = ">=3.10"\ndependencies = ["flask==2.3.0"]\n',
        encoding="utf-8",
    )
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-m", "v1 python 3.10", env_date="2026-10-01T10:00:00Z")

    (repo / "pyproject.toml").write_text(
        '[project]\nname = "app"\nrequires-python = ">=3.12"\ndependencies = ["flask==3.0.0"]\n',
        encoding="utf-8",
    )
    _git(repo, "add", "pyproject.toml")
    _git(repo, "commit", "-m", "upgrade to python 3.12", env_date="2026-11-01T10:00:00Z")

    # Simulate an older repo initialized at HEAD with git_history=0
    rep = init_project(InitOptions(path=repo, project_id="app", git_history=0))
    mm = MemoryMesh(db_path=str(rep.db_path))
    reg = ProjectRegistry(rep.db_path)
    try:
        assert not any(f["status"] == "HISTORICAL" for f in mm.store.list_facts())
        up = update_project(
            repo,
            "app",
            DEFAULT_IGNORE,
            gateway=MemoryMeshGateway(mm),
            registry=reg,
            backfill_history=30,
        )
        assert up.facts_updated >= 1
        assert any(f["status"] == "HISTORICAL" for f in mm.store.list_facts())
        assert reg.get_meta("history_backfilled:app") is not None
    finally:
        mm.close()
