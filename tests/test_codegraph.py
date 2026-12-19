import json
from pathlib import Path

from memorymesh.cli import main as cli_main
from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.registry import ProjectRegistry
from memorymesh.workspace import Project, init_workspace


def _setup_repo(tmp_path: Path):
    root = tmp_path / "app"
    (root / "pkg").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "core.py").write_text(
        "class Engine:\n    def run(self):\n        return 1\n",
        encoding="utf-8",
    )
    (root / "pkg" / "service.py").write_text(
        "from .core import Engine\n\ndef serve():\n    return Engine().run()\n",
        encoding="utf-8",
    )
    (root / "pkg" / "api.py").write_text(
        "from pkg.service import serve\n\ndef handler():\n    return serve()\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_api.py").write_text(
        "from pkg.api import handler\n\ndef test_h():\n    assert handler() == 1\n",
        encoding="utf-8",
    )
    db = tmp_path / "m.db"
    reg = ProjectRegistry(db)
    reg.register(Project("app", "App", "app"))
    return root, db


def test_impact_and_rebuild_determinism(tmp_path):
    root, db = _setup_repo(tmp_path)
    cg = CodeGraphStore(db)
    stats = cg.build_project("app", root)
    assert stats["files_parsed"] == 5

    imp = cg.impact("app", "pkg/core.py")
    assert imp.direct_importers == ("pkg/service.py",)
    assert set(imp.transitive_importers) == {"pkg/service.py", "pkg/api.py", "tests/test_api.py"}
    assert "tests/test_api.py" in imp.related_tests

    h1 = cg.state_hash("app")
    cg.clear_project("app")
    cg.build_project("app", root)
    h2 = cg.state_hash("app")
    assert h1 == h2


def test_claim_linking_and_exports(tmp_path):
    root, db = _setup_repo(tmp_path)
    cg = CodeGraphStore(db)
    cg.build_project("app", root)
    facts = [
        {"fact_id": "f1", "entity_id": "project:app/pkg/core.py", "predicate": "owner", "value": "Platform"},
        {"fact_id": "f2", "entity_id": "project:app/Engine", "predicate": "decision", "value": "stateless"},
    ]
    assert cg.link_claims("app", facts) >= 2
    imp = cg.impact("app", "pkg/core.py", facts_by_id={f["fact_id"]: f for f in facts})
    assert {f["fact_id"] for f in imp.linked_facts} == {"f1", "f2"}
    assert "graph LR" in cg.export("app", "mermaid")
    assert "<graphml" in cg.export("app", "graphml")
    assert '"nodes"' in cg.export("app", "json")


def test_src_layout_and_cli_graph_commands(tmp_path: Path, monkeypatch, capsys):
    ws = init_workspace(tmp_path, "srcws")
    proj = tmp_path / "svc"
    (proj / "src" / "svc").mkdir(parents=True)
    (proj / "tests").mkdir()
    (proj / "src" / "svc" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "src" / "svc" / "db.py").write_text("def connect():\n    return True\n", encoding="utf-8")
    (proj / "tests" / "test_db.py").write_text("from svc.db import connect\n", encoding="utf-8")
    (proj / "pyproject.toml").write_text('[project]\nname = "svc"\n', encoding="utf-8")

    monkeypatch.chdir(proj)
    assert cli_main(["init"]) == 0
    capsys.readouterr()

    # Incremental build right after init skips unchanged files
    assert cli_main(["graph", "build"]) == 0
    inc_stats = json.loads(capsys.readouterr().out)
    assert inc_stats["files_parsed"] == 0

    # Explicit --rebuild re-parses all 3 files
    assert cli_main(["graph", "build", "--rebuild"]) == 0
    build_stats = json.loads(capsys.readouterr().out)
    assert build_stats["files_parsed"] == 3

    assert cli_main(["graph", "impact", "src/svc/db.py"]) == 0
    impact_out = json.loads(capsys.readouterr().out)
    assert "tests/test_db.py" in impact_out["related_tests"]

    assert cli_main(["graph", "explain", "src/svc/db.py"]) == 0
    explain_out = json.loads(capsys.readouterr().out)
    assert "tests/test_db.py" in explain_out["tested_by"]

    monkeypatch.chdir(ws.root)
    assert cli_main(["graph", "export", "--project", "svc", "--format", "mermaid"]) == 0
    assert "graph LR" in capsys.readouterr().out


