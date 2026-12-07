"""Tests for memorymesh.context.builder and memorymesh.context.reader."""
from __future__ import annotations

from pathlib import Path

from memorymesh.cli import main as cli_main
from memorymesh.context.builder import (
    Inputs,
    build_context,
    profile_lines,
    rank_facts,
    render,
    short_subject,
)
from memorymesh.context.reader import (
    Dispute,
    Fact,
    normalize_beliefs,
    normalize_disputes,
)
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import Role, SourceClass
from memorymesh.locate import locate
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.tokens import estimate_tokens
from memorymesh.workspace import add_project, init_workspace
from memorymesh.registry import ProjectRegistry


def inp(**kw):
    base = dict(
        project_id="api",
        workspace_id="ws",
        initialised=True,
        last_scan_at="2025-01-01T00:00:00Z",
        last_commit="abcdef123456",
        head="abcdef123456",
    )
    base.update(kw)
    return Inputs(**base)


def facts(n: int):
    return [
        Fact(
            f"project:api/s{i}",
            "decision",
            f"value {i} " + "x" * 80,
            0.9,
            "2025-01-01T00:00:00Z",
        )
        for i in range(n)
    ]


def test_budget_is_a_hard_cap():
    i = inp(
        facts=facts(200),
        pending=[f"- [r{k}] re-read doc {k}" for k in range(50)],
        findings=[
            {"predicate": "dependency_spec", "local": f"dep.main:pkg{k}", "value": ">=1"}
            for k in range(80)
        ],
    )
    for budget in (200, 400, 1500, 4000):
        r = render(i, budget)
        assert r.tokens <= max(200, budget) and estimate_tokens(r.text) == r.tokens


def test_header_stale_and_uninitialised():
    assert "STALE" in render(inp(head="ffffffff0000"), 800).text
    assert "not been scanned" in render(inp(initialised=False), 800).text


def test_priority_and_omission_markers():
    r = render(inp(facts=facts(100), pending=["- [r1] re-read README.md"]), 500)
    assert r.text.index("Needs your attention") < r.text.index("Remembered facts")
    assert r.omitted.get("facts", 0) > 0 and "more)" in r.text


def test_profile_lines():
    lines = profile_lines(
        [
            {"predicate": "python_requires", "local": "pyproject", "value": ">=3.11"},
            {"predicate": "dependency_spec", "local": "dep.main:flask", "value": ">=2"},
            {"predicate": "dependency_spec", "local": "dep.main:requests", "value": "true"},
            {"predicate": "tool_configured", "local": "tool:ruff", "value": "true"},
        ]
    )
    assert "- python: >=3.11" in lines
    assert "- deps: flask>=2, requests" in lines
    assert "- tools: ruff" in lines


def test_query_mode_puts_facts_before_profile():
    i = inp(
        query="auth",
        facts=facts(2),
        findings=[{"predicate": "project_name", "value": "api", "local": "x"}],
    )
    t = render(i, 1000).text
    assert t.index("Remembered facts") < t.index("Project profile")


def test_ranking_prefers_confident_and_recent():
    a = Fact("s", "p", "old-low", 0.4, "2020-01-01T00:00:00Z")
    b = Fact("s", "p", "new-high", 0.9, "2030-01-01T00:00:00Z")
    assert rank_facts([a, b])[0].value == "new-high"


def test_normalisers_accept_dicts_and_objects():
    class O:
        subject, predicate, value, confidence = "s", "p", "v", 0.5

    got = normalize_beliefs(
        {
            "primary_beliefs": [
                O(),
                {
                    "claim": {"subject": "s2", "predicate": "p2", "value": 3},
                    "confidence": "0.7",
                },
            ]
        }
    )
    assert [(f.subject, f.value, f.confidence) for f in got] == [
        ("s", "v", 0.5),
        ("s2", "3", 0.7),
    ]
    d = normalize_disputes(
        [{"claims": [{"entity": "s", "predicate": "p", "value": "a"}, "b"], "id": "d1"}]
    )
    assert d == [Dispute("s", "p", ("a", "b"), "d1")]


