"""Unit tests for Track 1 of P11: Streamable HTTP MCP Endpoint + OAuth 2.0 / PKCE & DCR."""

from __future__ import annotations

import base64
import hashlib
import json
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

from memorymesh.mcp_server.server import CORE_MCP_TOOLS
from memorymesh.sync.hub import create_hub_app


def _pkce_pair(verifier: str = "test-verifier-0123456789abcdefghijklmnopqrstuvwxyz") -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _oauth_flow(client: TestClient, *, hub_token: str | None = None, redirect_uri: str = "http://localhost:3333/callback") -> str:
    reg = client.post(
        "/oauth/register",
        json={"client_name": "Claude Web Test", "redirect_uris": [redirect_uri]},
    )
    assert reg.status_code == 201, reg.text
    client_id = reg.json()["client_id"]
    assert client_id.startswith("mm_client_")
    assert reg.json()["token_endpoint_auth_method"] == "none"

    verifier, challenge = _pkce_pair()
    headers = {"Authorization": f"Bearer {hub_token}"} if hub_token else {}
    auth_resp = client.post(
        "/oauth/authorize",
        data={
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "mcp:read mcp:write",
            "state": "xyz-state",
        },
        headers=headers,
        follow_redirects=False,
    )
    assert auth_resp.status_code == 302, auth_resp.text
    location = auth_resp.headers["location"]
    parsed = urlparse(location)
    qs = parse_qs(parsed.query)
    assert qs["state"] == ["xyz-state"]
    code = qs["code"][0]

    tok_resp = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert tok_resp.status_code == 200, tok_resp.text
    payload = tok_resp.json()
    assert payload["token_type"] == "Bearer"
    assert payload["access_token"].startswith("mm_oauth_")
    return payload["access_token"]


def test_oauth_discovery_metadata() -> None:
    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        pr = client.get("/.well-known/oauth-protected-resource")
        assert pr.status_code == 200
        pr_json = pr.json()
        assert pr_json["resource"].endswith("/mcp")
        assert pr_json["authorization_servers"]
        assert pr_json["bearer_methods_supported"] == ["header"]
        assert "mcp:read" in pr_json["scopes_supported"]
        assert "mcp:write" in pr_json["scopes_supported"]

        as_meta = client.get("/.well-known/oauth-authorization-server")
        assert as_meta.status_code == 200
        as_json = as_meta.json()
        assert as_json["authorization_endpoint"].endswith("/oauth/authorize")
        assert as_json["token_endpoint"].endswith("/oauth/token")
        assert as_json["registration_endpoint"].endswith("/oauth/register")
        assert as_json["response_types_supported"] == ["code"]
        assert as_json["grant_types_supported"] == ["authorization_code"]
        assert as_json["code_challenge_methods_supported"] == ["S256"]
        assert as_json["token_endpoint_auth_methods_supported"] == ["none"]
    finally:
        mm.close()


def test_oauth_dcr_pkce_flow_and_rejection() -> None:
    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)

        # Invalid redirect_uris rejected
        bad_reg = client.post("/oauth/register", json={"client_name": "Bad", "redirect_uris": ["ftp://evil"]})
        assert bad_reg.status_code == 400

        # Valid DCR
        redirect_uri = "https://claude.ai/api/mcp/auth_callback"
        reg = client.post("/oauth/register", json={"client_name": "Claude", "redirect_uris": [redirect_uri]})
        assert reg.status_code == 201
        client_id = reg.json()["client_id"]

        verifier, challenge = _pkce_pair("good-verifier-0123456789abcdefghijklmnopqrstuvwxyz")

        # GET consent form works and escapes inputs
        form_resp = client.get(
            "/oauth/authorize",
            params={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "abc",
            },
        )
        assert form_resp.status_code == 200
        assert "text/html" in form_resp.headers["content-type"]
        assert "Connect Claude" in form_resp.text

        # Unauthenticated POST /oauth/authorize rejected when auth is required
        unauth = client.post(
            "/oauth/authorize",
            data={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert unauth.status_code == 401

        # Authenticated POST /oauth/authorize issues code
        auth_ok = client.post(
            "/oauth/authorize",
            data={
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "state": "s1",
            },
            headers={"Authorization": "Bearer secret-hub-token"},
            follow_redirects=False,
        )
        assert auth_ok.status_code == 302
        code = parse_qs(urlparse(auth_ok.headers["location"]).query)["code"][0]

        # Wrong verifier rejected and code is consumed (single-use)
        bad_tok = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_verifier": "wrong-verifier",
            },
        )
        assert bad_tok.status_code == 400
        assert bad_tok.json()["error"] == "invalid_grant"

        # Reusing consumed code rejected
        reuse_tok = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_verifier": verifier,
            },
        )
        assert reuse_tok.status_code == 400
    finally:
        mm.close()