def test_codegraph_proximity_surfaces_facts_in_get_context(tmp_path: Path):
    from memorymesh.context.builder import build_context
    from memorymesh.core.engine import MemoryMesh
    from memorymesh.core.events import Role, SourceClass
    from memorymesh.locate import locate
    from memorymesh.scan.init import InitOptions, init_project

    ws = init_workspace(tmp_path, "proxws")
    proj = tmp_path / "app"
    (proj / "pkg").mkdir(parents=True)
    (proj / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (proj / "pkg" / "core.py").write_text("def core_fn():\n    return 1\n", encoding="utf-8")
    (proj / "pkg" / "service.py").write_text("from pkg.core import core_fn\n", encoding="utf-8")
    (proj / "pyproject.toml").write_text('[project]\nname = "app"\n', encoding="utf-8")

    init_project(InitOptions(path=proj, project_id="app"))
    mm = MemoryMesh(ws.db_path)
    try:
        mm.remember(
            subject="project:app/pkg/core.py",
            predicate="invariant",
            value="Must remain lock-free under high throughput",
            quote="Must remain lock-free under high throughput in pkg/core.py",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            role=Role.USER,
        )
        cg = CodeGraphStore(ws.db_path)
        cg.build_project("app", proj)
        cg.link_claims("app", mm.store.list_facts())
    finally:
        mm.close()

    loc = locate(path=proj, env={})
    # Query mentions pkg/service.py (imports pkg/core.py); 1-hop codegraph proximity surfaces core.py's invariant
    ctx = build_context(loc, query="refactor pkg/service.py", budget_tokens=2000)
    assert "lock-free under high throughput" in ctx.text


def test_flat_package_root_imports_and_no_scope_prefix_false_links(tmp_path: Path):
    pkg = tmp_path / "mypkg"
    (pkg / "core").mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core" / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "core" / "engine.py").write_text("class MyPkg:\n    pass\n", encoding="utf-8")
    (pkg / "cli.py").write_text("from mypkg.core.engine import MyPkg\n", encoding="utf-8")

    db = tmp_path / "flat.db"
    ProjectRegistry(db).register(Project("mypkg", "MyPkg", "mypkg"))
    cg = CodeGraphStore(db)
    cg.build_project("mypkg", pkg)

    # Scope prefix 'project:mypkg/' must NOT falsely match class 'MyPkg'
    facts = [
        {"fact_id": "f_dep", "entity_id": "project:mypkg/dep.main:httpx", "predicate": "dependency_spec", "value": ">=0.27"},
        {"fact_id": "f_real", "entity_id": "project:mypkg/MyPkg", "predicate": "decision", "value": "stateless"},
    ]
    cg.link_claims("mypkg", facts)
    imp = cg.impact("mypkg", "core/engine.py")
    assert "cli.py" in imp.direct_importers
    assert [lf["fact_id"] for lf in imp.linked_facts] == ["f_real"]


def test_monorepo_subdirectory_source_roots_and_isolation(tmp_path: Path):
    """Monorepo subproject roots like backend/ resolve `from app...` without colliding across services."""
    repo = tmp_path / "major"
    (repo / "backend" / "app" / "models").mkdir(parents=True)
    (repo / "backend" / "app" / "routes").mkdir(parents=True)
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "worker" / "app" / "models").mkdir(parents=True)

    (repo / "backend" / "requirements.txt").write_text("flask\n", encoding="utf-8")
    (repo / "backend" / "app" / "__init__.py").write_text(
        "from app.models.ai_documents import AIDocument\n\ndef create_app():\n    return AIDocument()\n",
        encoding="utf-8",
    )
    (repo / "backend" / "app" / "models" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "backend" / "app" / "models" / "ai_documents.py").write_text(
        "class AIDocument:\n    pass\n",
        encoding="utf-8",
    )
    (repo / "backend" / "app" / "routes" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "backend" / "app" / "routes" / "docs.py").write_text(
        "from app.models import ai_documents\n\ndef get_doc():\n    return ai_documents.AIDocument()\n",
        encoding="utf-8",
    )
    (repo / "backend" / "run.py").write_text(
        "from app import create_app\napp = create_app()\n",
        encoding="utf-8",
    )
    (repo / "backend" / "tests" / "test_docs.py").write_text(
        "from app.routes.docs import get_doc\n\ndef test_doc():\n    assert get_doc() is not None\n",
        encoding="utf-8",
    )

    # Second service with identically named app/models/ai_documents.py must remain isolated
    (repo / "worker" / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "worker" / "app" / "models" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "worker" / "app" / "models" / "ai_documents.py").write_text(
        "class WorkerDoc:\n    pass\n",
        encoding="utf-8",
    )
    (repo / "worker" / "main.py").write_text(
        "from app.models.ai_documents import WorkerDoc\n",
        encoding="utf-8",
    )

    db = tmp_path / "mono.db"
    ProjectRegistry(db).register(Project("major", "Major", "major"))
    cg = CodeGraphStore(db)
    cg.build_project("major", repo)

    imp_models = cg.impact("major", "backend/app/models/ai_documents.py")
    assert set(imp_models.direct_importers) == {
        "backend/app/__init__.py",
        "backend/app/routes/docs.py",
    }
    assert set(imp_models.transitive_importers) == {
        "backend/app/__init__.py",
        "backend/app/routes/docs.py",
        "backend/run.py",
        "backend/tests/test_docs.py",
    }
    assert "worker/main.py" not in imp_models.direct_importers
    assert "backend/tests/test_docs.py" in imp_models.related_tests

    imp_app = cg.impact("major", "backend/app/__init__.py")
    assert "backend/run.py" in imp_app.direct_importers

    imp_worker = cg.impact("major", "worker/app/models/ai_documents.py")
    assert imp_worker.direct_importers == ("worker/main.py",)


