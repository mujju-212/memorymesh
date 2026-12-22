"""Vercel Python Serverless FastAPI entrypoint for MemoryMesh Cloud + Sync Hub."""
from __future__ import annotations

import dataclasses
import hashlib
import inspect
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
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

from memorymesh.core.config_loader import load_policy_config
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, ensure_utc, iso_utc
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.sync.hub import PAYLOAD_MODELS, redact_tombstoned
from memorymesh.sync.supabase_store import SupabaseCloudStore
from memorymesh.web_api import create_web_router, derive_memory_projects

app = FastAPI(title="MemoryMesh Cloud API", version="0.1.0")
_cors_origins = [
    o.strip()
    for o in os.environ.get("MEMORYMESH_CORS_ORIGINS", "http://localhost:5173,http://localhost:8000").split(",")
    if o.strip()
]
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

_cloud = SupabaseCloudStore()

import threading
import time
from collections import deque

import httpx

_RATE_LIMIT_RPM = max(10, int(os.environ.get("MEMORYMESH_RATE_LIMIT_RPM", "120")))
_RATE_LOCK = threading.Lock()
_RATE_BUCKETS: dict[str, deque[float]] = {}

_MESH_CACHE_LOCK = threading.Lock()
_MESH_CACHE_TTL_SEC = max(5.0, float(os.environ.get("MEMORYMESH_CLOUD_CACHE_TTL", "30")))
# user_id -> (expires_at, event_count, watermark_key, MemoryMesh)
_USER_MESH_CACHE: dict[str, tuple[float, int, tuple[str | None, str | None] | int, MemoryMesh]] = {}


def _check_distributed_rate_limit(key: str) -> bool | None:
    """Optional Upstash Redis REST sliding-minute counter for multi-worker serverless deployments.

    Returns True if allowed, False if exceeded, or None when unconfigured/unreachable (fallback to local).
    """
    redis_url = (os.environ.get("UPSTASH_REDIS_REST_URL") or "").rstrip("/")
    redis_tok = os.environ.get("UPSTASH_REDIS_REST_TOKEN") or ""
    if not redis_url or not redis_tok:
        return None
    bucket_min = int(time.time() // 60)
    rkey = f"mm:rl:{key}:{bucket_min}"
    try:
        resp = httpx.post(
            f"{redis_url}/pipeline",
            headers={"Authorization": f"Bearer {redis_tok}", "Content-Type": "application/json"},
            json=[["INCR", rkey], ["EXPIRE", rkey, 65]],
            timeout=1.5,
        )
        if resp.status_code != 200:
            return None
        results = resp.json()
        if isinstance(results, list) and results and isinstance(results[0], dict):
            count = int(results[0].get("result") or 0)
            return count <= _RATE_LIMIT_RPM
    except Exception:
        return None
    return None


def _check_rate_limit(key: str) -> None:
    dist_ok = _check_distributed_rate_limit(key)
    if dist_ok is False:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded; retry shortly",
            headers={"Retry-After": "10"},
        )
    if dist_ok is True:
        return
    now = time.monotonic()
    cutoff = now - 60.0
    with _RATE_LOCK:
        bucket = _RATE_BUCKETS.setdefault(key, deque())
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= _RATE_LIMIT_RPM:
            raise HTTPException(
                status_code=429,
                detail="Rate limit exceeded; retry shortly",
                headers={"Retry-After": "10"},
            )
        bucket.append(now)


def _invalidate_user_mesh_cache(user_id: str) -> None:
    with _MESH_CACHE_LOCK:
        old = _USER_MESH_CACHE.pop(user_id, None)
        if old is not None:
            try:
                old[3].close()
            except Exception:
                pass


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
    tok_key = hashlib.sha256(tok.encode("utf-8")).hexdigest()[:24]
    _check_rate_limit(f"tok:{tok_key}")
    if tok.startswith("mm_tok_"):
        rec = _cloud.resolve_sync_token(tok)
        if not rec:
            raise HTTPException(status_code=401, detail="Invalid or revoked sync token")
        return {"id": rec["user_id"], "email": None, "via": "sync_token"}
    user = _cloud.verify_jwt(tok)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    return {**user, "via": "jwt"}


