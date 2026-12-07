"""Vercel Python Serverless FastAPI entrypoint for MemoryMesh Cloud + Sync Hub."""
from __future__ import annotations

import dataclasses
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import importlib.util
import sys

_REPO_ROOT = Path(__file__).resolve().parent.parent
if "memorymesh" not in sys.modules:
    try:
        import memorymesh  # noqa: F401
    except ModuleNotFoundError:
        _spec = importlib.util.spec_from_file_location(
            "memorymesh",
            _REPO_ROOT / "__init__.py",
            submodule_search_locations=[str(_REPO_ROOT)],
        )
        if _spec and _spec.loader:
            _mod = importlib.util.module_from_spec(_spec)
            sys.modules["memorymesh"] = _mod
            _spec.loader.exec_module(_mod)

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind
from memorymesh.sync.supabase_store import SupabaseCloudStore
from memorymesh.web_api import create_web_router, derive_memory_projects

app = FastAPI(title="MemoryMesh Cloud API", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

_cloud = SupabaseCloudStore()


class TokenCreateRequest(BaseModel):
    label: str = "Laptop"


class PushRequest(BaseModel):
    events: list[dict[str, Any]]
    policy_version: str | None = None


def _extract_bearer(authorization: str | None) -> str:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="Missing Bearer token")
    return authorization.split(" ", 1)[1].strip()


def _require_user(authorization: str | None) -> dict[str, Any]:
    tok = _extract_bearer(authorization)
    if tok.startswith("mm_tok_"):
        rec = _cloud.resolve_sync_token(tok)
        if not rec:
            raise HTTPException(status_code=401, detail="Invalid or revoked sync token")
        return {"id": rec["user_id"], "email": None, "via": "sync_token"}
    user = _cloud.verify_jwt(tok)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return {**user, "via": "jwt"}


def _build_user_mesh(user_id: str) -> MemoryMesh:
    """Replay the user's Supabase event log into a fast ephemeral in-memory MemoryMesh."""
    mm = MemoryMesh(db_path=":memory:")
    events = _cloud.fetch_events(user_id)
    tombstoned_episodes: set[str] = set()
    parsed_events: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for ev in events:
        pl = dict(ev["payload"] if isinstance(ev["payload"], dict) else json.loads(ev["payload"]))
        if str(ev.get("kind") or "") == EventKind.TOMBSTONE.value and pl.get("episode_id"):
            tombstoned_episodes.add(str(pl["episode_id"]))
        parsed_events.append((ev, pl))

    for ev, pl in parsed_events:
        ev_blobs = pl.pop("_blobs", None)
        kind_str = str(ev["kind"])
        ep_ref = str(ev["event_id"]) if kind_str == EventKind.EPISODE.value else str(pl.get("episode_id") or "")
        safe_blobs = ev_blobs if isinstance(ev_blobs, dict) and ep_ref not in tombstoned_episodes else None
        mm.store.append_event(
            preserve_event_id=str(ev["event_id"]),
            kind=kind_str,
            payload=pl,
            agent_id=str(ev.get("agent_id") or "sync"),
            recorded_at=str(ev["recorded_at"]),
            origin=str(ev.get("origin") or "cloud"),
            blobs=safe_blobs,
        )
    if parsed_events:
        mm.replay()
    return mm


def _sync_new_events_to_cloud(mm: MemoryMesh, user_id: str, before_seq: int) -> int:
    """Persist any newly appended events (with verbatim quote/episode blobs) to Supabase."""
    rows = mm.store.conn.execute(
        "SELECT event_id, kind, payload, agent_id, recorded_at, origin FROM events WHERE seq > ? ORDER BY seq ASC",
        (before_seq,),
    ).fetchall()
    if not rows:
        return 0
    new_events: list[dict[str, Any]] = []
    for r in rows:
        pl = json.loads(r["payload"]) if isinstance(r["payload"], str) else dict(r["payload"])
        ev_blobs: dict[str, str] = {}
        for sha_key in ("content_sha256", "quote_sha256"):
            sha = pl.get(sha_key)
            if sha:
                btxt = mm.store.get_blob(str(sha))
                if btxt is not None:
                    ev_blobs[str(sha)] = btxt
        if ev_blobs:
            pl["_blobs"] = ev_blobs
        new_events.append(
            {
                "event_id": str(r["event_id"]),
                "kind": str(r["kind"]),
                "payload": pl,
                "agent_id": str(r["agent_id"] or "cloud"),
                "recorded_at": str(r["recorded_at"]),
                "origin": str(r["origin"] or "cloud"),
            }
        )
    return _cloud.upsert_events(user_id, new_events)


