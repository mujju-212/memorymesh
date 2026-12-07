"""End-to-end Phase 1 CLI, scope, alias, registry-coexistence, and move/discover tests."""
from __future__ import annotations

import json
from pathlib import Path

from memorymesh.cli import main as cli_main
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.registry import ProjectRegistry
from memorymesh.scope import ScopeContext, filter_recall_result
from memorymesh.workspace import init_workspace


def test_filter_recall_result_handles_real_disputes_claims_and_provenance():
    result = {
        "primary_beliefs": [
            {"fact_id": "f1", "entity": "project:a/Server A", "value": "3.12"},
            {"fact_id": "f2", "entity": "project:b/Server A", "value": "3.9"},
        ],
        "disputes": [
            {
                "claims": [
                    {"fact_id": "d1", "entity": "project:b/db-1", "value": "5432"},
                    {"fact_id": "d2", "entity": "project:b/db-1", "value": "5433"},
                ]
            },
            {
                "claims": [
                    {"fact_id": "d3", "entity": "workspace:w/db-1", "value": "5432"},
                ]
            },
        ],
        "provenance": [
            {"fact_id": "f1", "quote": "a"},
            {"fact_id": "f2", "quote": "secret-b"},
            {"fact_id": "d1", "quote": "secret-b-dispute-1"},
            {"fact_id": "d2", "quote": "secret-b-dispute-2"},
            {"fact_id": "d3", "quote": "shared"},
        ],
        "abstain": False,
        "notes": [],
    }
    out = filter_recall_result(result, ScopeContext("w", "a", "project"))
    assert [b["fact_id"] for b in out["primary_beliefs"]] == ["f1"]
    assert len(out["disputes"]) == 1
    assert out["disputes"][0]["claims"][0]["fact_id"] == "d3"
    assert [p["fact_id"] for p in out["provenance"]] == ["f1", "d3"]


def test_scoped_alias_resolution_and_review_queue_and_rebuild(tmp_path):
    ws_dir = tmp_path / "work"
    ws_dir.mkdir()
    ws = init_workspace(ws_dir, "work")
    reg = ProjectRegistry(ws.db_path)
    (ws_dir / "api").mkdir()

    mm = MemoryMesh(db_path=ws.db_path)
    try:
        # Both aliases resolve cleanly inside project:api namespace without NEW_ENTITY noise
        r1 = mm.remember(
            subject="project:api/srv_a",
            predicate="python_version",
            value="3.10",
            quote="Server A uses 3.10",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-01-01T00:00:00Z",
        )
        r2 = mm.remember(
            subject="project:api/Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A upgraded to 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-02-01T00:00:00Z",
        )
        assert r2["decision"]["outcome"] == "REPLACE_UPDATE"
        assert not [item for item in mm.store.list_review_queue() if item["kind"] == "NEW_ENTITY"]

        # Rebuild coexists cleanly with ws_* tables
        from memorymesh.workspace import add_project

        proj = add_project(ws, ws_dir / "api")
        reg.register(proj)
        h_before = mm.store.derived_state_hash()
        mm.rebuild()
        assert mm.store.derived_state_hash() == h_before
        assert [p.project_id for p in reg.list_projects()] == ["api"]
        assert r1["claim_id"] != r2["claim_id"]
    finally:
        mm.close()


