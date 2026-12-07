"""Tests for memorymesh.mcp_server.workspace_tools and server integration."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from memorymesh.mcp_server.server import create_mcp_server
from memorymesh.mcp_server.workspace_tools import register_workspace_tools


class FakeMCP:
    def __init__(self):
        self.tools = {}

    def tool(self, name=None, description=None):
        def deco(fn):
            self.tools[name or fn.__name__] = (fn, description)
            return fn

        return deco


def _payload(res):
    if isinstance(res, dict):
        return res
    structured = getattr(res, "structured_content", None)
    if isinstance(structured, dict):
        return structured
    if isinstance(res, tuple) and len(res) == 2 and isinstance(res[1], dict):
        return res[1]
    items = getattr(res, "content", res[0] if isinstance(res, tuple) else res)
    txt = getattr(items[0], "text", None) if items else None
    if txt is None:
        return res
    try:
        return json.loads(txt)
    except ValueError:
        return txt


def test_registers_seven_tools_with_descriptions():
    m = FakeMCP()
    names = register_workspace_tools(m)
    assert set(names) == {
        "get_context",
        "project_status",
        "init_project",
        "update_project",
        "project_pending",
        "impact",
        "verify_project",
    }
    assert all(m.tools[n][1] for n in names)


def test_get_context_without_workspace_tells_agent_what_to_do(tmp_path: Path, monkeypatch):
    monkeypatch.delenv("MEMORYMESH_ROOT", raising=False)
    m = FakeMCP()
    register_workspace_tools(m)
    text = m.tools["get_context"][0](path=str(tmp_path))
    assert "init_project" in text and "create_workspace" in text
    assert m.tools["project_status"][0](path=str(tmp_path))["ok"] is False
    assert "scope" in m.tools["get_context"][0](path=str(tmp_path), scope="nope")


def test_real_mcp_server_workspace_tools_workflow(tmp_path: Path, monkeypatch):
    proj = tmp_path / "svc"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "svc"\nrequires-python = ">=3.11"\ndependencies = ["httpx>=0.27"]\n',
        encoding="utf-8",
    )
    (proj / "README.md").write_text("# Service README\n", encoding="utf-8")

    monkeypatch.setenv("MEMORYMESH_ROOT", str(proj))
    server, mm = create_mcp_server(db_path=str(tmp_path / "server-default.db"))
    try:
        init_res = _payload(
            asyncio.run(
                server.call_tool(
                    "init_project", {"path": str(proj), "create_workspace": True}
                )
            )
        )
        assert init_res["ok"] is True
        assert "README.md" in (init_res.get("enrichment_brief") or "")

        ctx = asyncio.run(server.call_tool("get_context", {"path": str(proj)}))
        ctx_text = str(_payload(ctx))
        assert "httpx>=0.27" in ctx_text

        st = _payload(asyncio.run(server.call_tool("project_status", {"path": str(proj)})))
        assert st["ok"] is True and st["initialised"] is True and st["enrichment_pending"] is True

        ack = _payload(
            asyncio.run(
                server.call_tool(
                    "project_pending", {"path": str(proj), "ack": ["enrichment"]}
                )
            )
        )
        assert ack["ok"] is True and ack["enrichment_cleared"] is True and ack["enrichment_pending"] is False
    finally:
        mm.close()


def test_global_mcp_antigravity_workflow_and_reinit_hint(tmp_path: Path, monkeypatch):
    # Global MCP starts in an unrelated uninitialized cwd without MEMORYMESH_ROOT.
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    monkeypatch.delenv("MEMORYMESH_ROOT", raising=False)
    monkeypatch.delenv("MEMORYMESH_DB", raising=False)

    proj = tmp_path / "repo"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "repo"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    (proj / "README.md").write_text("# Repo\nUses PostgreSQL for persistence.\n", encoding="utf-8")

    server, mm = create_mcp_server(db_path=None, agent_id="antigravity@laptop")
    try:
        init1 = _payload(
            asyncio.run(server.call_tool("init_project", {"path": str(proj), "create_workspace": True}))
        )
        assert init1["ok"] is True
        assert "README.md" in (init1.get("enrichment_brief") or "")

        # Re-running init_project without force returns clear already_initialized hint
        init2 = _payload(
            asyncio.run(server.call_tool("init_project", {"path": str(proj), "create_workspace": True}))
        )
        assert init2["ok"] is True
        assert init2.get("already_initialized") is True
        assert "update_project" in init2.get("hint", "")

        # remember with path writes directly to <proj>/.memorymesh/memory.db, qualifying bare subjects
        rem = _payload(
            asyncio.run(
                server.call_tool(
                    "remember",
                    {
                        "path": str(proj),
                        "subject": "storage",
                        "predicate": "uses",
                        "value": "PostgreSQL",
                        "quote": "Uses PostgreSQL for persistence.",
                    },
                )
            )
        )
        assert rem["fact_status"] == "ACTIVE"
        assert mm.store.list_facts() == []  # startup unrelated DB stayed empty

        rec = _payload(
            asyncio.run(server.call_tool("recall", {"path": str(proj), "subject": "storage"}))
        )
        assert rec["primary_beliefs"][0]["entity"] == "project:repo/storage"
        assert rec["primary_beliefs"][0]["value"] == "PostgreSQL"

        hist = _payload(
            asyncio.run(server.call_tool("history", {"path": str(proj), "subject": "storage"}))
        )
        assert hist["primary_beliefs"][0]["value"] == "PostgreSQL"
    finally:
        mm.close()


def test_mcp_project_isolation_and_fts_sql_pushdown(tmp_path: Path, monkeypatch):
    from memorymesh.scan.init import InitOptions, init_project
    from memorymesh.workspace import init_workspace

    ws = init_workspace(tmp_path, "ws")
    proj_a = tmp_path / "alpha"
    proj_b = tmp_path / "beta"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "pyproject.toml").write_text('[project]\nname = "alpha"\n', encoding="utf-8")
    (proj_b / "pyproject.toml").write_text('[project]\nname = "beta"\n', encoding="utf-8")
    init_project(InitOptions(path=proj_a, project_id="alpha"))
    init_project(InitOptions(path=proj_b, project_id="beta"))

    monkeypatch.chdir(ws.root)
    monkeypatch.delenv("MEMORYMESH_ROOT", raising=False)
    monkeypatch.delenv("MEMORYMESH_DB", raising=False)

    server, mm = create_mcp_server(db_path=None, agent_id="claude-code@laptop")
    try:
        # Insert >50 matching FTS hits into beta so unscoped LIMIT 50 would drop alpha
        for i in range(60):
            r_b = _payload(
                asyncio.run(
                    server.call_tool(
                        "remember",
                        {
                            "path": str(proj_b),
                            "subject": f"worker-{i}",
                            "predicate": "timeout",
                            "value": f"{30 + i}s",
                            "quote": f"worker-{i} timeout deadline {30 + i}s",
                        },
                    )
                )
            )
            assert r_b["fact_status"] == "ACTIVE"

        r_a = _payload(
            asyncio.run(
                server.call_tool(
                    "remember",
                    {
                        "path": str(proj_a),
                        "subject": "gateway",
                        "predicate": "timeout",
                        "value": "5s",
                        "quote": "gateway timeout deadline 5s",
                    },
                )
            )
        )
        assert r_a["fact_status"] == "ACTIVE"

        rec_a = _payload(
            asyncio.run(server.call_tool("recall", {"path": str(proj_a), "query": "deadline"}))
        )
        entities_a = {b["entity"] for b in rec_a["primary_beliefs"]}
        assert "project:alpha/api-gateway" in entities_a
        assert not any(e.startswith("project:beta/") for e in entities_a)

        # Phase 5 MCP impact + verify_project tools work cleanly
        (proj_a / "mod_a.py").write_text("import os\ndef f():\n    return 1\n", encoding="utf-8")
        (proj_a / "test_mod_a.py").write_text("import mod_a\n", encoding="utf-8")
        from memorymesh.codegraph.store import CodeGraphStore

        CodeGraphStore(ws.db_path).build_project("alpha", proj_a)
        imp = _payload(asyncio.run(server.call_tool("impact", {"file_path": "mod_a.py", "path": str(proj_a)})))
        assert imp["ok"] is True
        assert "test_mod_a.py" in imp["related_tests"]

        ver = _payload(asyncio.run(server.call_tool("verify_project", {"path": str(proj_a)})))
        assert ver["ok"] is True
        assert ver["project_id"] == "alpha"
    finally:
        mm.close()
