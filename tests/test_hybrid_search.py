import json
from pathlib import Path

from memorymesh.cli import main as cli_main
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.search.hybrid import VectorIndex, hybrid_search, rrf_fuse
from memorymesh.workspace import init_workspace


def test_rrf_prefers_items_in_both_rankings():
    fused = rrf_fuse([["a", "b", "c"], ["b", "d", "a"]], k=60, limit=3)
    assert fused[0][0] in {"a", "b"}
    assert {x[0] for x in fused[:2]} == {"a", "b"}


def test_vector_index_and_scoped_hybrid_search(tmp_path):
    db = tmp_path / "m.db"
    mm = MemoryMesh(db_path=str(db))
    try:
        mm.remember(
            subject="project:api/db", predicate="database", value="PostgreSQL 16",
            quote="PostgreSQL 16 primary", source_class=SourceClass.SYSTEM_OF_RECORD, agent_id="ci-bot@prod",
        )
        # Crowding sibling hits in another project must not push api out of FTS results
        for i in range(60):
            mm.remember(
                subject=f"project:web/cache-{i}", predicate="database", value=f"PostgreSQL shard {i}",
                quote=f"PostgreSQL cache shard {i}", source_class=SourceClass.SYSTEM_OF_RECORD, agent_id="ci-bot@prod",
            )
        vi = VectorIndex(db)
        sync_stats = vi.sync_from_facts(mm.store.list_facts())
        assert sync_stats["embedded"] == 61

        hits = hybrid_search(mm, vi, "postgresql", limit=5, scope_filter=("ws", "api", "project"))
        assert len(hits) == 1
        assert hits[0]["entity_id"] == "project:api/db"
    finally:
        mm.close()


def test_cli_search_index_and_query_from_workspace_root(tmp_path: Path, monkeypatch, capsys):
    ws = init_workspace(tmp_path, "ws")
    api = tmp_path / "api"
    web = tmp_path / "web"
    api.mkdir()
    web.mkdir()
    (api / "pyproject.toml").write_text('[project]\nname = "api"\n', encoding="utf-8")
    (web / "pyproject.toml").write_text('[project]\nname = "web"\n', encoding="utf-8")
    init_project(InitOptions(path=api, project_id="api"))
    init_project(InitOptions(path=web, project_id="web"))

    mm = MemoryMesh(ws.db_path)
    try:
        mm.remember(
            subject="workspace:ws/conventions",
            predicate="design_note",
            value="Use strict mypy across services",
            quote="Use strict mypy across services",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
        )
    finally:
        mm.close()

    monkeypatch.chdir(ws.root)
    assert cli_main(["search", "index"]) == 0
    capsys.readouterr()

    assert cli_main(["search", "query", "strict mypy", "--scope", "workspace"]) == 0
    hits = json.loads(capsys.readouterr().out)
    assert any("strict mypy" in h["value"] for h in hits)
