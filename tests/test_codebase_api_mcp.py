"""Codebase indexing, REST API smoke, MCP tool surface, latency."""

from __future__ import annotations

import time


def test_init_codebase_and_analyze(mm, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "import os\ndef hello():\n    return 'hi'\nclass Foo:\n    pass\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname="demo"\nversion="0.1.0"\n')
    res = mm.init_codebase(root_path=str(tmp_path))
    assert res["files_added"] >= 2
    assert res["claims_emitted"] > 0
    ag = mm.analyze_graph()
    assert ag["summary"]["total_nodes"] > 0


def test_rest_api_smoke(mm):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from memorymesh.web_api import create_web_router

    mm.remember(subject="CampusConnect", predicate="framework", value="FastAPI",
                quote="q", source_id="s", source_class="DOCUMENT", agent_id="admin@local")
    app = FastAPI()
    app.include_router(create_web_router(mm, ":memory:"))
    client = TestClient(app)
    for path in ["/api/overview", "/api/projects", "/api/facts", "/api/disputes", "/api/mode"]:
        resp = client.get(path)
        assert resp.status_code == 200, f"{path} -> {resp.status_code}"


def test_mcp_tool_count():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    server_src = (root / "mcp_server" / "server.py").read_text()
    ws_src = (root / "mcp_server" / "workspace_tools.py").read_text()
    n_server = len(re.findall(r"@server\.tool", server_src))
    # Workspace tools register via mcp.tool(...) in a list.
    n_ws = ws_src.count("get_context,") + ws_src.count("project_status,")  # list members
    # Count the tools list explicitly.
    tools_block = ws_src[ws_src.index("tools = ["):ws_src.index("for fn in tools:")]
    n_ws = len([l for l in tools_block.splitlines() if l.strip() and not l.strip().startswith("#")])
    assert n_server + n_ws >= 20, f"expected >=20 MCP tools, got {n_server}+{n_ws}"


def test_recall_latency_p95(mm):
    for i in range(50):
        mm.remember(subject=f"E{i}", predicate="framework", value="FastAPI",
                    quote="q", source_id="s", source_class="DOCUMENT", agent_id="admin@local")
    times = []
    for _ in range(20):
        t0 = time.perf_counter()
        mm.recall(subject="E0", predicate="framework")
        times.append((time.perf_counter() - t0) * 1000)
    times.sort()
    p95 = times[int(len(times) * 0.95)]
    assert p95 < 50, f"recall p95 too slow: {p95:.2f}ms"
