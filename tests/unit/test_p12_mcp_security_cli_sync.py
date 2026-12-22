"""Unit tests for P12 Track C: CLI scan alias, HTTP MCP OAuth & path security, SyncClient.pull pagination."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from memorymesh import cli
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, iso_utc
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.routes.mcp_http import register_mcp_http_routes
from memorymesh.sync.client import SyncClient
from memorymesh.sync.hub import create_hub_app


def _pkce_pair(verifier: str = "p12-verifier-0123456789abcdefghijklmnopqrstuvwxyz") -> tuple[str, str]:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _issue_oauth_code(
    client: TestClient,
    *,
    redirect_uri: str = "http://localhost:3333/callback",
    scope: str = "mcp:read mcp:write",
    hub_token: str | None = "secret-hub-token",
    verifier: str = "p12-verifier-0123456789abcdefghijklmnopqrstuvwxyz",
) -> tuple[str, str, str]:
    reg = client.post(
        "/oauth/register",
        json={"client_name": "P12 Client", "redirect_uris": [redirect_uri]},
    )
    assert reg.status_code == 201, reg.text
    client_id = reg.json()["client_id"]
    _, challenge = _pkce_pair(verifier)
    headers = {"Authorization": f"Bearer {hub_token}"} if hub_token else {}
    auth_resp = client.post(
        "/oauth/authorize",
        data={
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": scope,
            "state": "st",
        },
        headers=headers,
        follow_redirects=False,
    )
    assert auth_resp.status_code == 302, auth_resp.text
    code = parse_qs(urlparse(auth_resp.headers["location"]).query)["code"][0]
    return client_id, code, verifier


def _exchange_code(
    client: TestClient,
    *,
    client_id: str,
    code: str,
    verifier: str,
    redirect_uri: str = "http://localhost:3333/callback",
) -> str:
    resp = client.post(
        "/oauth/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


# ---------------------------------------------------------------------------
# 1. CLI scan alias & cli_harness help text
# ---------------------------------------------------------------------------


def test_cli_scan_alias_resolves_to_init_command() -> None:
    parser = cli.build_parser()
    args = parser.parse_args(["scan", "/tmp/some-project", "--dry-run", "--json"])
    assert args.path == "/tmp/some-project"
    assert args.dry_run is True
    assert args.json is True
    assert args.func.__name__ == "cmd_init"


def test_cli_harness_full_tools_help_text() -> None:
    parser = cli.build_parser()
    setup_sub = None
    for action in parser._actions:
        if hasattr(action, "choices") and isinstance(action.choices, dict) and "setup" in action.choices:
            setup_sub = action.choices["setup"]
            break
    assert setup_sub is not None
    help_text = " ".join(setup_sub.format_help().split())
    assert "all 26 MCP tools" in help_text
    assert "default 13-tool core profile" in help_text


# ---------------------------------------------------------------------------
# 2. HTTP MCP path confinement & Cloud mode filesystem guard
# ---------------------------------------------------------------------------


def test_mcp_http_path_confinement_blocks_outside_allowed_root(tmp_path: Path, monkeypatch: Any) -> None:
    allowed = tmp_path / "workspace"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setenv("MEMORYMESH_ALLOWED_ROOT", str(allowed))

    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        resp = client.post(
            "/mcp",
            headers={"Authorization": "Bearer secret-hub-token"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "project_status", "arguments": {"path": str(outside)}},
            },
        )
        assert resp.status_code == 200
        result = resp.json()["result"]
        assert result["isError"] is True
        assert "PermissionError" in result["content"][0]["text"]
        assert "workspace root" in result["content"][0]["text"]

        # get_context must NOT swallow PermissionError via fallback
        gc_resp = client.post(
            "/mcp",
            headers={"Authorization": "Bearer secret-hub-token"},
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_context", "arguments": {"path": str(outside)}},
            },
        )
        assert gc_resp.status_code == 200
        gc_res = gc_resp.json()["result"]
        assert gc_res["isError"] is True
        assert "PermissionError" in gc_res["content"][0]["text"]
    finally:
        mm.close()


def test_mcp_http_cloud_mode_blocks_local_fs_tools() -> None:
    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(
            app,
            user_resolver=lambda _auth: {"id": "u1", "via": "cloud"},
            mesh_resolver=lambda _ident, _ro: mm,
            auth_required=True,
        )
        client = TestClient(app)
        # get_context works in cloud mode via in-memory facts without touching server disk
        gc = client.post(
            "/mcp",
            headers={"Authorization": "Bearer cloud-tok"},
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "get_context", "arguments": {"path": "/nonexistent-server-path"}},
            },
        )
        assert gc.status_code == 200
        assert gc.json()["result"]["isError"] is False

        for tool in ("impact", "verify_project", "init_project", "update_project", "project_status", "project_pending"):
            args: dict[str, Any] = {"file_path": "a.py"} if tool == "impact" else {"path": "/etc"}
            resp = client.post(
                "/mcp",
                headers={"Authorization": "Bearer cloud-tok"},
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": tool, "arguments": args},
                },
            )
            assert resp.status_code == 200
            res = resp.json()["result"]
            assert res["isError"] is True, f"{tool} should be blocked in cloud mode"
            assert "Cloud mode" in res["content"][0]["text"]
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 3. OAuth scope enforcement, RFC 6749 §4.1.3, CSRF, DCR loopback, proxy headers, rate limit
# ---------------------------------------------------------------------------


def test_oauth_read_only_scope_blocked_on_write_tools() -> None:
    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        cid, code, verifier = _issue_oauth_code(client, scope="mcp:read")
        ro_token = _exchange_code(client, client_id=cid, code=code, verifier=verifier)
        headers = {"Authorization": f"Bearer {ro_token}"}

        for write_tool in ("remember_note", "init_project", "update_project"):
            resp = client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": write_tool, "arguments": {"note": "should fail"}},
                },
            )
            assert resp.status_code == 403, f"{write_tool}: {resp.text}"
            assert "mcp:write" in resp.json()["error"]["message"]

        # Read tool still works
        ok = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "list_disputes", "arguments": {}},
            },
        )
        assert ok.status_code == 200
        assert ok.json()["result"]["isError"] is False
    finally:
        mm.close()


def test_oauth_token_requires_client_id_and_redirect_uri() -> None:
    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        # Missing client_id rejected for public client (token_endpoint_auth_method == "none")
        _cid1, code1, ver1 = _issue_oauth_code(client)
        r1 = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code1,
                "redirect_uri": "http://localhost:3333/callback",
                "code_verifier": ver1,
            },
        )
        assert r1.status_code == 400
        assert r1.json()["error"] == "invalid_grant"

        # Missing redirect_uri rejected when redirect_uri was supplied at /oauth/authorize
        cid2, code2, ver2 = _issue_oauth_code(client)
        r2 = client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code2,
                "client_id": cid2,
                "code_verifier": ver2,
            },
        )
        assert r2.status_code == 400
        assert r2.json()["error"] == "invalid_grant"
    finally:
        mm.close()


def test_oauth_local_mode_dcr_loopback_and_csrf(monkeypatch: Any) -> None:
    monkeypatch.delenv("MEMORYMESH_OAUTH_ALLOW_REMOTE_REDIRECT", raising=False)
    mm = MemoryMesh(db_path=":memory:")
    try:
        app = FastAPI()
        register_mcp_http_routes(app, mm=mm, auth_required=False)
        client = TestClient(app)

        # Remote redirect rejected in local mode
        bad = client.post(
            "/oauth/register",
            json={"client_name": "Remote", "redirect_uris": ["https://evil.example/cb"]},
        )
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_redirect_uri"

        # Loopback redirect accepted
        good = client.post(
            "/oauth/register",
            json={"client_name": "Local", "redirect_uris": ["http://127.0.0.1:4444/cb"]},
        )
        assert good.status_code == 201
        cid = good.json()["client_id"]
        verifier, challenge = _pkce_pair()

        # POST without CSRF token/cookie rejected in local mode
        no_csrf = client.post(
            "/oauth/authorize",
            data={
                "client_id": cid,
                "redirect_uri": "http://127.0.0.1:4444/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert no_csrf.status_code == 403

        # GET issues CSRF cookie + hidden field; submitting them succeeds
        form = client.get(
            "/oauth/authorize",
            params={
                "client_id": cid,
                "redirect_uri": "http://127.0.0.1:4444/cb",
                "response_type": "code",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            },
        )
        assert form.status_code == 200
        m = re.search(r"name='csrf_token' value='([^']+)'", form.text)
        assert m is not None
        csrf_val = m.group(1)
        client.cookies.update(form.cookies)
        ok = client.post(
            "/oauth/authorize",
            data={
                "client_id": cid,
                "redirect_uri": "http://127.0.0.1:4444/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "csrf_token": csrf_val,
            },
            follow_redirects=False,
        )
        assert ok.status_code == 302
        code = parse_qs(urlparse(ok.headers["location"]).query)["code"][0]
        tok = _exchange_code(
            client,
            client_id=cid,
            code=code,
            verifier=verifier,
            redirect_uri="http://127.0.0.1:4444/cb",
        )
        assert tok.startswith("mm_oauth_")
    finally:
        mm.close()


def test_request_origin_ignores_spoofed_proxy_headers(monkeypatch: Any) -> None:
    monkeypatch.delenv("MEMORYMESH_PUBLIC_URL", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("MEMORYMESH_TRUST_PROXY", raising=False)

    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        resp = client.get(
            "/.well-known/oauth-authorization-server",
            headers={"X-Forwarded-Proto": "https", "X-Forwarded-Host": "evil.example.com"},
        )
        assert resp.status_code == 200
        assert "evil.example.com" not in resp.json()["issuer"]

        monkeypatch.setenv("MEMORYMESH_PUBLIC_URL", "https://mesh.example.org/")
        resp2 = client.get(
            "/.well-known/oauth-authorization-server",
            headers={"X-Forwarded-Host": "evil.example.com"},
        )
        assert resp2.status_code == 200
        assert resp2.json()["issuer"] == "https://mesh.example.org"
    finally:
        mm.close()


def test_mcp_http_rate_limiting(monkeypatch: Any) -> None:
    monkeypatch.setenv("MEMORYMESH_MCP_RATE_LIMIT", "3")
    app, mm = create_hub_app(db_path=":memory:", solo_token="secret-hub-token")
    try:
        client = TestClient(app)
        headers = {"Authorization": "Bearer secret-hub-token"}
        payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        statuses = [client.post("/mcp", headers=headers, json=payload).status_code for _ in range(4)]
        assert statuses == [200, 200, 200, 429]
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 4. SyncClient.pull() multi-page pagination
# ---------------------------------------------------------------------------


def _make_episode_event(text: str, ts: str) -> dict[str, Any]:
    sha = sha256_text(text)
    payload = {
        "raw_text": text,
        "content_sha256": sha,
        "role": "USER",
        "agent_id": "agent@test",
        "occurred_at": ts,
        "source_id": "test",
        "source_class": "AUTHORITATIVE_USER",
    }
    return {
        "event_id": compute_event_id(EventKind.EPISODE, payload),
        "kind": EventKind.EPISODE.value,
        "payload": payload,
        "agent_id": "agent@test",
        "recorded_at": ts,
        "_blob": (sha, text),
    }


def test_sync_client_pull_paginates_all_pages() -> None:
    mm = MemoryMesh(db_path=":memory:")
    try:
        ev1 = _make_episode_event("page-one-event", "2026-12-01T00:00:01Z")
        ev2 = _make_episode_event("page-two-event", "2026-12-01T00:00:02Z")
        ev3 = _make_episode_event("page-three-event", "2026-12-01T00:00:03Z")
        b1_sha, b1_txt = ev1.pop("_blob")
        b2_sha, b2_txt = ev2.pop("_blob")
        b3_sha, b3_txt = ev3.pop("_blob")

        pages = {
            "0": {
                "policy_version": mm.cfg.policy_version,
                "events": [ev1],
                "blobs": {b1_sha: b1_txt},
                "latest_seq": 1,
                "next_cursor": "cur-1",
            },
            "cur-1": {
                "policy_version": mm.cfg.policy_version,
                "events": [ev2],
                "blobs": {b2_sha: b2_txt},
                "latest_seq": 2,
                "next_cursor": "cur-2",
            },
            "cur-2": {
                "policy_version": mm.cfg.policy_version,
                "events": [ev3],
                "blobs": {b3_sha: b3_txt},
                "latest_seq": 3,
                "next_cursor": None,
            },
        }
        seen_since: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            since = request.url.params.get("since", "0")
            seen_since.append(since)
            return httpx.Response(200, json=pages[since])

        http_client = httpx.Client(transport=httpx.MockTransport(handler))
        sc = SyncClient(mm, hub_url="https://hub.example.test", agent_id="a@local", client=http_client)
        res = sc.pull()
        assert res["pulled_total"] == 3
        assert res["new_events"] == 3
        assert res["latest_seq"] == 3
        assert res["pages"] == 3
        assert res["policy_mismatch"] is False
        assert seen_since == ["0", "cur-1", "cur-2"]
    finally:
        mm.close()