def test_pyproject_pythonpath_claim_linking_and_codebase_extractor(tmp_path: Path):
    """Root pyproject.toml pythonpath=['backend'] resolves imports in CodeGraphStore & CodebaseExtractor."""
    from memorymesh.codebase.extractor import CodebaseExtractor
    from memorymesh.codebase.scanner import CodebaseScanner

    repo = tmp_path / "nexlab"
    (repo / "backend" / "app" / "models").mkdir(parents=True)
    (repo / "pyproject.toml").write_text('[tool.pytest.ini_options]\npythonpath = ["backend"]\n', encoding="utf-8")
    (repo / "backend" / "app" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "backend" / "app" / "models" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "backend" / "app" / "models" / "ai_documents.py").write_text(
        "class DocumentChunk:\n    pass\n",
        encoding="utf-8",
    )
    (repo / "backend" / "agent.py").write_text(
        "from app.models.ai_documents import DocumentChunk\n\ndef run():\n    return DocumentChunk()\n",
        encoding="utf-8",
    )

    db = tmp_path / "pp.db"
    ProjectRegistry(db).register(Project("nexlab", "NexLab", "nexlab"))
    cg = CodeGraphStore(db)
    cg.build_project("nexlab", repo)
    facts = [
        {
            "fact_id": "f_chunk",
            "entity_id": "project:nexlab/DocumentChunk",
            "predicate": "rag_model",
            "value": "bge-small in app.models.ai_documents",
            "quote": "DocumentChunk defined in app.models.ai_documents",
        }
    ]
    assert cg.link_claims("nexlab", facts) >= 1
    imp = cg.impact("nexlab", "backend/app/models/ai_documents.py", facts_by_id={f["fact_id"]: f for f in facts})
    assert "backend/agent.py" in imp.direct_importers
    assert any(lf["fact_id"] == "f_chunk" for lf in imp.linked_facts)

    scanned = CodebaseScanner(include_docs=False, include_polyglot=False).scan(repo)
    extracted = CodebaseExtractor(use_graphify_polyglot=False).extract_batch(scanned.added)
    agent_ext = next(e for e in extracted if e.rel_path == "backend/agent.py")
    assert any(
        c.predicate == "imports_module" and c.value == "code:module:backend.app.models.ai_documents"
        for c in agent_ext.claims
    ), agent_ext.claims

