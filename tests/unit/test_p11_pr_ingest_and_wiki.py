"""Unit tests for P11 Track 3: PR review/comment ingestion and multi-page repo wiki export."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from memorymesh.capture.pr_ingest import ingest_pr_records
from memorymesh.cli import main as cli_main
from memorymesh.context.wiki_export import export_wiki
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, SourceClass


def _sample_prs() -> list[dict]:
    return [
        {
            "number": 42,
            "title": "Switch billing-service to strict input validation",
            "body": "We decided to adopt Pydantic v2 for billing-service request schemas. Rejected marshmallow due to async overhead.",
            "html_url": "https://github.com/acme/billing-service/pull/42",
            "merged_at": "2026-06-15T12:30:00Z",
            "updated_at": "2026-06-15T12:35:00Z",
            "user": {"login": "alice"},
            "review_comments": [
                {
                    "id": 9001,
                    "body": "Never use eval() in billing-service routes.",
                    "user": {"login": "bob"},
                    "path": "billing/routes.py",
                    "html_url": "https://github.com/acme/billing-service/pull/42#discussion_r9001",
                },
                {
                    "id": 9002,
                    "body": "LGTM! Thanks for cleaning this up.",
                    "user": {"login": "carol"},
                    "path": "billing/routes.py",
                },
            ],
            "issue_comments": [
                {
                    "id": 9003,
                    "body": "Nice work team, shipping after CI turns green!",
                    "user": {"login": "dave"},
                }
            ],
        }
    ]


def test_ingest_pr_records_extracts_provenance_and_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "pr_test.db"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        prs = _sample_prs()
        first = ingest_pr_records(mm, prs, project_id="billing-service")
        assert first["prs_processed"] == 1
        assert first["comments_scanned"] == 3
        assert first["claims_ingested"] >= 2
        assert first["skipped"] == 0

        facts = mm.store.list_facts()
        eval_facts = [
            f
            for f in facts
            if "eval()" in str(f.get("value") or "").lower()
            and str(f.get("predicate") or "").lower() == "invariant"
        ]
        assert eval_facts
        assert any(
            "pydantic" in str(f.get("value") or "").lower()
            and str(f.get("predicate") or "").lower() == "decision"
            for f in facts
        )
        # Noise comments must not create claims
        assert not any("lgtm" in str(f.get("value") or "").lower() for f in facts)

        ef = eval_facts[0]
        assert str(ef["valid_from"]).startswith("2026-06-15T12:30:00")
        assert ef["context"]["pr_number"] == "42"
        assert ef["context"]["pr_url"] == "https://github.com/acme/billing-service/pull/42"
        assert ef["context"]["author"] == "bob"

        # 2nd run must be idempotent
        second = ingest_pr_records(mm, prs, project_id="billing-service")
        assert second["prs_processed"] == 1
        assert second["comments_scanned"] == 3
        assert second["claims_ingested"] == 0
        assert second["skipped"] == first["claims_ingested"]
    finally:
        mm.close()


def test_cli_ingest_pr_json_flag(tmp_path: Path, capsys) -> None:
    db_path = tmp_path / "cli_pr.db"
    pr_file = tmp_path / "prs.json"
    pr_file.write_text(json.dumps(_sample_prs()), encoding="utf-8")

    rc = cli_main(
        [
            "ingest-pr",
            "--pr-json",
            str(pr_file),
            "--project",
            "billing-service",
            "--db",
            str(db_path),
            "--json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["prs_processed"] == 1
    assert out["comments_scanned"] == 3
    assert out["claims_ingested"] >= 2

    # Second CLI call skips duplicates
    rc2 = cli_main(
        [
            "ingest-pr",
            "--pr-json",
            str(pr_file),
            "--project",
            "billing-service",
            "--db",
            str(db_path),
            "--json",
        ]
    )
    assert rc2 == 0
    out2 = json.loads(capsys.readouterr().out)
    assert out2["claims_ingested"] == 0
    assert out2["skipped"] == out["claims_ingested"]


def test_export_wiki_generates_five_interlinked_pages(tmp_path: Path, capsys) -> None:
    db_path = tmp_path / "wiki.db"
    wiki_dir = tmp_path / "out_wiki"
    mm = MemoryMesh(db_path=str(db_path))
    try:
        mm.remember(
            subject="billing-service",
            predicate="framework",
            value="FastAPI",
            quote="billing-service uses FastAPI for its HTTP API.",
            source_id="docs/arch.md",
            source_class=SourceClass.DOCUMENT,
            agent_id="architect@local",
        )
        mm.remember(
            subject="billing-service",
            predicate="constraint",
            value="Never use eval() in request handlers",
            quote="Never use eval() in request handlers.",
            source_id="pr:42",
            source_class=SourceClass.DOCUMENT,
            agent_id="github-pr@local",
        )
        mm.remember(
            subject="billing-service",
            predicate="package_dependency",
            value="pydantic>=2.0",
            quote="Depends on pydantic>=2.0.",
            source_id="pyproject.toml",
            source_class=SourceClass.DOCUMENT,
            agent_id="scanner@local",
        )
        # Create an equal-trust dispute on database
        mm.remember(
            subject="billing-service",
            predicate="database",
            value="PostgreSQL",
            quote="billing-service runs on PostgreSQL.",
            source_id="slack:1",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="alice@laptop",
            valid_from="2026-06-01T10:00:00Z",
        )
        mm.remember(
            subject="billing-service",
            predicate="database",
            value="MySQL",
            quote="billing-service runs on MySQL.",
            source_id="slack:2",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="bob@laptop",
            valid_from="2026-06-01T10:00:00Z",
        )

        # Seed ws_code_edges and ws_cross_repo_edges tables directly to test dependency rendering
        with sqlite3.connect(str(db_path)) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ws_code_edges (
                    project_id TEXT NOT NULL,
                    src TEXT NOT NULL,
                    dst TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    PRIMARY KEY (project_id, src, dst, kind)
                );
                CREATE TABLE IF NOT EXISTS ws_cross_repo_edges (
                    src_project TEXT NOT NULL,
                    src_node TEXT NOT NULL,
                    dst_project TEXT NOT NULL,
                    dst_node TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (src_project, src_node, dst_project, dst_node, kind)
                );
                """
            )
            conn.execute(
                "INSERT INTO ws_code_edges (project_id, src, dst, kind) VALUES (?, ?, ?, ?)",
                ("billing-service", "file:billing/routes.py", "file:billing/models.py", "imports"),
            )
            conn.execute(
                "INSERT INTO ws_cross_repo_edges (src_project, src_node, dst_project, dst_node, kind, reason) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("checkout-web", "file:src/api.ts", "billing-service", "file:billing/routes.py", "http_calls", "POST /charge"),
            )
            conn.commit()

        res = export_wiki(mm, wiki_dir, project_id="billing-service", db_path=db_path)
    finally:
        mm.close()

    expected_pages = {"README.md", "architecture.md", "invariants.md", "disputes.md", "dependencies.md"}
    assert {Path(p).name for p in res["files_written"]} == expected_pages
    assert res["fact_count"] >= 3
    assert res["dispute_count"] >= 1

    readme = (wiki_dir / "README.md").read_text(encoding="utf-8")
    for page in ("architecture.md", "invariants.md", "disputes.md", "dependencies.md"):
        assert page in readme

    arch = (wiki_dir / "architecture.md").read_text(encoding="utf-8")
    assert "FastAPI" in arch

    inv = (wiki_dir / "invariants.md").read_text(encoding="utf-8")
    assert "Never use eval()" in inv

    disp = (wiki_dir / "disputes.md").read_text(encoding="utf-8")
    assert "PostgreSQL" in disp and "MySQL" in disp
    assert "memorymesh resolve" in disp

    deps = (wiki_dir / "dependencies.md").read_text(encoding="utf-8")
    assert "pydantic>=2.0" in deps
    assert "file:billing/models.py" in deps
    assert "checkout-web" in deps
    assert "POST /charge" in deps

    # Verify CLI wrapper too
    cli_out_dir = tmp_path / "cli_wiki"
    rc = cli_main(
        [
            "export-wiki",
            "--out",
            str(cli_out_dir),
            "--project",
            "billing-service",
            "--db",
            str(db_path),
            "--json",
        ]
    )
    assert rc == 0
    cli_res = json.loads(capsys.readouterr().out)
    assert len(cli_res["files_written"]) == 5
    for name in expected_pages:
        assert (cli_out_dir / name).is_file()
