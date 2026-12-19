"""Unit tests for P9 Live-QA Track A fixes."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from pathlib import Path

from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.cli import cmd_retract_claim
from memorymesh.cli_doctor import _check_database
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.verify import verify_project


def test_doctor_reports_real_episodes_and_open_disputes(tmp_path: Path) -> None:
    db_path = tmp_path / "memory.db"
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    mm = MemoryMesh(db_path=str(db_path))
    try:
        ep1 = mm.add_episode(
            raw_text="payment-service uses Postgres.",
            source_id="src:1",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
            occurred_at=now,
        )
        mm.remember(
            subject="payment-service",
            predicate="database",
            value="postgres",
            quote="payment-service uses Postgres.",
            episode_id=ep1,
            agent_id="admin@local",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from=now,
        )
        ep2 = mm.add_episode(
            raw_text="payment-service uses MySQL.",
            source_id="src:2",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
            occurred_at=now,
        )
        mm.remember(
            subject="payment-service",
            predicate="database",
            value="mysql",
            quote="payment-service uses MySQL.",
            episode_id=ep2,
            agent_id="admin@local",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from=now,
        )
    finally:
        mm.close()

    res = _check_database(tmp_path, str(db_path))
    assert res.status == "ok"
    assert res.details["episodes"] == 2
    assert res.details["open_disputes"] >= 1
    assert "2 episodes" in res.summary
    assert f"{res.details['open_disputes']} open disputes" in res.summary


def test_summary_refreshes_on_remember_batch_and_cli_retract_claim(tmp_path: Path) -> None:
    mm_dir = tmp_path / ".memorymesh"
    mm_dir.mkdir(parents=True)
    db_path = mm_dir / "memory.db"
    summary_path = mm_dir / "SUMMARY.md"
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)

    mm = MemoryMesh(db_path=str(db_path))
    try:
        batch_res = mm.remember_batch(
            [
                {
                    "raw_text": "billing-api runs on fastapi.",
                    "source_id": "src:batch1",
                    "source_class": SourceClass.AUTHORITATIVE_USER,
                    "agent_id": "admin@local",
                    "occurred_at": now,
                    "claims": [
                        {
                            "subject": "billing-api",
                            "predicate": "framework",
                            "value": "fastapi-canary-p9",
                            "quote": "billing-api runs on fastapi.",
                            "valid_from": now,
                        }
                    ],
                }
            ],
            auto_replay=True,
        )
        claim_id = batch_res["claim_ids"][0]
    finally:
        mm.close()

    assert summary_path.is_file()
    assert "fastapi-canary-p9" in summary_path.read_text(encoding="utf-8")

    args = argparse.Namespace(
        db=str(db_path),
        claim_id=claim_id,
        reason="outdated claim",
        agent_id="admin@local",
    )
    rc = cmd_retract_claim(args)
    assert rc == 0
    assert summary_path.is_file()
    assert "fastapi-canary-p9" not in summary_path.read_text(encoding="utf-8")


def test_rule_extractor_inline_subject_overrides_active_subject() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=timezone.utc)
    text = (
        "We are building auth-service with Python. "
        "Never use eval() in payment-service routes."
    )
    claims = extract_claims_rule_based(text, occurred_at=now)
    constraints = [c for c in claims if c["predicate"] == "constraint"]
    assert len(constraints) == 1
    assert constraints[0]["subject"] == "payment-service"
    assert "eval()" in constraints[0]["value"]


def test_polyglot_repo_init_and_verify_no_false_project_name_dispute(tmp_path: Path) -> None:
    repo = tmp_path / "polyrepo"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(
        '[project]\nname = "demo-api"\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    (repo / "package.json").write_text(
        '{\n  "name": "demo-web",\n  "version": "1.0.0",\n  "dependencies": {\n    "react": "^18.2.0"\n  }\n}\n',
        encoding="utf-8",
    )

    init_project(
        InitOptions(
            path=str(repo),
            project_id="polyrepo",
            init_workspace_if_missing=True,
            include_codebase=False,
        )
    )

    db_path = repo / ".memorymesh" / "memory.db"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        disputed = [f for f in mm.store.list_facts() if f["status"] == "DISPUTED"]
        assert disputed == []

        report = verify_project(repo, "polyrepo", mm)
        assert report.open_disputes == 0
        assert report.ok is True
    finally:
        mm.close()
