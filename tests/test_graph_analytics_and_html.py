"""Tests for Louvain community analytics, god nodes, code-chat bridges, and offline HTML export."""

from __future__ import annotations

from pathlib import Path

from memorymesh.core import graph_analytics
from memorymesh.core.engine import MemoryMesh


def test_graph_analytics_communities_hubs_and_xss_safe_html(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "core").mkdir(parents=True)
    (repo / "core" / "hub.py").write_text(
        '"""Hub module with malicious <script>alert(1)</script> tag."""\n'
        "def dispatch(x: str) -> str:\n"
        '    """Close tag </script><img src=x onerror=alert(2)> test."""\n'
        "    return x\n",
        encoding="utf-8",
    )
    (repo / "core" / "worker.py").write_text(
        "from core.hub import dispatch\n\n"
        "def work_a(v: str) -> str:\n    return dispatch(v)\n\n"
        "def work_b(v: str) -> str:\n    return dispatch(v)\n",
        encoding="utf-8",
    )

    mm = MemoryMesh(db_path=tmp_path / "viz.db")
    try:
        mm.init_codebase(repo)
        mm.remember(
            subject="prod-api",
            predicate="owner",
            value="Team </script>Platform",
            quote="prod-api owned by Team </script>Platform depending on dispatch",
            depends_on=[{"entity": "code:symbol:core.hub.dispatch", "predicate": "file_status", "op": "==", "value": "active"}],
        )

        insights = mm.analyze_graph(subject="code:symbol:core.hub.dispatch", hops=2)
        assert insights["summary"]["total_nodes"] >= 4
        assert insights["communities"]
        assert any(g["entity_id"] == "code:symbol:core.hub.dispatch" for g in insights["god_nodes"])
        assert any(b["edge_type"] == "DEPENDS_ON" for b in insights["bridges"])
        assert insights["neighborhood"] is not None
        assert insights["neighborhood"]["center"] == "code:symbol:core.hub.dispatch"

        html_out = mm.export_graph(fmt="html", include_historical=True)
        assert html_out.startswith("<!DOCTYPE html>")
        # Must remain zero-CDN offline self-contained
        assert "unpkg.com" not in html_out
        # Stored XSS vectors must be neutralized inside JSON payload & HTML
        assert "<script>alert(1)</script>" not in html_out
        assert "</script><img" not in html_out
        assert "</script>Platform" not in html_out
        assert "mm-graph-data" in html_out
    finally:
        mm.close()


def test_html_export_meta_graph_fallback_above_threshold(monkeypatch, tmp_path: Path) -> None:
    mm = MemoryMesh(db_path=tmp_path / "big.db")
    try:
        for i in range(12):
            mm.remember(
                subject=f"srv-{i}",
                predicate="host",
                value=f"10.0.0.{i}",
                quote=f"srv-{i} host is 10.0.0.{i}",
            )
        monkeypatch.setattr(graph_analytics, "MAX_NODES_FOR_VIZ", 5)
        html_out = mm.export_graph(fmt="html")
        assert '"meta_mode":true' in html_out
    finally:
        mm.close()


def test_workspace_graph_insights_bridges_layers_and_codegraph(tmp_path: Path) -> None:
    """analyze_graph unifies project:* chat/config/external facts with ws_code_* AST nodes & bridges."""
    from memorymesh.codegraph.store import CodeGraphStore
    from memorymesh.core.events import SourceClass
    from memorymesh.registry import ProjectRegistry
    from memorymesh.workspace import Project, init_workspace

    repo = tmp_path / "proj"
    (repo / "backend" / "app").mkdir(parents=True)
    (repo / "backend" / "requirements.txt").write_text("flask>=3.0\n", encoding="utf-8")
    (repo / "backend" / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "backend" / "app" / "rag.py").write_text("class DocumentChunk:\n    pass\n", encoding="utf-8")
    (repo / "backend" / "app" / "routes.py").write_text("from app.rag import DocumentChunk\n", encoding="utf-8")

    ws = init_workspace(repo, "ws")
    ProjectRegistry(ws.db_path).register(Project("proj", "Proj", "."))
    mm = MemoryMesh(db_path=str(ws.db_path))
    try:
        sc = SourceClass.AUTHORITATIVE_USER
        mm.remember(subject="project:proj", predicate="framework", value="Flask", quote="Flask backend", source_class=sc)
        mm.remember(subject="project:proj/dep.backend:flask", predicate="requirements_spec", value=">=3.0", quote="flask>=3.0", source_class=sc)
        mm.remember(subject="project:proj/env:PORT", predicate="env_var_declared", value="true", quote="PORT=5000", source_class=sc)
        mm.remember(
            subject="project:proj/DocumentChunk",
            predicate="rag_model",
            value="bge-small in backend/app/rag.py",
            quote="DocumentChunk in backend/app/rag.py",
            source_class=sc,
        )
        cg = CodeGraphStore(ws.db_path)
        cg.build_project("proj", repo)
        cg.link_claims("proj", mm.store.list_facts())

        insights = mm.analyze_graph(project_id="proj")
        summary = insights["summary"]
        assert summary["total_edges"] >= 4, insights
        assert set(summary["layers"].keys()) >= {"chat", "code", "config", "external"}
        assert insights["god_nodes"], insights
        assert any(b["cross_layer"] for b in insights["bridges"]), insights["bridges"]
    finally:
        mm.close()
