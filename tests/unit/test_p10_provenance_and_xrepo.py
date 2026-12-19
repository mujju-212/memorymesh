"""Unit tests for P10 Track 1: edge-level provenance and cross-repo blast radius."""
from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

from memorymesh.codegraph.store import CodeEdge, CodeGraphStore, ImpactReport
from memorymesh.registry import ProjectRegistry


def _init_git_repo(repo_dir: Path) -> str:
    subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "add", "."], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=str(repo_dir), check=True, capture_output=True)
    proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=str(repo_dir),
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout.strip()


def test_edge_provenance_git_repo_and_impact(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)

    (repo / "src" / "auth.py").write_text(
        "\n"
        "\n"
        "def helper():\n"
        "    return True\n"
        "\n"
        "def verify_token():\n"
        "    return helper()\n",
        encoding="utf-8",
    )
    (repo / "src" / "api.py").write_text(
        "# API layer\n"
        "import os\n"
        "from src.auth import verify_token\n"
        "\n"
        "def handle():\n"
        "    return verify_token()\n",
        encoding="utf-8",
    )
    (repo / "tests" / "test_auth.py").write_text(
        "\n"
        "from src.auth import verify_token\n"
        "\n"
        "def test_ok():\n"
        "    assert verify_token() is True\n",
        encoding="utf-8",
    )
    (repo / "src" / "util.ts").write_text(
        "\n"
        "export function greet() {\n"
        "  return 'hi';\n"
        "}\n",
        encoding="utf-8",
    )
    (repo / "src" / "client.ts").write_text(
        "// client\n"
        "\n"
        "import { greet } from './util';\n"
        "export const msg = greet();\n",
        encoding="utf-8",
    )

    head_sha = _init_git_repo(repo)
    db_path = tmp_path / "mesh.db"
    cg = CodeGraphStore(db_path)
    cg.build_project("repo-auth", repo, full_rebuild=True)

    with sqlite3.connect(str(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT src, dst, kind, line_no, commit_sha, source_file "
            "FROM ws_code_edges WHERE project_id='repo-auth'"
        ).fetchall()

    by_key = {(r["src"], r["dst"], r["kind"]): dict(r) for r in rows}

    # Python import edge line number & commit sha
    api_imp = by_key[("file:src/api.py", "file:src/auth.py", "imports")]
    assert api_imp["line_no"] == 3
    assert api_imp["source_file"] == "src/api.py"
    assert api_imp["commit_sha"] == head_sha

    # Python defines & calls line numbers
    def_helper = by_key[("file:src/auth.py", "func:src/auth.py:helper", "defines")]
    assert def_helper["line_no"] == 3
    call_helper = by_key[("func:src/auth.py:verify_token", "func:src/auth.py:helper", "calls")]
    assert call_helper["line_no"] == 7

    # Python tests edge line number
    test_edge = by_key[("file:tests/test_auth.py", "file:src/auth.py", "tests")]
    assert test_edge["line_no"] == 2
    assert test_edge["source_file"] == "tests/test_auth.py"
    assert test_edge["commit_sha"] == head_sha

    # Polyglot TypeScript fallback line number
    ts_imp = by_key[("file:src/client.ts", "file:src/util.ts", "imports")]
    assert ts_imp["line_no"] == 3
    assert ts_imp["source_file"] == "src/client.ts"
    assert ts_imp["commit_sha"] == head_sha

    # impact() returns edge_provenance with exact line numbers
    rep = cg.impact("repo-auth", "src/auth.py")
    assert isinstance(rep, ImpactReport)
    prov_keys = {(p["src"], p["dst"], p["kind"]): p for p in rep.edge_provenance}
    assert prov_keys[("file:src/api.py", "file:src/auth.py", "imports")]["line_no"] == 3
    assert prov_keys[("file:src/api.py", "file:src/auth.py", "imports")]["commit_sha"] == head_sha
    assert prov_keys[("file:src/api.py", "file:src/auth.py", "imports")]["source_file"] == "src/api.py"
    rep_dict = rep.to_dict()
    assert "edge_provenance" in rep_dict
    assert "cross_repo_dependents" in rep_dict

    # Backward-compatible CodeEdge defaults
    plain = CodeEdge("p", "a", "b", "imports")
    assert plain.line_no is None
    assert plain.commit_sha is None
    assert plain.source_file is None


def test_schema_migration_upgrades_legacy_ws_code_edges(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(
            """
            CREATE TABLE ws_projects (
                project_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                rel_path TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE ws_code_edges (
                project_id TEXT NOT NULL REFERENCES ws_projects(project_id) ON DELETE CASCADE,
                src TEXT NOT NULL,
                dst TEXT NOT NULL,
                kind TEXT NOT NULL,
                PRIMARY KEY (project_id, src, dst, kind)
            )
            """
        )
        conn.execute(
            "INSERT INTO ws_projects(project_id, name, rel_path, created_at) VALUES(?,?,?,?)",
            ("p1", "p1", "/tmp/p1", "2026-01-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO ws_code_edges(project_id, src, dst, kind) VALUES(?,?,?,?)",
            ("p1", "file:a.py", "file:b.py", "imports"),
        )
        conn.commit()

    # Running CodeGraphStore twice should migrate cleanly and be idempotent
    CodeGraphStore(db_path)
    cg = CodeGraphStore(db_path)

    with sqlite3.connect(str(db_path)) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(ws_code_edges)").fetchall()}
        assert {"line_no", "commit_sha", "source_file"}.issubset(cols)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "ws_cross_repo_edges" in tables
        row = conn.execute(
            "SELECT src, dst, kind, line_no, commit_sha, source_file FROM ws_code_edges WHERE project_id='p1'"
        ).fetchone()
        assert row == ("file:a.py", "file:b.py", "imports", None, None, None)

    rep = cg.impact("p1", "b.py")
    assert rep.direct_importers == ("a.py",)
    assert len(rep.edge_provenance) == 1
    assert rep.edge_provenance[0]["line_no"] is None


def test_cross_repo_blast_radius_manifest_and_memory_facts(tmp_path: Path) -> None:
    db_path = tmp_path / "xrepo.db"
    auth_dir = tmp_path / "repo-auth"
    web_dir = tmp_path / "repo-web"
    (auth_dir / "src").mkdir(parents=True)
    (web_dir / "src").mkdir(parents=True)
    (auth_dir / "src" / "auth.py").write_text("def verify():\n    return True\n", encoding="utf-8")
    (web_dir / "src" / "app.py").write_text("def start():\n    return True\n", encoding="utf-8")

    cg = CodeGraphStore(db_path)
    cg.build_project("repo-auth", auth_dir, full_rebuild=True)
    cg.build_project("repo-web", web_dir, full_rebuild=True)

    facts = [
        {
            "fact_id": "f_name",
            "entity_id": "project:repo-auth",
            "predicate": "project_name",
            "value": "acme-auth-lib",
            "status": "ACTIVE",
        },
        {
            "fact_id": "f_manifest",
            "entity_id": "project:repo-web/dep.acme-auth-lib",
            "predicate": "dependency_spec",
            "value": "acme-auth-lib>=2.0",
            "status": "ACTIVE",
        },
        {
            "fact_id": "f_mem",
            "entity_id": "project:repo-web/service.login",
            "predicate": "depends_on",
            "value": "project:repo-auth",
            "status": "ACTIVE",
        },
        {
            "fact_id": "f_hist",
            "entity_id": "project:repo-web/service.old",
            "predicate": "depends_on",
            "value": "project:repo-auth",
            "status": "HISTORICAL",
        },
    ]

    count = cg.build_cross_repo_edges(facts)
    assert count == 2

    rep = cg.impact("repo-auth", "src/auth.py")
    assert len(rep.cross_repo_dependents) == 2
    reasons = {d["reason"] for d in rep.cross_repo_dependents}
    assert reasons == {"manifest:f_manifest", "fact:f_mem"}
    assert all(d["project_id"] == "repo-web" for d in rep.cross_repo_dependents)
    assert all(d["target_node"] == "project:repo-auth" for d in rep.cross_repo_dependents)

    # Direct helper registration
    cg.add_cross_repo_edge("repo-cli", "file:cli.py", "repo-auth", "file:src/auth.py", "calls", "manual")
    rep2 = cg.impact("repo-auth", "src/auth.py")
    assert any(d["project_id"] == "repo-cli" and d["reason"] == "manual" for d in rep2.cross_repo_dependents)