def _build_user_mesh(user_id: str, *, use_cache: bool = False) -> MemoryMesh:
    """Replay the user's Supabase event log into an in-memory MemoryMesh (with optional TTL cache)."""
    now = time.monotonic()
    wm_count: int | None = None
    wm_key: tuple[str | None, str | None] | None = None
    if use_cache and hasattr(_cloud, "fetch_watermark"):
        wm_total, wm_rec, wm_eid = _cloud.fetch_watermark(user_id)
        wm_count = wm_total
        wm_key = (wm_rec, wm_eid)
        with _MESH_CACHE_LOCK:
            cached = _USER_MESH_CACHE.get(user_id)
            if cached and cached[0] > now and cached[1] == wm_count and cached[2] == wm_key:
                return cached[3]

    events = _cloud.fetch_events(user_id)
    ev_count = wm_count if wm_count is not None else len(events)
    if wm_key is not None:
        cache_key: tuple[str | None, str | None] | int = wm_key
    else:
        cache_key = max((int(ev.get("seq") or 0) for ev in events), default=0)
    if use_cache and wm_key is None:
        with _MESH_CACHE_LOCK:
            cached = _USER_MESH_CACHE.get(user_id)
            if cached and cached[0] > now and cached[1] == ev_count and cached[2] == cache_key:
                return cached[3]

    mm = MemoryMesh(db_path=":memory:")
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
    if use_cache:
        with _MESH_CACHE_LOCK:
            prev = _USER_MESH_CACHE.pop(user_id, None)
            if prev is not None:
                try:
                    prev[3].close()
                except Exception:
                    pass
            if len(_USER_MESH_CACHE) >= 16:
                oldest_uid = min(_USER_MESH_CACHE, key=lambda k: _USER_MESH_CACHE[k][0])
                old = _USER_MESH_CACHE.pop(oldest_uid, None)
                if old is not None:
                    try:
                        old[3].close()
                    except Exception:
                        pass
            _USER_MESH_CACHE[user_id] = (now + _MESH_CACHE_TTL_SEC, ev_count, cache_key, mm)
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
        for sha_key in ("content_sha256", "quote_sha256", "value_sha256", "context_sha256"):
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
    tombstoned_eps = {
        str(ev["payload"]["episode_id"])
        for ev in new_events
        if str(ev.get("kind") or "") == EventKind.TOMBSTONE.value and ev["payload"].get("episode_id")
    }
    inserted = _cloud.upsert_events(user_id, new_events)
    if tombstoned_eps:
        _scrub_cloud_tombstoned_blobs(user_id, tombstoned_eps)
    return inserted


@app.get("/api/mode")
def api_mode() -> dict[str, Any]:
    return {
        "mode": "cloud" if _cloud.configured else "local",
        "auth_required": _cloud.configured,
        "supabase_url": _cloud.url or None,
        "supabase_anon_key": _cloud.anon_key or None,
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


def _validate_and_sanitize_push_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    tombstoned: set[str] = set()
    validated: list[dict[str, Any]] = []
    for idx, raw_ev in enumerate(events):
        if not isinstance(raw_ev, dict):
            raise HTTPException(status_code=400, detail=f"Event at index {idx} must be an object")
        ev_id = raw_ev.get("event_id")
        if not isinstance(ev_id, str) or not ev_id.strip():
            raise HTTPException(status_code=400, detail=f"Event at index {idx} missing valid event_id")
        try:
            kind = EventKind(raw_ev["kind"])
        except (KeyError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=f"Event {ev_id!r} has invalid kind") from exc

        raw_payload = raw_ev.get("payload")
        if isinstance(raw_payload, str):
            try:
                raw_payload = json.loads(raw_payload)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"Event {ev_id!r} has invalid JSON payload") from exc
        if not isinstance(raw_payload, dict):
            raise HTTPException(status_code=400, detail=f"Event {ev_id!r} payload must be an object")

        rec_at = raw_ev.get("recorded_at")
        if not isinstance(rec_at, str) or not rec_at.strip():
            raise HTTPException(status_code=400, detail=f"Event {ev_id!r} missing valid recorded_at")
        try:
            norm_rec_at = iso_utc(rec_at)
        except (ValueError, TypeError, OverflowError) as exc:
            raise HTTPException(status_code=400, detail=f"Event {ev_id!r} has invalid recorded_at") from exc

        payload = dict(raw_payload)
        payload_blobs = payload.pop("_blobs", None)
        item_blobs = raw_ev.get("_blobs") if "_blobs" in raw_ev else raw_ev.get("blobs")
        ev_blobs = payload_blobs if payload_blobs is not None else item_blobs
        if ev_blobs is not None:
            if not isinstance(ev_blobs, dict):
                raise HTTPException(status_code=400, detail=f"Event {ev_id!r} has invalid _blobs")
            for b_sha, b_content in ev_blobs.items():
                if not isinstance(b_sha, str) or not isinstance(b_content, str):
                    raise HTTPException(status_code=400, detail=f"Event {ev_id!r} has non-string _blobs entry")
                if sha256_text(b_content) != b_sha:
                    raise HTTPException(status_code=400, detail=f"Event {ev_id!r} blob hash mismatch for {b_sha}")

        expected_id = compute_event_id(kind, payload)
        if ev_id != expected_id:
            raise HTTPException(status_code=400, detail=f"Event {ev_id!r} failed event_id hash verification")

        model = PAYLOAD_MODELS.get(kind)
        if model is not None:
            try:
                model.model_validate(payload)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Event {ev_id!r} failed schema validation") from exc

        if kind == EventKind.TOMBSTONE and payload.get("episode_id"):
            tombstoned.add(str(payload["episode_id"]))

        out_payload = dict(payload)
        if ev_blobs:
            out_payload["_blobs"] = dict(ev_blobs)
        validated.append({**raw_ev, "recorded_at": norm_rec_at, "payload": out_payload})

    if tombstoned:
        for ev in validated:
            pl = ev["payload"]
            kind_str = str(ev.get("kind") or "")
            ep_ref = str(ev.get("event_id") or "") if kind_str == EventKind.EPISODE.value else str(pl.get("episode_id") or "")
            if ep_ref in tombstoned:
                pl.pop("_blobs", None)
    return validated