@app.get("/api/mode")
def api_mode() -> dict[str, Any]:
    return {
        "mode": "cloud" if _cloud.configured else "local",
        "auth_required": _cloud.configured,
        "supabase_url": _cloud.url or None,
        "supabase_anon_key": _cloud.anon_key if _cloud.configured else None,
    }


@app.get("/api/tokens")
def api_list_tokens(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    return {"tokens": _cloud.list_tokens(user["id"])}


@app.post("/api/tokens")
def api_create_token(req: TokenCreateRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    return _cloud.create_token(user["id"], label=req.label)


@app.delete("/api/tokens/{token_id}")
def api_revoke_token(token_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    ok = _cloud.revoke_token(user["id"], token_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Token not found")
    return {"ok": True, "revoked": token_id}


@app.post("/v1/push")
def v1_push(req: PushRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    inserted = _cloud.upsert_events(user["id"], req.events)
    return {"ok": True, "accepted": inserted, "total_received": len(req.events)}


@app.get("/v1/pull")
def v1_pull(since: str | None = None, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    events = _cloud.fetch_events(user["id"], since_iso=since)
    return {"events": events, "count": len(events)}


@app.get("/api/overview")
def cloud_overview(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    mm = _build_user_mesh(user["id"])
    try:
        facts = mm.store.list_facts()
        by_status: dict[str, int] = {}
        for f in facts:
            by_status[f["status"]] = by_status.get(f["status"], 0) + 1
        projects = [dataclasses.asdict(p) for p in derive_memory_projects(mm)]
        return {
            "workspace_id": "cloud",
            "workspace_root": None,
            "db_path": "supabase://mm_events",
            "projects": projects,
            "counts": {
                "events": int(mm.store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]),
                "facts": len(facts),
                "by_status": by_status,
                "code_nodes": 0,
                "code_edges": 0,
                "vectors": 0,
                "disputes": len(mm.list_disputes().get("disputes", [])),
            },
        }
    finally:
        mm.close()


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def cloud_explorer_proxy(path: str, request: Request) -> Response:
    """Serve all Explorer API routes against the authenticated user's replayed Supabase event log."""
    user = _require_user(request.headers.get("authorization"))
    mm = _build_user_mesh(user["id"])
    try:
        row = mm.store.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
        before_seq = int(row[0]) if row else 0

        sub_app = FastAPI()
        sub_app.include_router(create_web_router(mm, ":memory:"))

        body = await request.body()
        status_code = 500
        sent_headers: list[tuple[bytes, bytes]] = []
        chunks: list[bytes] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            nonlocal status_code, sent_headers
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                sent_headers = list(message.get("headers") or [])
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body") or b"")

        scope = {
            k: v
            for k, v in request.scope.items()
            if k not in {"route", "endpoint", "path_params", "router"}
        }
        scope["app"] = sub_app
        await sub_app(scope, receive, send)

        if status_code < 400 and request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            _sync_new_events_to_cloud(mm, user["id"], before_seq)

        resp_headers = {
            k.decode("latin-1"): v.decode("latin-1")
            for k, v in sent_headers
            if k.decode("latin-1").lower() not in {"content-length", "transfer-encoding"}
        }
        return Response(content=b"".join(chunks), status_code=status_code, headers=resp_headers)
    finally:
        mm.close()


_WEB_STATIC = _REPO_ROOT / "web_static"
if (_WEB_STATIC / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(_WEB_STATIC / "assets")), name="web-assets")
if (_WEB_STATIC / "docs-assets").is_dir():
    app.mount("/docs-assets", StaticFiles(directory=str(_WEB_STATIC / "docs-assets")), name="web-docs-assets")


def _serve_spa_index() -> Response:
    index_html = _WEB_STATIC / "index.html"
    if index_html.is_file():
        return FileResponse(
            str(index_html),
            headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
        )
    return HTMLResponse(
        "<html><body style='font-family:sans-serif;padding:2rem;color:#00171f'>"
        "<h2>MemoryMesh Cloud API is running</h2>"
        "<p>Build <code>web_ui</code> to serve the Cloud Web Explorer here.</p>"
        "</body></html>"
    )


@app.get("/", include_in_schema=False)
def cloud_index() -> Response:
    return _serve_spa_index()


@app.get("/{full_path:path}", include_in_schema=False)
def cloud_spa_fallback(full_path: str) -> Response:
    if full_path.startswith(("api/", "v1/")) or full_path in {"api", "v1"}:
        raise HTTPException(status_code=404, detail="Not Found")
    return _serve_spa_index()