def test_mcp_requires_auth_with_www_authenticate() -> None:
    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        resp = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert resp.status_code == 401
        www = resp.headers.get("www-authenticate", "")
        assert "Bearer" in www
        assert "/.well-known/oauth-protected-resource" in www
    finally:
        mm.close()


def test_mcp_streamable_http_full_session_with_oauth_token() -> None:
    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        access_token = _oauth_flow(client, hub_token="secret-hub-token")
        auth_headers = {"Authorization": f"Bearer {access_token}"}

        # initialize
        init_resp = client.post(
            "/mcp",
            headers=auth_headers,
            json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        )
        assert init_resp.status_code == 200, init_resp.text
        session_id = init_resp.headers.get("mcp-session-id")
        assert session_id
        init_result = init_resp.json()["result"]
        assert init_result["protocolVersion"] == "2025-03-26"
        assert init_result["capabilities"] == {"tools": {}}
        assert init_result["serverInfo"]["name"] == "memorymesh"

        # notifications/initialized -> 202 empty
        notif_resp = client.post(
            "/mcp",
            headers={**auth_headers, "Mcp-Session-Id": session_id},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert notif_resp.status_code == 202

        # ping
        ping_resp = client.post(
            "/mcp",
            headers=auth_headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "ping"},
        )
        assert ping_resp.status_code == 200
        assert ping_resp.json()["result"] == {}

        # tools/list (core 13-tool profile)
        core_resp = client.post(
            "/mcp?profile=core",
            headers=auth_headers,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )
        assert core_resp.status_code == 200
        core_tools = core_resp.json()["result"]["tools"]
        assert {t["name"] for t in core_tools} == CORE_MCP_TOOLS
        assert len(core_tools) == 13
        assert all("inputSchema" in t for t in core_tools)

        # tools/list (full profile)
        full_resp = client.post(
            "/mcp?profile=full",
            headers=auth_headers,
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/list"},
        )
        assert full_resp.status_code == 200
        full_tools = full_resp.json()["result"]["tools"]
        assert len(full_tools) > 13

        # tools/call remember_note
        rem_resp = client.post(
            "/mcp",
            headers=auth_headers,
            json={
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {
                    "name": "remember_note",
                    "arguments": {
                        "note": "Primary database is PostgreSQL 16",
                        "subject": "billing-api",
                        "predicate": "database",
                    },
                },
            },
        )
        assert rem_resp.status_code == 200, rem_resp.text
        rem_result = rem_resp.json()["result"]
        assert rem_result["isError"] is False
        rem_data = json.loads(rem_result["content"][0]["text"])
        assert rem_data["saved"] == 1

        # tools/call recall
        rec_resp = client.post(
            "/mcp",
            headers=auth_headers,
            json={
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {
                    "name": "recall",
                    "arguments": {"subject": "billing-api", "predicate": "database"},
                },
            },
        )
        assert rec_resp.status_code == 200, rec_resp.text
        rec_result = rec_resp.json()["result"]
        assert rec_result["isError"] is False
        assert "PostgreSQL 16" in rec_result["content"][0]["text"]

        # GET /mcp metadata
        get_resp = client.get("/mcp")
        assert get_resp.status_code == 200
        assert get_resp.json()["transport"] == "streamable-http"

        # DELETE /mcp session termination
        del_resp = client.delete("/mcp", headers={**auth_headers, "Mcp-Session-Id": session_id})
        assert del_resp.status_code == 204
    finally:
        mm.close()
