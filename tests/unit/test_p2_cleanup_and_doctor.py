"""End-to-end tests for P2: unified init/update pipeline, `memorymesh doctor`, and modular FastAPI routers."""

from __future__ import annotations

import asyncio
import json
import subprocess
import tomllib
from pathlib import Path

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from memorymesh.cli import main as cli_main
from memorymesh.cli_doctor import run_doctor
from memorymesh.core.engine import MemoryMesh
from memorymesh.harness.setup import setup_harness
from memorymesh.mcp_server.server import create_mcp_server
from memorymesh.registry import ProjectRegistry
from memorymesh.routes import (
    WebContext,
    build_facts_router,
    build_github_router,
    build_graph_router,
    build_sync_router,
)
from memorymesh.scan.emit import MemoryMeshGateway
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.update import update_project
from memorymesh.web_api import create_web_router

REPO_ROOT = Path(__file__).resolve().parents[2]


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True)
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "unified-demo"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n',
        encoding="utf-8",
    )
    (repo / "app.py").write_text(
        "def calculate_tax(amount: float) -> float:\n    return amount * 0.18\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial commit"], check=True)


class TestP2UnifiedPipeline:
    def test_index_codebase_mcp_tool_retired_in_both_profiles(self, tmp_path: Path) -> None:
        core_srv, core_mm = create_mcp_server(db_path=str(tmp_path / "core.db"), profile="core")
        full_srv, full_mm = create_mcp_server(db_path=str(tmp_path / "full.db"), profile="full")
        try:
            core_names = {t.name for t in asyncio.run(core_srv.list_tools())}
            full_names = {t.name for t in asyncio.run(full_srv.list_tools())}
            assert "index_codebase" not in core_names
            assert "index_codebase" not in full_names
            assert "init_project" in core_names
            assert "update_project" in core_names
            assert len(core_names) == 13
            assert len(full_names) == 26
        finally:
            core_mm.close()
            full_mm.close()

    def test_unified_init_and_update_with_include_codebase(self, tmp_path: Path) -> None:
        repo = tmp_path / "demo_repo"
        _init_git_repo(repo)

        rep = init_project(InitOptions(path=repo, include_codebase=True, git_history=0))
        assert not rep.already_initialized
        assert rep.db_path is not None
        assert rep.codebase_summary is not None
        assert rep.codebase_summary.get("files_added", 0) >= 1

        # Verify scan/, codegraph/, and codebase/ facts all landed in the same DB
        mm = MemoryMesh(db_path=rep.db_path)
        try:
            facts = mm.store.list_facts()
            subjects = {f["entity_id"] for f in facts}
            assert any("code:module:app" in s for s in subjects)
            cg_nodes = mm.store.conn.execute(
                "SELECT COUNT(*) FROM ws_code_nodes WHERE project_id=?", (rep.project_id,)
            ).fetchone()[0]
            assert cg_nodes >= 1
        finally:
            mm.close()

        # Modify app.py and run unified update_project(include_codebase=True)
        (repo / "app.py").write_text(
            "def calculate_tax(amount: float, rate: float = 0.18) -> float:\n    return amount * rate\n",
            encoding="utf-8",
        )
        reg = ProjectRegistry(rep.db_path)
        gw = MemoryMeshGateway.open(rep.db_path)
        try:
            up = update_project(
                repo,
                rep.project_id,
                gateway=gw,
                registry=reg,
                force=True,
                include_codebase=True,
            )
            assert up.codebase_summary is not None
            assert up.codebase_summary.get("files_modified", 0) >= 1
        finally:
            gw.close()