def test_cli_smoke_isolation_workspace_shared_and_move_discover(tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    (work / "api").mkdir()
    (work / "web").mkdir()

    monkeypatch.chdir(work)
    assert cli_main(["workspace", "init", "--id", "work"]) == 0
    assert cli_main(["project", "add", "api"]) == 0
    assert cli_main(["project", "add", "web"]) == 0
    assert cli_main(["status", "--json"]) == 0
    capsys.readouterr()

    # In api: remember project fact (via alias srv_a) and workspace-level shared fact
    monkeypatch.chdir(work / "api")
    assert cli_main([
        "remember",
        "--subject", "srv_a",
        "--predicate", "python_version",
        "--value", "3.12",
        "--quote", "API Server A uses 3.12",
        "--valid-from", "2026-01-01T00:00:00Z",
    ]) == 0
    assert cli_main([
        "remember",
        "--level", "workspace",
        "--subject", "style-guide",
        "--predicate", "owner",
        "--value", "Platform",
        "--quote", "Platform owns style-guide",
        "--valid-from", "2026-01-01T00:00:00Z",
    ]) == 0
    capsys.readouterr()

    # In web: remember different value for Server A
    monkeypatch.chdir(work / "web")
    assert cli_main([
        "remember",
        "--subject", "Server A",
        "--predicate", "python_version",
        "--value", "3.10",
        "--quote", "Web Server A uses 3.10",
        "--valid-from", "2026-01-01T00:00:00Z",
    ]) == 0
    capsys.readouterr()

    # In web: recall with bare subject sees ONLY web (not api)
    assert cli_main(["recall", "--subject", "Server A", "--no-log"]) == 0
    web_subj = json.loads(capsys.readouterr().out)
    assert [(b["entity"], b["value"]) for b in web_subj["primary_beliefs"]] == [
        ("project:web/Server A", "3.10")
    ]
    assert web_subj["scope_info"]["hidden_by_scope"] == 1

    # In web: recall without subject sees web + workspace shared fact, NOT api
    assert cli_main(["recall", "--no-log"]) == 0
    web_all = json.loads(capsys.readouterr().out)
    entities_seen = {b["entity"] for b in web_all["primary_beliefs"]}
    assert entities_seen == {"project:web/Server A", "workspace:work/style-guide"}

    # In web: --scope workspace sees ONLY workspace shared fact
    assert cli_main(["recall", "--scope", "workspace", "--no-log"]) == 0
    ws_only = json.loads(capsys.readouterr().out)
    assert {b["entity"] for b in ws_only["primary_beliefs"]} == {"workspace:work/style-guide"}

    # In web: --scope all --subject "Server A" shows BOTH api and web
    assert cli_main(["recall", "--scope", "all", "--subject", "Server A", "--no-log"]) == 0
    both_subj = json.loads(capsys.readouterr().out)
    assert {(b["entity"], b["value"]) for b in both_subj["primary_beliefs"]} == {
        ("project:api/Server A", "3.12"),
        ("project:web/Server A", "3.10"),
    }

    # In api: recall without subject sees api + workspace shared fact, NOT web
    monkeypatch.chdir(work / "api")
    assert cli_main(["recall", "--no-log"]) == 0
    api_all = json.loads(capsys.readouterr().out)
    assert {b["entity"] for b in api_all["primary_beliefs"]} == {
        "project:api/Server A",
        "workspace:work/style-guide",
    }

    # History respects scope too
    monkeypatch.chdir(work / "web")
    assert cli_main(["history", "--subject", "Server A"]) == 0
    hist_web = json.loads(capsys.readouterr().out)
    assert {b["entity"] for b in hist_web["primary_beliefs"]} == {"project:web/Server A"}

    assert cli_main(["history", "--subject", "Server A", "--scope", "all"]) == 0
    hist_all = json.loads(capsys.readouterr().out)
    assert {b["entity"] for b in hist_all["primary_beliefs"]} == {
        "project:api/Server A",
        "project:web/Server A",
    }

    # Move workspace folder and rebuild registry on a fresh DB via project discover
    monkeypatch.chdir(tmp_path)
    moved = tmp_path / "work_moved"
    work.rename(moved)
    (moved / ".memorymesh" / "memory.db").unlink()
    monkeypatch.chdir(moved)
    assert cli_main(["project", "discover"]) == 0
    capsys.readouterr()
    assert cli_main(["project", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [(e["project_id"], e["rel_path"]) for e in listed] == [
        ("api", "api"),
        ("web", "web"),
    ]

    # Remove project keeps events/project.toml
    assert cli_main(["project", "remove", "web"]) == 0
    capsys.readouterr()
    assert (moved / "web" / ".memorymesh" / "project.toml").is_file()


def test_cli_hub_refuses_startup_without_token_or_insecure_dev(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("MEMORYMESH_HUB_INSECURE", raising=False)
    rc = cli_main(["hub", "--db", str(tmp_path / "hub.db")])
    assert rc == 2
    assert "token" in capsys.readouterr().err