def _redact_cloud_events(events: list[dict[str, Any]], extra_tombstoned: set[str] | None = None) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    tombstoned: set[str] = set(extra_tombstoned or ())
    for ev in events:
        pl = dict(ev["payload"] if isinstance(ev["payload"], dict) else json.loads(ev["payload"]))
        if str(ev.get("kind") or "") == EventKind.TOMBSTONE.value and pl.get("episode_id"):
            tombstoned.add(str(pl["episode_id"]))
        normalized.append({**ev, "payload": pl})

    redacted = redact_tombstoned(normalized)
    if not tombstoned:
        return redacted
    out: list[dict[str, Any]] = []
    for ev in redacted:
        pl = dict(ev.get("payload") or {})
        kind_str = str(ev.get("kind") or "")
        ep_ref = str(ev.get("event_id") or "") if kind_str == EventKind.EPISODE.value else str(pl.get("episode_id") or "")
        if ep_ref in tombstoned:
            pl.pop("_blobs", None)
            if kind_str == EventKind.EPISODE.value and "raw_text" in pl:
                pl["raw_text"] = "[REDACTED BY TOMBSTONE]"
            elif kind_str == EventKind.CLAIM.value:
                if "quote" in pl:
                    pl["quote"] = "[REDACTED BY TOMBSTONE]"
                if "value" in pl:
                    pl["value"] = "[REDACTED BY TOMBSTONE]"
                if "context" in pl:
                    pl["context"] = {}
        out.append({**ev, "payload": pl})
    return out


def _existing_cloud_tombstones(user_id: str) -> set[str]:
    fn = getattr(_cloud, "fetch_tombstoned_episodes", None)
    if callable(fn):
        return set(fn(user_id))
    out: set[str] = set()
    for ev in _cloud.fetch_events(user_id):
        if str(ev.get("kind") or "") == EventKind.TOMBSTONE.value:
            pl = ev["payload"] if isinstance(ev["payload"], dict) else json.loads(ev["payload"])
            if pl.get("episode_id"):
                out.add(str(pl["episode_id"]))
    return out


def _scrub_cloud_tombstoned_blobs(user_id: str, episode_ids: set[str]) -> int:
    if not episode_ids:
        return 0
    fn = getattr(_cloud, "scrub_tombstoned_blobs", None)
    if callable(fn):
        return int(fn(user_id, episode_ids))
    return 0


