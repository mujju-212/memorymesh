"""P8 Track 3 unit tests: rule extractor negation/decision fixes, CLI admin defaults, CodeGraph incremental + indexed linking, and batched git scan."""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path
from unittest.mock import patch

from memorymesh import cli
from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.core.events import Role
from memorymesh.scan.runner import scan_project


def test_rule_extractor_pending_decision_with_not_complete():
    claims = extract_claims_rule_based(
        "We decided to migrate auth-service from Flask to FastAPI, but not complete yet.",
        "2026-06-01T10:00:00Z",
        role=Role.USER,
    )
    assert len(claims) == 1
    assert claims[0]["subject"] == "auth-service"
    assert claims[0]["predicate"] == "decision"
    assert "(pending)" in claims[0]["value"]
    assert "FastAPI" in claims[0]["value"]


def test_rule_extractor_negative_architectural_constraint_and_normal_negation_drop():
    claims = extract_claims_rule_based(
        "Never use eval() in payment-service routes.",
        "2026-06-01T10:00:00Z",
        role=Role.USER,
    )
    assert len(claims) == 1
    assert claims[0]["subject"] == "payment-service"
    assert claims[0]["predicate"] == "constraint"
    assert "eval()" in claims[0]["value"]

    # Normal negated factual assertion must still be dropped.
    dropped = extract_claims_rule_based(
        "Server A does not run Python 3.9.",
        "2026-06-01T10:00:00Z",
        role=Role.USER,
    )
    assert dropped == []


def test_cli_promote_predicate_and_register_alias_default_to_admin_local(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("MEMORYMESH_AGENT_ID", raising=False)
    db_path = str(tmp_path / "mm.db")
    captured: list[tuple[str, str]] = []

    class _FakeMesh:
        def __init__(self, db_path: str) -> None:
            self.db_path = db_path

        def promote_predicate(self, **kwargs):
            captured.append(("promote_predicate", kwargs["admin_agent_id"]))
            return {"ok": True}

        def register_alias(self, **kwargs):
            captured.append(("register_alias", kwargs["admin_agent_id"]))
            return {"ok": True}

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli, "MemoryMesh", _FakeMesh)

    args_promote = argparse.Namespace(
        db=db_path,
        agent_id=None,
        name="cache_backend",
        cardinality="single",
        value_type="string",
        alias=[],
        half_life_days=None,
    )
    assert cli.cmd_promote_predicate(args_promote) == 0

    args_alias = argparse.Namespace(
        db=db_path,
        agent_id=None,
        entity="api-gateway",
        alias="gateway",
        entity_type="service",
    )
    assert cli.cmd_register_alias(args_alias) == 0

    assert captured == [
        ("promote_predicate", "admin@local"),
        ("register_alias", "admin@local"),
    ]


def test_codegraph_incremental_build_and_scoped_link_claims(tmp_path: Path):
    repo = tmp_path / "proj"
    repo.mkdir()
    (repo / "alpha.py").write_text("class AlphaService:\n    pass\n", encoding="utf-8")
    (repo / "beta.py").write_text("class BetaService:\n    pass\n", encoding="utf-8")

    db_path = tmp_path / "cg.db"
    cg = CodeGraphStore(db_path)

    # First build parses all files.
    s1 = cg.build_project("proj_a", repo, full_rebuild=False)
    assert s1["files_parsed"] == 2
    assert s1["files_unchanged"] == 0

    # Second build with no changes skips re-parsing everything.
    s2 = cg.build_project("proj_a", repo, full_rebuild=False)
    assert s2["files_parsed"] == 0
    assert s2["files_unchanged"] == 2
    assert s2["files_deleted"] == 0

    # Modify one file and delete the other.
    (repo / "alpha.py").write_text("class AlphaService:\n    def run(self):\n        return 1\n", encoding="utf-8")
    (repo / "beta.py").unlink()
    s3 = cg.build_project("proj_a", repo, full_rebuild=False)
    assert s3["files_parsed"] == 1
    assert s3["files_unchanged"] == 0
    assert s3["files_deleted"] == 1

    # link_claims links proj_a facts and ignores proj_b facts.
    linked = cg.link_claims(
        "proj_a",
        [
            {
                "fact_id": "f_match",
                "entity_id": "project:proj_a/alpha.py",
                "value": "AlphaService",
                "quote": "Updated alpha.py AlphaService",
            },
            {
                "fact_id": "f_other_proj",
                "entity_id": "project:proj_b/alpha.py",
                "value": "AlphaService",
                "quote": "Other project alpha.py AlphaService",
            },
        ],
    )
    assert linked >= 1
    import sqlite3
    conn = sqlite3.connect(str(db_path))
    try:
        fact_ids = {r[0] for r in conn.execute("SELECT fact_id FROM ws_claim_refs WHERE project_id='proj_a'").fetchall()}
    finally:
        conn.close()
    assert "f_match" in fact_ids
    assert "f_other_proj" not in fact_ids


def test_scan_runner_batches_git_commit_times_to_one_subprocess(tmp_path: Path):
    repo = tmp_path / "gitrepo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nversion = "0.1.0"\n', encoding="utf-8")
    (repo / "requirements.txt").write_text("fastapi>=0.110\n", encoding="utf-8")
    (repo / ".env.example").write_text("DATABASE_URL=postgres://localhost/db\n", encoding="utf-8")

    fake_stdout = (
        "__MM_COMMIT__2026-06-01T12:00:00+00:00\n"
        "pyproject.toml\n"
        "requirements.txt\n"
        ".env.example\n"
    ).encode("utf-8")

    fake_proc = subprocess.CompletedProcess(
        args=["git"],
        returncode=0,
        stdout=fake_stdout,
        stderr=b"",
    )

    log_calls: list[list[str]] = []
    real_run = subprocess.run

    def _fake_run(cmd, *args, **kwargs):
        if isinstance(cmd, (list, tuple)) and "log" in cmd:
            log_calls.append(list(cmd))
            return fake_proc
        return real_run(cmd, *args, **kwargs)

    with patch("subprocess.run", side_effect=_fake_run):
        res = scan_project(repo, "demo")
        assert len(log_calls) == 1
        assert len(res.files) >= 1
        for fs in res.files:
            assert fs.valid_from.startswith("2026-06-01T12:00:00")