def test_short_subject():
    assert short_subject("project:api/db/host") == "db/host"
    assert short_subject("project:api") == "<root>"
    assert short_subject("legacy") == "legacy"


def test_real_engine_gather_scope_disputes_and_probe(tmp_path: Path, monkeypatch, capsys):
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    ws = init_workspace(ws_root, "demo")
    api = ws_root / "api"
    web = ws_root / "web"
    api.mkdir()
    web.mkdir()
    (api / "pyproject.toml").write_text(
        '[project]\nname = "api"\nrequires-python = ">=3.11"\ndependencies = ["fastapi>=0.110"]\n',
        encoding="utf-8",
    )
    (web / "pyproject.toml").write_text('[project]\nname = "web"\n', encoding="utf-8")

    reg = ProjectRegistry(ws.db_path)
    reg.register(add_project(ws, api))
    reg.register(add_project(ws, web))

    init_project(InitOptions(path=api, project_id="api"))
    init_project(InitOptions(path=web, project_id="web"))

    mm = MemoryMesh(ws.db_path)
    try:
        # Project-specific user facts + workspace shared convention + equal-trust dispute inside api
        mm.remember(
            subject="project:api/database",
            predicate="architecture_note",
            value="PostgreSQL 16 primary",
            quote="PostgreSQL 16 primary for api",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            role=Role.USER,
            occurred_at="2026-06-01T00:00:00Z",
        )
        mm.remember(
            subject="project:web/framework",
            predicate="architecture_note",
            value="Next.js App Router",
            quote="Next.js App Router for web",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            role=Role.USER,
            occurred_at="2026-06-01T00:00:00Z",
        )
        mm.remember(
            subject="workspace:demo/style",
            predicate="design_note",
            value="Ruff line-length 100",
            quote="Ruff line-length 100 across workspace",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            role=Role.USER,
            occurred_at="2026-06-01T00:00:00Z",
        )
        # Equal-trust same-time conflict inside project:api -> DISPUTED
        mm.remember(
            subject="project:api/cache",
            predicate="framework",
            value="Redis cluster",
            quote="Redis cluster for cache",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            role=Role.USER,
            occurred_at="2026-06-02T00:00:00Z",
        )
        mm.remember(
            subject="project:api/cache",
            predicate="framework",
            value="Valkey standalone",
            quote="Valkey standalone for cache",
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="codex-cli@laptop",
            role=Role.USER,
            occurred_at="2026-06-02T00:00:00Z",
        )
    finally:
        mm.close()

    loc_api = locate(path=api, env={})
    ctx_api = build_context(loc_api, budget_tokens=2000, scope="project")
    assert "fastapi>=0.110" in ctx_api.text
    assert "PostgreSQL 16 primary" in ctx_api.text
    assert "Ruff line-length 100" in ctx_api.text
    assert "Open disputes" in ctx_api.text
    assert "Redis cluster" in ctx_api.text
    assert "Valkey standalone" in ctx_api.text
    assert " vs " in ctx_api.text
    assert "Next.js App Router" not in ctx_api.text

    ctx_q = build_context(loc_api, query="PostgreSQL", budget_tokens=1500, scope="project")
    assert "PostgreSQL 16 primary" in ctx_q.text
    assert "Next.js App Router" not in ctx_q.text
    assert ctx_q.tokens <= 1500

    ctx_all = build_context(loc_api, budget_tokens=2500, scope="all")
    assert "Next.js App Router" in ctx_all.text

    # CLI context + context --probe
    monkeypatch.chdir(api)
    assert cli_main(["context", "--budget", "300"]) == 0
    captured = capsys.readouterr()
    assert "Project profile" in captured.out
    assert cli_main(["context", "--probe"]) == 0
    probe_out = capsys.readouterr().out
    assert "MemoryMesh.recall(" in probe_out
    assert "ProjectRegistry.get_findings(" in probe_out