class TestP2DoctorCLI:
    def test_doctor_reports_all_six_checks_and_healthy_setup(
        self, tmp_path: Path, monkeypatch, capsys
    ) -> None:
        repo = tmp_path / "proj"
        fake_home = tmp_path / "home"
        fake_home.mkdir()
        _init_git_repo(repo)
        rep = init_project(InitOptions(path=repo, git_history=0))
        assert rep.db_path is not None

        # Wire Claude Code MCP + lifecycle hooks + git post-commit hook
        setup_harness("claude-code", root=repo)
        post_commit = repo / ".git" / "hooks" / "post-commit"
        post_commit.write_text("#!/bin/sh\nmemorymesh update --quiet\n", encoding="utf-8")

        monkeypatch.setenv("MEMORYMESH_HUB_URL", "https://hub.example.internal")
        monkeypatch.setenv("MEMORYMESH_HUB_TOKEN", "secret-token-should-not-leak")
        monkeypatch.delenv("MEMORYMESH_AUTO_SYNC", raising=False)

        result = run_doctor(repo, db_path=rep.db_path, agent_id="claude-code@local", home_override=fake_home)
        by_name = {c["name"]: c for c in result["checks"]}
        assert set(by_name.keys()) == {"database", "agent_trust", "mcp_wiring", "hooks", "embeddings", "sync"}
        assert by_name["database"]["status"] == "ok"
        assert by_name["agent_trust"]["status"] == "ok"
        assert by_name["mcp_wiring"]["status"] == "ok"
        assert by_name["hooks"]["status"] == "ok"
        assert by_name["sync"]["status"] == "ok"
        # Ensure token value never leaks into doctor output
        serialized = json.dumps(result)
        assert "secret-token-should-not-leak" not in serialized

        # CLI --json mode
        rc = cli_main(["doctor", str(repo), "--db", rep.db_path, "--agent", "claude-code@local", "--json"])
        assert rc == 0
        parsed = json.loads(capsys.readouterr().out)
        assert parsed["ok"] is True
        assert len(parsed["checks"]) == 6

    def test_doctor_fails_on_unregistered_agent_and_strict_mode(self, tmp_path: Path, capsys) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()
        rc_bad = cli_main(["doctor", str(empty), "--agent", "rogue-bot@untrusted", "--json"])
        assert rc_bad == 1
        out = json.loads(capsys.readouterr().out)
        by_name = {c["name"]: c for c in out["checks"]}
        assert by_name["agent_trust"]["status"] == "fail"

        rc_strict = cli_main(["doctor", str(empty), "--agent", "claude-code@local", "--strict"])
        assert rc_strict == 1


class TestP2ModularRouters:
    def test_web_api_slim_and_routes_packaged(self) -> None:
        web_lines = (REPO_ROOT / "web_api.py").read_text(encoding="utf-8").splitlines()
        assert len(web_lines) < 200
        pp = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        assert "memorymesh.routes" in pp["tool"]["setuptools"]["packages"]

    def test_all_four_routers_build_and_serve_requests(self, tmp_path: Path) -> None:
        db = str(tmp_path / "web.db")
        mm = MemoryMesh(db_path=db)
        try:
            ctx = WebContext(mm=mm, db_path=db)
            for builder in (build_graph_router, build_facts_router, build_sync_router, build_github_router):
                r = builder(ctx)
                assert isinstance(r, APIRouter)
                assert len(r.routes) >= 2

            app = FastAPI()
            app.include_router(create_web_router(mm, db))
            client = TestClient(app)

            # routes/facts.py
            rem = client.post(
                "/api/remember",
                json={
                    "subject": "service:billing",
                    "predicate": "database",
                    "value": "PostgreSQL 17",
                    "quote": "Billing uses PostgreSQL 17",
                    "source_class": "AUTHORITATIVE_USER",
                },
                headers={"X-Agent-Id": "claude-code@local"},
            )
            assert rem.status_code == 200, rem.text
            facts = client.get("/api/facts")
            assert facts.status_code == 200
            assert len(facts.json()["facts"]) >= 1

            # routes/graph.py
            ov = client.get("/api/overview")
            assert ov.status_code == 200
            gr = client.get("/api/graph")
            assert gr.status_code == 200
            assert "nodes" in gr.json()

            # routes/sync.py
            mode = client.get("/api/mode")
            assert mode.status_code == 200
            act = client.get("/api/activity")
            assert act.status_code == 200

            # routes/github.py (invalid empty connect should cleanly return 400)
            bad_conn = client.post("/api/projects/connect", json={"path": str(tmp_path / "does-not-exist")})
            assert bad_conn.status_code == 400
        finally:
            mm.close()
