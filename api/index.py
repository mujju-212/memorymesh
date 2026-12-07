"""Vercel Python Serverless FastAPI entrypoint for MemoryMesh Cloud + Sync Hub."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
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
from memorymesh.sync.supabase_store import SupabaseCloudStore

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
    for ev in events:
        pl = dict(ev["payload"] if isinstance(ev["payload"], dict) else json.loads(ev["payload"]))
        ev_blobs = pl.pop("_blobs", None)
        mm.store.append_event(
            preserve_event_id=str(ev["event_id"]),
            kind=str(ev["kind"]),
            payload=pl,
            agent_id=str(ev.get("agent_id") or "sync"),
            recorded_at=str(ev["recorded_at"]),
            origin=str(ev.get("origin") or "cloud"),
            blobs=ev_blobs if isinstance(ev_blobs, dict) else None,
        )
    if events:
        mm.replay()
    return mm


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
        return {
            "workspace_id": "cloud",
            "workspace_root": None,
            "db_path": "supabase://mm_events",
            "projects": [],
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
