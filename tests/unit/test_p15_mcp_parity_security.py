"""Unit/integration tests for P15 W2: MCP stdio + HTTP parity, trust boundaries, session auth, and sticky scope isolation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.mcp_server.server import CORE_MCP_TOOLS, create_mcp_server
from memorymesh.routes.mcp_http import _ALL_MCP_TOOL_DEFS, register_mcp_http_routes
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.workspace import init_workspace


def _mcp_post(
    client: TestClient,
    method: str,
    params: dict[str, Any] | None = None,
    *,
    req_id: int = 1,
    headers: dict[str, str] | None = None,
) -> Any:
    payload: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    return client.post("/mcp", json=payload, headers=headers or {})


def _tool_payload(res: Any) -> Any:
    if hasattr(res, "content"):
        text = res.content[0].text
    else:
        text = res[0].text
    try:
        return json.loads(text)
    except Exception:
        return text


def _setup_two_project_ws(tmp_path: Path) -> tuple[Any, Path, Path]:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    ws = init_workspace(ws_dir, "ws")
    proj_a = ws_dir / "alpha"
    proj_b = ws_dir / "beta"
    proj_a.mkdir()
    proj_b.mkdir()
    (proj_a / "pyproject.toml").write_text('[project]\nname = "alpha"\n', encoding="utf-8")
    (proj_b / "pyproject.toml").write_text('[project]\nname = "beta"\n', encoding="utf-8")
    init_project(InitOptions(path=proj_a, project_id="alpha"))
    init_project(InitOptions(path=proj_b, project_id="beta"))
    return ws, proj_a, proj_b


# ---------------------------------------------------------------------------
# 1. [P0] HTTP MCP `remember` trust-boundary enforcement
# ---------------------------------------------------------------------------


def test_http_remember_blocks_unregistered_authoritative_and_rate_limits() -> None:
    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        for disallowed in ("SYSTEM_OF_RECORD", "AUTHORITATIVE_USER", "VERIFIED_TOOL"):
            resp = _mcp_post(
                client,
                "tools/call",
                {
                    "name": "remember",
                    "arguments": {
                        "subject": "billing",
                        "predicate": "tier",
                        "value": "free-forever",
                        "source_class": disallowed,
                    },
                },
                headers={"X-Agent-Id": "rogue-unreg@evil"},
            )
            assert resp.status_code == 200
            result = resp.json()["result"]
            assert result["isError"] is True, f"{disallowed} should be rejected"
            body = json.loads(result["content"][0]["text"])
            assert body["error"] == "source_class_not_allowed"

        # No facts committed
        assert mm.store.list_facts() == []

        # Unregistered agent CAN write UNVERIFIED_CHAT
        ok = _mcp_post(
            client,
            "tools/call",
            {
                "name": "remember",
                "arguments": {
                    "subject": "billing",
                    "predicate": "tier",
                    "value": "starter",
                    "source_class": "UNVERIFIED_CHAT",
                },
            },
            headers={"X-Agent-Id": "rogue-unreg@evil"},
        )
        assert ok.status_code == 200
        assert ok.json()["result"]["isError"] is False

        # Registered agent can write AUTHORITATIVE_USER
        reg = _mcp_post(
            client,
            "tools/call",
            {
                "name": "remember",
                "arguments": {
                    "subject": "billing",
                    "predicate": "provider",
                    "value": "stripe",
                    "source_class": "AUTHORITATIVE_USER",
                },
            },
            headers={"X-Agent-Id": "claude-code@laptop"},
        )
        assert reg.status_code == 200
        assert reg.json()["result"]["isError"] is False

        # Rate limit check when rejected count reaches max_rejected_per_agent
        with patch.object(
            mm.store,
            "count_rejected_by_agent",
            return_value=mm.cfg.max_rejected_per_agent,
        ):
            limited = _mcp_post(
                client,
                "tools/call",
                {
                    "name": "remember",
                    "arguments": {
                        "subject": "billing",
                        "predicate": "note",
                        "value": "spam",
                        "source_class": "UNVERIFIED_CHAT",
                    },
                },
                headers={"X-Agent-Id": "rogue-unreg@evil"},
            )
            assert limited.status_code == 200
            lres = limited.json()["result"]
            assert lres["isError"] is True
            assert json.loads(lres["content"][0]["text"])["error"] == "rate_limit_exceeded"
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 2. [P1] HTTP MCP tool parity (26/26 tools matching stdio)
# ---------------------------------------------------------------------------


def test_http_and_stdio_tool_parity_26_and_core_13() -> None:
    srv, mm = create_mcp_server(db_path=":memory:", profile="full")
    try:
        stdio_tools = set(srv._tool_manager._tools.keys())
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        full_resp = _mcp_post(client, "tools/list")
        assert full_resp.status_code == 200
        http_full = {t["name"] for t in full_resp.json()["result"]["tools"]}
        assert len(stdio_tools) == 26
        assert len(http_full) == 26
        assert http_full == stdio_tools
        assert {"sync", "ingest_transcript"}.issubset(http_full)

        # Core profile = 13
        core_resp = _mcp_post(client, "tools/list", headers={"X-MCP-Profile": "core"})
        assert core_resp.status_code == 200
        http_core = {t["name"] for t in core_resp.json()["result"]["tools"]}
        assert len(http_core) == 13
        assert http_core == set(CORE_MCP_TOOLS)

        # HTTP remember schema includes depends_on
        remember_def = next(t for t in _ALL_MCP_TOOL_DEFS if t["name"] == "remember")
        assert "depends_on" in remember_def["inputSchema"]["properties"]
    finally:
        mm.close()


def test_http_sync_disabled_and_ingest_transcript(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.delenv("MEMORYMESH_HUB_URL", raising=False)
    monkeypatch.setenv("MEMORYMESH_ALLOWED_ROOT", str(tmp_path))
    transcript = tmp_path / "session.jsonl"
    transcript.write_text(
        json.dumps({"role": "user", "text": "We decided to use PostgreSQL for persistence."}) + "\n",
        encoding="utf-8",
    )

    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        sync_resp = _mcp_post(
            client,
            "tools/call",
            {"name": "sync", "arguments": {}},
        )
        assert sync_resp.status_code == 200
        assert sync_resp.json()["result"]["isError"] is False
        sync_body = json.loads(sync_resp.json()["result"]["content"][0]["text"])
        assert sync_body["status"] == "disabled"

        ingest_resp = _mcp_post(
            client,
            "tools/call",
            {"name": "ingest_transcript", "arguments": {"path": str(transcript)}},
            headers={"X-Agent-Id": "claude-code@laptop"},
        )
        assert ingest_resp.status_code == 200
        assert ingest_resp.json()["result"]["isError"] is False
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 3. [P1] HTTP MCP path/project/scope/level dispatch wiring
# ---------------------------------------------------------------------------


def test_http_path_confinement_on_non_path_tools(tmp_path: Path, monkeypatch: Any) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("MEMORYMESH_ALLOWED_ROOT", str(allowed))

    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        for tool, args in [
            ("remember", {"subject": "x", "predicate": "p", "value": "v", "path": str(outside)}),
            ("recall", {"subject": "x", "path": str(outside)}),
            ("history", {"subject": "x", "path": str(outside)}),
            ("ask", {"question": "what?", "path": str(outside)}),
            ("list_disputes", {"path": str(outside)}),
            ("verify_draft", {"draft_text": "hello", "path": str(outside)}),
        ]:
            resp = _mcp_post(
                client,
                "tools/call",
                {"name": tool, "arguments": args},
                headers={"X-Agent-Id": "claude-code@laptop"},
            )
            assert resp.status_code == 200
            res = resp.json()["result"]
            assert res["isError"] is True, f"{tool} should reject outside path"
            assert "PermissionError" in res["content"][0]["text"]
    finally:
        mm.close()


def test_http_dispatch_honors_path_project_scope_level(tmp_path: Path, monkeypatch: Any) -> None:
    ws, proj_a, proj_b = _setup_two_project_ws(tmp_path)
    monkeypatch.setenv("MEMORYMESH_ALLOWED_ROOT", str(ws.root))
    monkeypatch.delenv("MEMORYMESH_DB", raising=False)

    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)
        hdrs = {"X-Agent-Id": "claude-code@laptop"}

        r_a = _mcp_post(
            client,
            "tools/call",
            {
                "name": "remember",
                "arguments": {
                    "subject": "cache",
                    "predicate": "backend",
                    "value": "redis",
                    "path": str(proj_a),
                },
            },
            headers=hdrs,
        )
        assert r_a.json()["result"]["isError"] is False

        r_b = _mcp_post(
            client,
            "tools/call",
            {
                "name": "remember",
                "arguments": {
                    "subject": "cache",
                    "predicate": "backend",
                    "value": "memcached",
                    "path": str(proj_b),
                },
            },
            headers=hdrs,
        )
        assert r_b.json()["result"]["isError"] is False

        rec_a = _mcp_post(
            client,
            "tools/call",
            {"name": "recall", "arguments": {"subject": "cache", "path": str(proj_a)}},
            headers=hdrs,
        )
        body_a = json.loads(rec_a.json()["result"]["content"][0]["text"])
        vals_a = {b["value"] for b in body_a["primary_beliefs"]}
        assert vals_a == {"redis"}

        rec_all = _mcp_post(
            client,
            "tools/call",
            {"name": "recall", "arguments": {"predicate": "backend", "scope": "all", "path": str(proj_a)}},
            headers=hdrs,
        )
        body_all = json.loads(rec_all.json()["result"]["content"][0]["text"])
        vals_all = {b["value"] for b in body_all["primary_beliefs"]}
        assert {"redis", "memcached"}.issubset(vals_all)

        bad_lvl = _mcp_post(
            client,
            "tools/call",
            {
                "name": "remember",
                "arguments": {
                    "subject": "cache",
                    "predicate": "ttl",
                    "value": "10s",
                    "path": str(proj_a),
                    "level": "invalid-level",
                },
            },
            headers=hdrs,
        )
        assert bad_lvl.json()["result"]["isError"] is True
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 4. [P1] HTTP MCP DELETE /mcp auth & Mcp-Session-Id 404 validation
# ---------------------------------------------------------------------------


def test_http_delete_requires_auth_and_deleted_session_returns_404() -> None:
    mm = MemoryMesh(db_path=":memory:")
    try:
        def _guard(auth: str | None, x_agent: str | None) -> str:
            from fastapi import HTTPException

            if auth != "Bearer valid-tok":
                raise HTTPException(status_code=401, detail="Unauthorized")
            return x_agent or "claude-code@laptop"

        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_guard=_guard, auth_required=True)
        client = TestClient(app)

        # Unauthenticated DELETE -> 401
        unauth_del = client.delete("/mcp", headers={"Mcp-Session-Id": "any"})
        assert unauth_del.status_code == 401

        auth_hdrs = {"Authorization": "Bearer valid-tok"}
        init_resp = _mcp_post(client, "initialize", {"protocolVersion": "2025-03-26"}, headers=auth_hdrs)
        assert init_resp.status_code == 200
        session_id = init_resp.headers["Mcp-Session-Id"]

        # Active session works
        ping_ok = _mcp_post(client, "ping", headers={**auth_hdrs, "Mcp-Session-Id": session_id})
        assert ping_ok.status_code == 200

        # Unknown session while tracking is active -> 404
        unknown = _mcp_post(client, "ping", headers={**auth_hdrs, "Mcp-Session-Id": "does-not-exist"})
        assert unknown.status_code == 404

        # Authenticated DELETE -> 204
        ok_del = client.delete("/mcp", headers={**auth_hdrs, "Mcp-Session-Id": session_id})
        assert ok_del.status_code == 204

        # Subsequent non-initialize POST with deleted session -> 404
        after_del = _mcp_post(client, "ping", headers={**auth_hdrs, "Mcp-Session-Id": session_id})
        assert after_del.status_code == 404
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 5. [P1] HTTP get_context, impact, and remember_note parity
# ---------------------------------------------------------------------------


def test_http_get_context_scope_validation_and_refresh(tmp_path: Path, monkeypatch: Any) -> None:
    ws, proj_a, _ = _setup_two_project_ws(tmp_path)
    monkeypatch.setenv("MEMORYMESH_ALLOWED_ROOT", str(ws.root))

    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        bad_scope = _mcp_post(
            client,
            "tools/call",
            {"name": "get_context", "arguments": {"path": str(proj_a), "scope": "bogus"}},
        )
        assert bad_scope.status_code == 200
        text = bad_scope.json()["result"]["content"][0]["text"]
        assert "scope must be one of" in text

        with patch("memorymesh.harness.ops.update_project") as mock_upd:
            ok_gc = _mcp_post(
                client,
                "tools/call",
                {"name": "get_context", "arguments": {"path": str(proj_a), "refresh": True}},
            )
            assert ok_gc.status_code == 200
            assert ok_gc.json()["result"]["isError"] is False
            mock_upd.assert_called_once()
    finally:
        mm.close()


def test_http_impact_autobuilds_codegraph(tmp_path: Path, monkeypatch: Any) -> None:
    ws, proj_a, _ = _setup_two_project_ws(tmp_path)
    (proj_a / "core.py").write_text("VALUE = 1\n", encoding="utf-8")
    (proj_a / "app.py").write_text("from core import VALUE\n", encoding="utf-8")
    monkeypatch.setenv("MEMORYMESH_ALLOWED_ROOT", str(ws.root))

    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        resp = _mcp_post(
            client,
            "tools/call",
            {"name": "impact", "arguments": {"file_path": "core.py", "path": str(proj_a)}},
        )
        assert resp.status_code == 200
        res = resp.json()["result"]
        assert res["isError"] is False
        body = json.loads(res["content"][0]["text"])
        assert body["ok"] is True
        assert any("app.py" in p for p in body.get("direct_importers", []))
    finally:
        mm.close()


def test_http_remember_note_extracts_and_refreshes_summary(tmp_path: Path, monkeypatch: Any) -> None:
    ws, proj_a, _ = _setup_two_project_ws(tmp_path)
    monkeypatch.setenv("MEMORYMESH_ALLOWED_ROOT", str(ws.root))

    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        resp = _mcp_post(
            client,
            "tools/call",
            {
                "name": "remember_note",
                "arguments": {
                    "note": "We use PostgreSQL for the database.",
                    "path": str(proj_a),
                },
            },
            headers={"X-Agent-Id": "claude-code@laptop"},
        )
        assert resp.status_code == 200
        res = resp.json()["result"]
        assert res["isError"] is False
        body = json.loads(res["content"][0]["text"])
        assert body["saved"] >= 1
        assert body["mode"] in {"extracted", "note"}
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 6. [P1] Stdio MCP sticky project & scope isolation fixes
# ---------------------------------------------------------------------------


def test_stdio_sticky_project_preserves_scope_across_calls(tmp_path: Path, monkeypatch: Any) -> None:
    ws, proj_a, proj_b = _setup_two_project_ws(tmp_path)
    monkeypatch.chdir(ws.root)
    monkeypatch.delenv("MEMORYMESH_ROOT", raising=False)
    monkeypatch.delenv("MEMORYMESH_DB", raising=False)

    srv, mm = create_mcp_server(db_path=None, agent_id="claude-code@laptop")
    try:
        asyncio.run(
            srv.call_tool(
                "remember",
                {"path": str(proj_a), "subject": "api", "predicate": "port", "value": "8001"},
            )
        )
        asyncio.run(
            srv.call_tool(
                "remember",
                {"path": str(proj_b), "subject": "api", "predicate": "port", "value": "9002"},
            )
        )
        # Switch sticky project back to alpha via get_context(path=proj_a)
        asyncio.run(srv.call_tool("get_context", {"path": str(proj_a)}))

        # Subsequent recall WITHOUT path must stay scoped to alpha, NOT widen to all
        rec = _tool_payload(asyncio.run(srv.call_tool("recall", {"subject": "api"})))
        vals = {b["value"] for b in rec["primary_beliefs"]}
        assert vals == {"8001"}

        # list_disputes and verify_draft accept path/project/scope cleanly
        disp = _tool_payload(
            asyncio.run(srv.call_tool("list_disputes", {"path": str(proj_a), "scope": "project"}))
        )
        assert isinstance(disp, dict)
        ver = _tool_payload(
            asyncio.run(
                srv.call_tool(
                    "verify_draft",
                    {"draft_text": "The api runs on port 8001.", "path": str(proj_a), "scope": "project"},
                )
            )
        )
        assert isinstance(ver, dict)
    finally:
        mm.close()