@app.post("/v1/push")
def v1_push(req: PushRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    validated = _validate_and_sanitize_push_events(req.events)
    batch_tombstoned = {
        str(ev["payload"]["episode_id"])
        for ev in validated
        if str(ev.get("kind") or "") == EventKind.TOMBSTONE.value and ev["payload"].get("episode_id")
    }
    has_content_events = any(
        str(ev.get("kind") or "") in {EventKind.EPISODE.value, EventKind.CLAIM.value}
        for ev in validated
    )
    if has_content_events:
        prior_tombstoned = _existing_cloud_tombstones(user["id"])
        if prior_tombstoned:
            for ev in validated:
                pl = ev["payload"]
                kind_str = str(ev.get("kind") or "")
                ep_ref = str(ev.get("event_id") or "") if kind_str == EventKind.EPISODE.value else str(pl.get("episode_id") or "")
                if ep_ref in prior_tombstoned:
                    pl.pop("_blobs", None)
                    if kind_str == EventKind.EPISODE.value and "raw_text" in pl:
                        pl["raw_text"] = "[REDACTED BY TOMBSTONE]"
                    elif kind_str == EventKind.CLAIM.value:
                        if "quote" in pl:
                            pl["quote"] = "[REDACTED BY TOMBSTONE]"
                        if "value" in pl:
                            pl["value"] = "[REDACTED BY TOMBSTONE]"
                        pl.pop("context", None)
    ev_ids = [str(ev["event_id"]) for ev in validated]
    if hasattr(_cloud, "fetch_existing_event_ids"):
        existing_ids = set(_cloud.fetch_existing_event_ids(user["id"], ev_ids))
    else:
        existing_ids = {str(ev.get("event_id") or "") for ev in _cloud.fetch_events(user["id"])}
    inserted = _cloud.upsert_events(user["id"], validated)
    accepted_ids: list[str] = []
    duplicate_ids: list[str] = []
    seen_batch: set[str] = set()
    for ev in validated:
        eid = str(ev["event_id"])
        if eid in existing_ids or eid in seen_batch:
            duplicate_ids.append(eid)
        else:
            accepted_ids.append(eid)
            seen_batch.add(eid)
    scrubbed = _scrub_cloud_tombstoned_blobs(user["id"], batch_tombstoned) if batch_tombstoned else 0
    if inserted or scrubbed or batch_tombstoned:
        _invalidate_user_mesh_cache(user["id"])
    server_policy_version = load_policy_config().policy_version
    client_policy_version = (
        req.policy_version.strip()
        if isinstance(req.policy_version, str) and req.policy_version.strip()
        else None
    )
    return {
        "ok": True,
        "accepted": inserted,
        "accepted_ids": accepted_ids,
        "duplicate_ids": duplicate_ids,
        "total_received": len(req.events),
        "policy_version": server_policy_version,
        "client_policy_version": client_policy_version,
        "policy_mismatch": bool(
            client_policy_version is not None and client_policy_version != server_policy_version
        ),
    }


def _norm_rec_at(val: Any) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    try:
        return iso_utc(s)
    except (ValueError, TypeError, OverflowError):
        return s


@app.get("/v1/pull")
def v1_pull(
    since: str | None = None,
    limit: int = 1000,
    authorization: str | None = Header(default=None),
) -> dict[str, Any]:
    user = _require_user(authorization)
    page_limit = max(1, min(int(limit), 1000))
    since_stripped = since.strip() if isinstance(since, str) else ""
    since_iso: str | None = None
    since_event_id: str | None = None
    if since_stripped and not since_stripped.isdigit():
        if "|" in since_stripped:
            raw_iso, raw_eid = since_stripped.split("|", 1)
            raw_iso_clean = raw_iso.strip()
            since_iso = _norm_rec_at(raw_iso_clean) if raw_iso_clean else None
            since_event_id = raw_eid.strip() or None
        else:
            since_iso = _norm_rec_at(since_stripped)
    fetch_fn = _cloud.fetch_events
    try:
        sig = inspect.signature(fetch_fn)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        accepts_event_id = "since_event_id" in sig.parameters or has_var_kw
        accepts_limit = "limit" in sig.parameters or has_var_kw
    except (TypeError, ValueError):
        accepts_event_id = False
        accepts_limit = False

    fetch_kwargs: dict[str, Any] = {"since_iso": since_iso}
    if since_iso and since_event_id and accepts_event_id:
        fetch_kwargs["since_event_id"] = since_event_id
    if accepts_limit:
        fetch_kwargs["limit"] = page_limit + 1
    events = fetch_fn(user["id"], **fetch_kwargs)

    # Canonicalize timestamps for ordering and keyset boundary comparison so mixed
    # `Z` vs `.500000+00:00` representations never skip events.
    if events:
        events = [
            {**ev, "recorded_at": _norm_rec_at(ev.get("recorded_at"))}
            if ev.get("recorded_at") is not None
            else ev
            for ev in events
        ]
        if since_iso and since_event_id:
            events = [
                ev
                for ev in events
                if (_norm_rec_at(ev.get("recorded_at")), str(ev.get("event_id") or ""))
                > (since_iso, since_event_id)
            ]
        elif since_iso:
            events = [
                ev
                for ev in events
                if _norm_rec_at(ev.get("recorded_at")) >= since_iso
            ]
        events.sort(
            key=lambda ev: (_norm_rec_at(ev.get("recorded_at")), str(ev.get("event_id") or ""))
        )

    has_more = len(events) > page_limit
    events = events[:page_limit]

    extra_tombstoned: set[str] = set()
    if since_iso and events:
        # Ensure tombstones recorded prior to `since` still redact matching blobs/quotes
        # via the lightweight TOMBSTONE-only query instead of an O(N) full event scan.
        extra_tombstoned = _existing_cloud_tombstones(user["id"])
    safe_events = _redact_cloud_events(events, extra_tombstoned=extra_tombstoned)
    tombstoned = set(extra_tombstoned)
    for ev in safe_events:
        if str(ev.get("kind") or "") == EventKind.TOMBSTONE.value:
            ep_id = (ev.get("payload") or {}).get("episode_id")
            if ep_id:
                tombstoned.add(str(ep_id))
    blobs: dict[str, str] = {}
    for ev in safe_events:
        pl = ev.get("payload") or {}
        kind_str = str(ev.get("kind") or "")
        ep_ref = (
            str(ev.get("event_id") or "")
            if kind_str == EventKind.EPISODE.value
            else str(pl.get("episode_id") or "")
        )
        if ep_ref in tombstoned:
            continue
        ev_blobs = pl.get("_blobs")
        if isinstance(ev_blobs, dict):
            for k, v in ev_blobs.items():
                if isinstance(k, str) and isinstance(v, str):
                    blobs[k] = v
    if safe_events:
        max_rec, max_eid = max(
            (_norm_rec_at(ev.get("recorded_at")), str(ev.get("event_id") or ""))
            for ev in safe_events
        )
        next_cursor = f"{max_rec}|{max_eid}" if (max_rec and max_eid) else (max_rec or None)
    else:
        next_cursor = since_stripped if (since_iso is not None) else None
    latest_seq = max((int(ev.get("seq") or 0) for ev in safe_events), default=len(safe_events))
    return {
        "events": safe_events,
        "count": len(safe_events),
        "policy_version": load_policy_config().policy_version,
        "blobs": blobs,
        "latest_seq": latest_seq,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


@app.get("/api/overview")
def cloud_overview(authorization: str | None = Header(default=None)) -> dict[str, Any]:
    user = _require_user(authorization)
    mm = _build_user_mesh(user["id"], use_cache=True)
    facts = mm.store.list_facts()
    by_status: dict[str, int] = {}
    for f in facts:
        by_status[f["status"]] = by_status.get(f["status"], 0) + 1
    projects = [dataclasses.asdict(p) for p in derive_memory_projects(mm)]
    code_nodes = 0
    code_edges = 0
    vectors = 0
    with mm.store._write_lock:
        for tbl, target in (("ws_code_nodes", "n"), ("ws_code_edges", "e"), ("ws_claim_vec", "v")):
            exists = mm.store.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone()
            if exists:
                val = int(mm.store.conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                if target == "n":
                    code_nodes = val
                elif target == "e":
                    code_edges = val
                else:
                    vectors = val
        events_count = int(mm.store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
    return {
        "workspace_id": "cloud",
        "workspace_root": None,
        "db_path": "supabase://mm_events",
        "projects": projects,
        "counts": {
            "events": events_count,
            "facts": len(facts),
            "by_status": by_status,
            "code_nodes": code_nodes,
            "code_edges": code_edges,
            "vectors": vectors,
            "disputes": len(mm.list_disputes().get("disputes", [])),
        },
    }


@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def cloud_explorer_proxy(path: str, request: Request) -> Response:
    """Serve all Explorer API routes against the authenticated user's replayed Supabase event log."""
    user = _require_user(request.headers.get("authorization"))
    is_read = request.method.upper() == "GET"
    mm = _build_user_mesh(user["id"], use_cache=is_read)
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
            _invalidate_user_mesh_cache(user["id"])

        resp_headers = {
            k.decode("latin-1"): v.decode("latin-1")
            for k, v in sent_headers
            if k.decode("latin-1").lower() not in {"content-length", "transfer-encoding"}
        }
        return Response(content=b"".join(chunks), status_code=status_code, headers=resp_headers)
    finally:
        if not is_read:
            mm.close()


def _mcp_cloud_on_write(mm: MemoryMesh, identity: dict[str, Any], before_seq: int) -> None:
    uid = str(identity.get("id") or "")
    if not uid:
        return
    inserted = _sync_new_events_to_cloud(mm, uid, before_seq)
    if inserted:
        _invalidate_user_mesh_cache(uid)


from memorymesh.routes.mcp_http import register_mcp_http_routes

register_mcp_http_routes(
    app,
    user_resolver=_require_user,
    mesh_resolver=lambda identity, use_cache: _build_user_mesh(str(identity["id"]), use_cache=use_cache),
    on_write=_mcp_cloud_on_write,
    auth_required=True,
)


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
