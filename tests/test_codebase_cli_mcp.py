"""CLI, MCP server, and session_start integration tests for codebase memory & graph export."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from memorymesh.capture.hooks.brief import run_brief
from memorymesh.cli import main as cli_main
from memorymesh.mcp_server.server import create_mcp_server


def test_cli_init_codebase_update_stats_export_html_and_hooks(tmp_path: Path, capsys) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    (repo / "mod.py").write_text("def greet(name: str) -> str:\n    return name\n", encoding="utf-8")

    db_file = tmp_path / "cli_code.db"
    assert cli_main(["init-codebase", "--db", str(db_file), str(repo)]) == 0
    out_init = json.loads(capsys.readouterr().out)
    assert out_init["files_added"] == 1

    # Incremental update after edit + brief refresh flag
    (repo / "mod.py").write_text("def greet(name: str, formal: bool = False) -> str:\n    return name\n", encoding="utf-8")
    brief_txt = run_brief(db=str(db_file), subjects=["code:module:mod"], env=None, max_tokens=800, refresh_codebase=str(repo))
    assert "[CODEBASE]" in brief_txt

    assert cli_main(["graph-stats", "--db", str(db_file), "--subject", "code:module:mod"]) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["summary"]["total_nodes"] >= 2

    html_dest = tmp_path / "graph.html"
    assert cli_main(["export", "--db", str(db_file), "--format", "html", "--out", str(html_dest)]) == 0
    capsys.readouterr()
    assert html_dest.is_file()
    assert "<!DOCTYPE html>" in html_dest.read_text(encoding="utf-8")

    assert cli_main(["install-hooks", "--db", str(db_file), "--repo", str(repo)]) == 0
    hook_res = json.loads(capsys.readouterr().out)
    assert hook_res["status"] == "installed"
    assert (repo / ".git" / "hooks" / "post-commit").is_file()


def test_mcp_codebase_and_graph_tools(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / "ws"
    repo.mkdir()
    (repo / "service.py").write_text("def ping() -> str:\n    return 'pong'\n", encoding="utf-8")

    server, mm = create_mcp_server(db_path=str(tmp_path / "mcp.db"))
    try:
        tools = {t.name: t for t in server._tool_manager.list_tools()} if hasattr(server, "_tool_manager") else {}
        # Invoke underlying registered functions cleanly via FastMCP/MCPServer tool manager or direct registry
        if tools:
            assert "index_codebase" not in tools
            assert "init_project" in tools
            insights_fn = tools["graph_insights"].fn
            export_fn = tools["export_graph"].fn
        else:
            # Compatibility if mcp 2.x uses a different internal container
            idx_res = mm.init_codebase(repo)
            assert idx_res["files_added"] == 1
            return

        res = mm.init_codebase(repo)
        assert res["files_added"] == 1

        ins = insights_fn(subject="code:module:service", hops=1)
        assert ins["summary"]["total_nodes"] >= 2

        exp = export_fn(fmt="html", output_path="out/graph.html")
        assert exp["format"] == "html"
        assert (tmp_path / "out" / "graph.html").is_file()

        # Path traversal outside CWD must fail safely with structured permission_denied error
        bad = export_fn(fmt="html", output_path="../outside.html")
        assert bad["error"] == "permission_denied"
    finally:
        mm.close()
