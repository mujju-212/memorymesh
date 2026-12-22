"""Streamable HTTP MCP endpoint + OAuth 2.0 Discovery, PKCE & DCR (RFC 9728 / 8414 / 7591).

Allows remote MCP clients (Claude Web, Cursor, Codex, etc.) to connect via URL
with zero manual configuration:
  - GET  /.well-known/oauth-protected-resource
  - GET  /.well-known/oauth-authorization-server
  - POST /oauth/register
  - GET  /oauth/authorize
  - POST /oauth/authorize
  - POST /oauth/token
  - POST /mcp  (JSON-RPC 2.0 Streamable HTTP)
  - GET  /mcp  (Endpoint metadata / SSE readiness)
  - DELETE /mcp (Session termination)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import inspect
import json
import os
import secrets
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
import urllib.request

from fastapi import APIRouter, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, EvidenceBasis, ExtractionLabel, Role, SourceClass
from memorymesh.mcp_server.server import (
    CORE_MCP_TOOLS,
    SERVER_INSTRUCTIONS,
    _UNREGISTERED_ALLOWED_CLASSES,
    _normalize_predicate,
)

MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_SERVER_NAME = "memorymesh"
MCP_SERVER_VERSION = "0.1.0"

_AUTH_CODE_TTL_SEC = 300.0
_ACCESS_TOKEN_TTL_SEC = 3600.0
_MAX_STORE_ENTRIES = 4096
_DEFAULT_RATE_LIMIT_PER_MIN = 120
_RATE_WINDOW_SEC = 60.0
_CSRF_COOKIE_NAME = "mm_oauth_csrf"

_PATH_TOOLS: frozenset[str] = frozenset({
    "get_context",
    "impact",
    "verify_project",
    "init_project",
    "update_project",
    "project_status",
    "project_pending",
    "ingest_transcript",
})
_CLOUD_BLOCKED_FS_TOOLS: frozenset[str] = frozenset({
    "impact",
    "verify_project",
    "init_project",
    "update_project",
    "project_status",
    "project_pending",
    "ingest_transcript",
})


class _SlidingWindowLimiter:
    """Lightweight thread-safe IP-keyed sliding-window rate limiter."""

    def __init__(self, limit_per_minute: int, window_sec: float = _RATE_WINDOW_SEC) -> None:
        self.limit = limit_per_minute
        self.window_sec = window_sec
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str) -> tuple[bool, int]:
        if self.limit <= 0:
            return True, 0
        now = time.monotonic()
        cutoff = now - self.window_sec
        with self._lock:
            dq = self._buckets.get(key)
            if dq is None:
                dq = deque()
                self._buckets[key] = dq
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= self.limit:
                retry_after = max(1, int(self.window_sec - (now - dq[0])) + 1)
                return False, retry_after
            dq.append(now)
            # Bounded memory cleanup if many distinct keys seen
            if len(self._buckets) > _MAX_STORE_ENTRIES:
                stale = [k for k, v in self._buckets.items() if not v or v[-1] <= cutoff]
                for k in stale:
                    self._buckets.pop(k, None)
        return True, 0


_CLIENT_TTL_SEC = 86400 * 30
_SESSION_TTL_SEC = 86400


def _default_csrf_secret() -> bytes:
    """Use a stable HMAC key across serverless instances when configured, else ephemeral random bytes."""
    raw = (
        os.environ.get("MEMORYMESH_OAUTH_SECRET")
        or os.environ.get("MEMORYMESH_CLOUD_TOKEN_SECRET")
        or ""
    ).strip()
    if raw:
        return hashlib.sha256(f"mm-oauth-csrf:{raw}".encode("utf-8")).digest()
    return secrets.token_bytes(32)


class _UpstashOAuthKV:
    """Optional Upstash Redis REST backend so OAuth state survives serverless cold starts."""

    def _creds(self) -> tuple[str, str] | None:
        url = (os.environ.get("UPSTASH_REDIS_REST_URL") or "").strip().rstrip("/")
        tok = (os.environ.get("UPSTASH_REDIS_REST_TOKEN") or "").strip()
        if not url or not tok:
            return None
        return url, tok

    def _pipeline(self, commands: list[list[Any]]) -> list[dict[str, Any]] | None:
        creds = self._creds()
        if creds is None:
            return None
        url, tok = creds
        req = urllib.request.Request(
            f"{url}/pipeline",
            data=json.dumps(commands).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {tok}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8"))
                return data if isinstance(data, list) else None
        except Exception:
            return None

    def set_json(self, key: str, value: dict[str, Any], ttl_sec: int) -> bool:
        res = self._pipeline([["SET", key, json.dumps(value), "EX", max(1, int(ttl_sec))]])
        return res is not None

    def get_json(self, key: str) -> dict[str, Any] | None:
        res = self._pipeline([["GET", key]])
        if not res or not isinstance(res[0], dict):
            return None
        raw = res[0].get("result")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    def pop_json(self, key: str) -> dict[str, Any] | None:
        """Atomically fetch and delete a single-use key (e.g. OAuth authorization code)."""
        res = self._pipeline([["GET", key], ["DEL", key]])
        if not res or not isinstance(res[0], dict):
            return None
        raw = res[0].get("result")
        if not isinstance(raw, str) or not raw:
            return None
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    def delete(self, key: str) -> bool:
        return self._pipeline([["DEL", key]]) is not None


@dataclass
class _OAuthState:
    lock: threading.Lock = field(default_factory=threading.Lock)
    clients: dict[str, dict[str, Any]] = field(default_factory=dict)
    auth_codes: dict[str, dict[str, Any]] = field(default_factory=dict)
    access_tokens: dict[str, dict[str, Any]] = field(default_factory=dict)
    sessions: dict[str, dict[str, Any]] = field(default_factory=dict)
    deleted_sessions: set[str] = field(default_factory=set)
    csrf_secret: bytes = field(default_factory=_default_csrf_secret)
    kv: _UpstashOAuthKV = field(default_factory=_UpstashOAuthKV)

    def _prune_unlocked(self, now: float) -> None:
        expired_codes = [k for k, v in self.auth_codes.items() if v["expires_at"] <= now]
        for k in expired_codes:
            self.auth_codes.pop(k, None)
        expired_tokens = [k for k, v in self.access_tokens.items() if v["expires_at"] <= now]
        for k in expired_tokens:
            self.access_tokens.pop(k, None)
        if len(self.clients) > _MAX_STORE_ENTRIES:
            oldest = sorted(self.clients.items(), key=lambda kv: kv[1].get("created_at", 0.0))
            for k, _ in oldest[: len(self.clients) - _MAX_STORE_ENTRIES]:
                self.clients.pop(k, None)
        if len(self.sessions) > _MAX_STORE_ENTRIES:
            oldest_s = sorted(self.sessions.items(), key=lambda kv: kv[1].get("created_at", 0.0))
            for k, _ in oldest_s[: len(self.sessions) - _MAX_STORE_ENTRIES]:
                self.sessions.pop(k, None)
        if len(self.deleted_sessions) > _MAX_STORE_ENTRIES:
            self.deleted_sessions.clear()

    def put_client(self, client_id: str, record: dict[str, Any], now: float) -> None:
        with self.lock:
            self._prune_unlocked(now)
            self.clients[client_id] = record
        self.kv.set_json(f"mm:oauth:client:{client_id}", record, _CLIENT_TTL_SEC)

    def get_client(self, client_id: str) -> dict[str, Any] | None:
        with self.lock:
            rec = self.clients.get(client_id)
        if rec is not None:
            return rec
        remote = self.kv.get_json(f"mm:oauth:client:{client_id}")
        if remote is not None:
            with self.lock:
                self.clients[client_id] = remote
        return remote

    def put_auth_code(self, code: str, record: dict[str, Any], now: float) -> None:
        with self.lock:
            self._prune_unlocked(now)
            self.auth_codes[code] = record
        self.kv.set_json(f"mm:oauth:code:{code}", record, int(_AUTH_CODE_TTL_SEC))

    def pop_auth_code(self, code: str, now: float) -> dict[str, Any] | None:
        with self.lock:
            self._prune_unlocked(now)
            rec = self.auth_codes.pop(code, None)
        remote = self.kv.pop_json(f"mm:oauth:code:{code}")
        return rec if rec is not None else remote

    def put_access_token(self, token: str, record: dict[str, Any], now: float) -> None:
        with self.lock:
            self._prune_unlocked(now)
            self.access_tokens[token] = record
        self.kv.set_json(f"mm:oauth:tok:{token}", record, int(_ACCESS_TOKEN_TTL_SEC))

    def get_access_token(self, token: str, now: float) -> dict[str, Any] | None:
        with self.lock:
            self._prune_unlocked(now)
            rec = self.access_tokens.get(token)
            if rec is not None and rec["expires_at"] > now:
                return rec
        remote = self.kv.get_json(f"mm:oauth:tok:{token}")
        if remote is not None and float(remote.get("expires_at", 0.0)) > now:
            with self.lock:
                self.access_tokens[token] = remote
            return remote
        return None

    def put_session(self, session_id: str, record: dict[str, Any], now: float) -> None:
        with self.lock:
            self._prune_unlocked(now)
            self.deleted_sessions.discard(session_id)
            self.sessions[session_id] = record
        self.kv.set_json(f"mm:oauth:sess:{session_id}", record, _SESSION_TTL_SEC)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self.lock:
            if session_id in self.deleted_sessions:
                return None
            rec = self.sessions.get(session_id)
        if rec is not None:
            return rec
        remote = self.kv.get_json(f"mm:oauth:sess:{session_id}")
        if remote is not None:
            with self.lock:
                self.sessions[session_id] = remote
        return remote

    def is_session_invalid(self, session_id: str) -> bool:
        with self.lock:
            if session_id in self.deleted_sessions:
                return True
            tracking_active = bool(self.sessions) or bool(self.deleted_sessions)
            if not tracking_active:
                return False
            if session_id in self.sessions:
                return False
        remote = self.kv.get_json(f"mm:oauth:sess:{session_id}")
        if remote is not None:
            with self.lock:
                self.sessions[session_id] = remote
            return False
        return True

    def delete_session(self, session_id: str) -> None:
        with self.lock:
            self.sessions.pop(session_id, None)
            self.deleted_sessions.add(session_id)
        self.kv.delete(f"mm:oauth:sess:{session_id}")


def _request_origin(request: Request) -> str:
    public_url = (os.environ.get("MEMORYMESH_PUBLIC_URL") or "").strip().rstrip("/")
    if public_url:
        return public_url
    trust_proxy = bool(os.environ.get("VERCEL")) or os.environ.get("MEMORYMESH_TRUST_PROXY") == "1"
    if trust_proxy:
        proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
        host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
        if proto and host:
            return f"{proto}://{host}".rstrip("/")
    return str(request.base_url).rstrip("/")


def _compute_s256_challenge(code_verifier: str) -> str:
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _append_query_params(url: str, params: dict[str, str]) -> str:
    parsed = urlparse(url)
    existing = dict(parse_qsl(parsed.query, keep_blank_values=True))
    existing.update(params)
    return urlunparse(parsed._replace(query=urlencode(existing)))


def _is_valid_redirect_uri(uri: Any) -> bool:
    if not isinstance(uri, str) or not uri.strip():
        return False
    parsed = urlparse(uri.strip())
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def _is_loopback_redirect_uri(uri: str) -> bool:
    parsed = urlparse(uri.strip())
    host = (parsed.hostname or "").lower()
    return host in {"localhost", "127.0.0.1", "::1"}


def _is_global_home_ws(ws: Any) -> bool:
    try:
        return Path(ws.root).resolve() == Path.home().resolve()
    except Exception:
        return False


def _validate_tool_path(
    raw_path: Any,
    *,
    db_path: str | Path | None = None,
    is_auth_required: bool = False,
) -> Path | None:
    """Enforce MEMORYMESH_ALLOWED_ROOT / workspace root confinement on path-taking MCP tools."""
    if raw_path is None or (isinstance(raw_path, str) and not raw_path.strip()):
        target: Path | None = None
    else:
        target = Path(str(raw_path)).expanduser().resolve()

    allowed_base: Path | None = None
    if os.environ.get("MEMORYMESH_ALLOWED_ROOT"):
        allowed_base = Path(os.environ["MEMORYMESH_ALLOWED_ROOT"]).expanduser().resolve()
    else:
        try:
            from memorymesh.workspace import find_workspace

            ws = find_workspace()
        except Exception:
            ws = None
        if ws is not None and (is_auth_required or not _is_global_home_ws(ws)):
            allowed_base = ws.root.resolve()
        elif is_auth_required and db_path is not None and str(db_path) != ":memory:":
            allowed_base = Path(db_path).resolve().parent

    if allowed_base is not None and target is not None:
        try:
            target.relative_to(allowed_base)
        except ValueError as exc:
            raise PermissionError(
                "Project path must be inside the configured workspace root"
            ) from exc
    return target


# ---------------------------------------------------------------------------
# Tool definitions & schemas (matching mcp_server/server.py & workspace_tools.py)
# ---------------------------------------------------------------------------

def _tool_schema(
    name: str,
    description: str,
    properties: dict[str, Any],
    required: list[str] | None = None,
) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
    }
    if required:
        schema["required"] = required
    return {"name": name, "description": description, "inputSchema": schema}


_ALL_MCP_TOOL_DEFS: list[dict[str, Any]] = [
    _tool_schema(
        "get_context",
        "Project memory for the current project: profile, open disputes, pending items, relevant facts, within a token budget.",
        {
            "query": {"type": "string"},
            "budget_tokens": {"type": "integer", "default": 2000},
            "path": {"type": "string"},
            "project": {"type": "string"},
            "scope": {"type": "string", "default": "project"},
            "refresh": {"type": "boolean", "default": False},
        },
    ),
    _tool_schema(
        "ask",
        "Ask a natural-language question against bi-temporal context-aware memory.",
        {
            "question": {"type": "string"},
            "path": {"type": "string"},
            "project": {"type": "string"},
            "scope": {"type": "string"},
        },
        required=["question"],
    ),
    _tool_schema(
        "recall",
        "Query memory with intent routing (current, as_of, history, disputes, impact).",
        {
            "subject": {"type": "string"},
            "predicate": {"type": "string"},
            "query": {"type": "string"},
            "intent": {"type": "string", "default": "current"},
            "as_of": {"type": "string"},
            "known_at": {"type": "string"},
            "context": {"type": "object"},
            "include_rejected": {"type": "boolean", "default": False},
            "context_mode": {"type": "string", "default": "applicable"},
            "path": {"type": "string"},
            "project": {"type": "string"},
            "scope": {"type": "string"},
        },
    ),
    _tool_schema(
        "remember",
        "Commit a structured factual claim and get the deterministic merge decision.",
        {
            "subject": {"type": "string"},
            "predicate": {"type": "string"},
            "value": {"type": "string"},
            "quote": {"type": "string"},
            "evidence_basis": {"type": "string", "default": "OBSERVED"},
            "source_id": {"type": "string"},
            "source_class": {"type": "string", "default": "AUTHORITATIVE_USER"},
            "context": {"type": "object"},
            "valid_from": {"type": "string"},
            "valid_to": {"type": "string"},
            "event_type": {"type": "string", "default": "STATE"},
            "confidence_label": {"type": "string", "default": "EXTRACTED"},
            "depends_on": {"type": "array", "items": {"type": "object"}},
            "polarity": {"type": "boolean", "default": True},
            "path": {"type": "string"},
            "project": {"type": "string"},
            "level": {"type": "string"},
        },
        required=["subject", "predicate", "value"],
    ),
    _tool_schema(
        "remember_note",
        "Low-friction write: save a concise natural-language decision, convention, or preference with automatic secret scrubbing.",
        {
            "note": {"type": "string"},
            "subject": {"type": "string"},
            "predicate": {"type": "string"},
            "context": {"type": "object"},
            "event_type": {"type": "string", "default": "STATE"},
            "source_class": {"type": "string", "default": "AUTHORITATIVE_USER"},
            "path": {"type": "string"},
            "project": {"type": "string"},
            "level": {"type": "string"},
            "ttl_days": {"type": "integer"},
        },
        required=["note"],
    ),
    _tool_schema(
        "history",
        "Return the full chronological version chain for an entity and optional predicate.",
        {
            "subject": {"type": "string"},
            "predicate": {"type": "string"},
            "path": {"type": "string"},
            "project": {"type": "string"},
            "scope": {"type": "string"},
        },
        required=["subject"],
    ),
    _tool_schema(
        "explain",
        "Explain a fact's episode provenance, evidence, graph edges, and decisions.",
        {"fact_id": {"type": "string"}, "path": {"type": "string"}},
        required=["fact_id"],
    ),
    _tool_schema(
        "list_disputes",
        "List open disputes and items in the human review queue.",
        {
            "path": {"type": "string"},
            "project": {"type": "string"},
            "scope": {"type": "string"},
        },
    ),
    _tool_schema(
        "retract_claim",
        "Retract a single claim by claim_id without affecting other claims in the same episode.",
        {"claim_id": {"type": "string"}, "reason": {"type": "string"}, "path": {"type": "string"}},
        required=["claim_id", "reason"],
    ),
    _tool_schema(
        "init_project",
        "Scan the project's structured files and return an enrichment brief.",
        {
            "path": {"type": "string"},
            "project": {"type": "string"},
            "force": {"type": "boolean", "default": False},
            "create_workspace": {"type": "boolean", "default": False},
            "git_history": {"type": "integer", "default": 30},
            "include_codebase": {"type": "boolean", "default": False},
        },
    ),
    _tool_schema(
        "update_project",
        "Re-scan changed files; new values supersede old, removed facts end.",
        {
            "path": {"type": "string"},
            "project": {"type": "string"},
            "plan": {"type": "boolean", "default": False},
            "force": {"type": "boolean", "default": False},
            "backfill_history": {"type": "integer", "default": 30},
            "include_codebase": {"type": "boolean", "default": False},
        },
    ),
    _tool_schema(
        "impact",
        "Impact analysis for a source file: direct/transitive importers, tests, and linked facts.",
        {"file_path": {"type": "string"}, "path": {"type": "string"}, "project": {"type": "string"}},
        required=["file_path"],
    ),
    _tool_schema(
        "verify_project",
        "Dry-run check comparing active memory facts against current project files.",
        {"path": {"type": "string"}, "project": {"type": "string"}},
    ),
    # Full-profile additional tools
    _tool_schema(
        "resolve_dispute",
        "Admin-only: resolve an open dispute by selecting winner and loser claims.",
        {
            "winner_claim_id": {"type": "string"},
            "loser_claim_ids": {"type": "array", "items": {"type": "string"}},
            "reason": {"type": "string"},
            "path": {"type": "string"},
        },
        required=["winner_claim_id", "loser_claim_ids", "reason"],
    ),
    _tool_schema(
        "retract_episode",
        "Admin-only: retract an episode and replay to remove its influence.",
        {"episode_id": {"type": "string"}, "reason": {"type": "string"}, "path": {"type": "string"}},
        required=["episode_id", "reason"],
    ),
    _tool_schema(
        "forget_episode",
        "Admin-only: tombstone an episode (redact raw text while preserving audit hash).",
        {"episode_id": {"type": "string"}, "reason": {"type": "string"}, "path": {"type": "string"}},
        required=["episode_id", "reason"],
    ),
    _tool_schema(
        "diff_beliefs",
        "Compare belief states between two timestamps (from_time -> to_time).",
        {
            "from_time": {"type": "string"},
            "to_time": {"type": "string"},
            "subject": {"type": "string"},
            "path": {"type": "string"},
        },
        required=["from_time", "to_time"],
    ),
    _tool_schema(
        "export_graph",
        "Export the derived memory graph as json, mermaid, graphml, or interactive html.",
        {
            "fmt": {"type": "string", "default": "json"},
            "subject": {"type": "string"},
            "as_of": {"type": "string"},
            "include_historical": {"type": "boolean", "default": False},
            "layer": {"type": "string", "default": "all"},
            "path": {"type": "string"},
        },
    ),
    _tool_schema(
        "graph_insights",
        "Analyze graph communities, god nodes, code-chat bridges, and k-hop neighborhood.",
        {
            "subject": {"type": "string"},
            "layer": {"type": "string", "default": "all"},
            "as_of": {"type": "string"},
            "hops": {"type": "integer", "default": 2},
            "include_historical": {"type": "boolean", "default": False},
            "path": {"type": "string"},
            "project": {"type": "string"},
        },
    ),
    _tool_schema(
        "verify_draft",
        "Verify an LLM draft against ACTIVE, negated, and historical memory beliefs.",
        {
            "draft_text": {"type": "string"},
            "subject": {"type": "string"},
            "project": {"type": "string"},
            "path": {"type": "string"},
            "scope": {"type": "string"},
        },
        required=["draft_text"],
    ),
    _tool_schema(
        "promote_predicate",
        "Admin-only: promote an unmapped predicate into the active schema.",
        {
            "name": {"type": "string"},
            "cardinality": {"type": "string", "default": "single"},
            "value_type": {"type": "string", "default": "string"},
            "aliases": {"type": "array", "items": {"type": "string"}},
            "half_life_days": {"type": "number"},
            "path": {"type": "string"},
        },
        required=["name"],
    ),
    _tool_schema(
        "register_alias",
        "Admin-only: bind a new alias to a canonical entity.",
        {
            "canonical_entity": {"type": "string"},
            "alias": {"type": "string"},
            "entity_type": {"type": "string", "default": "Unknown"},
            "path": {"type": "string"},
        },
        required=["canonical_entity", "alias"],
    ),
    _tool_schema(
        "sync",
        "Push local events to and pull remote events from the MemoryMesh hub.",
        {"path": {"type": "string"}},
    ),
    _tool_schema(
        "ingest_transcript",
        "Ingest a JSON/JSONL session transcript file into MemoryMesh.",
        {
            "path": {"type": "string"},
            "workspace_path": {"type": "string"},
        },
        required=["path"],
    ),
    _tool_schema(
        "project_status",
        "Scan state of the project: last scan, staleness vs git HEAD, pending count.",
        {"path": {"type": "string"}, "project": {"type": "string"}},
    ),
    _tool_schema(
        "project_pending",
        "List items needing attention (changed docs, decision candidates from commits).",
        {"path": {"type": "string"}, "project": {"type": "string"}, "ack": {"type": "array"}},
    ),
]


def _list_tools_for_profile(profile: str) -> list[dict[str, Any]]:
    norm = (profile or "full").strip().lower()
    if norm == "core":
        return [t for t in _ALL_MCP_TOOL_DEFS if t["name"] in CORE_MCP_TOOLS]
    return list(_ALL_MCP_TOOL_DEFS)


_WRITE_TOOLS: frozenset[str] = frozenset({
    "remember",
    "remember_note",
    "retract_claim",
    "retract_episode",
    "forget_episode",
    "resolve_dispute",
    "promote_predicate",
    "register_alias",
    "ingest_transcript",
    "init_project",
    "update_project",
})


def _dispatch_tool(
    mm: MemoryMesh,
    name: str,
    args: dict[str, Any],
    *,
    agent_id: str,
    cloud_mode: bool = False,
    db_path: str | Path | None = None,
    is_auth_required: bool = False,
) -> Any:
    from memorymesh.capture.scrub import scrub_secrets
    from memorymesh.registry import ProjectRegistry
    from memorymesh.scan.injection import detect_injections
    from memorymesh.scan.runner import load_scrubber
    from memorymesh.scope import LEVELS, ScopeContext, normalize_scope, parse_subject, qualify_subject
    from memorymesh.workspace import Workspace, current_project, find_workspace, resolve_runtime_db_path

    if cloud_mode and name in _CLOUD_BLOCKED_FS_TOOLS:
        raise PermissionError(
            f"Local filesystem tool '{name}' is not available in Cloud mode"
        )
    # Validate path / workspace_path whenever supplied on ANY tool (unless cloud get_context fallback)
    if not (cloud_mode and name == "get_context"):
        if args.get("path") is not None:
            _validate_tool_path(
                args.get("path"),
                db_path=db_path,
                is_auth_required=is_auth_required,
            )
        if args.get("workspace_path") is not None:
            _validate_tool_path(
                args.get("workspace_path"),
                db_path=db_path,
                is_auth_required=is_auth_required,
            )

    def _clean(text: str) -> str:
        return scrub_secrets(load_scrubber()(text))

    def _open_or_reuse(target_db_str: str) -> tuple[MemoryMesh, bool]:
        cur_db = getattr(mm, "_db_path_str", None)
        if cur_db and cur_db != ":memory:":
            try:
                if Path(target_db_str).resolve() == Path(cur_db).resolve():
                    return mm, False
            except OSError:
                pass
        return MemoryMesh(db_path=str(Path(target_db_str).resolve())), True

    def _resolve_target(
        path_arg: str | None = None,
        *,
        require_ws_if_missing: bool = False,
    ) -> tuple[MemoryMesh, Workspace | None, Path | None, bool]:
        if cloud_mode:
            return mm, None, None, False
        if path_arg is not None and str(path_arg).strip():
            start = Path(str(path_arg)).expanduser().resolve()
            if start.is_file():
                start = start.parent
            ws = find_workspace(start)
            if ws is None:
                raise FileNotFoundError(
                    f"no MemoryMesh workspace at or above {start}; "
                    f"call init_project(path={str(start)!r}, create_workspace=True) first"
                )
            t_db = resolve_runtime_db_path(None, ws, os.environ)
            t_mm, owns = _open_or_reuse(str(t_db))
            return t_mm, ws, start, owns

        # Check if the configured mm/db_path already lives inside a workspace
        cur_db = getattr(mm, "_db_path_str", None) or (str(db_path) if db_path is not None else None)
        if cur_db and cur_db != ":memory:":
            p_db = Path(cur_db).resolve()
            if p_db.parent.name == ".memorymesh":
                ws = find_workspace(p_db.parent.parent)
                if ws is not None:
                    return mm, ws, ws.root, False

        if require_ws_if_missing:
            cur_root = Path(os.environ.get("MEMORYMESH_ROOT") or os.getcwd()).expanduser().resolve()
            if cur_root.is_file():
                cur_root = cur_root.parent
            ws = find_workspace(cur_root)
            if ws is not None:
                t_db = resolve_runtime_db_path(None, ws, os.environ)
                t_mm, owns = _open_or_reuse(str(t_db))
                return t_mm, ws, cur_root, owns
            raise FileNotFoundError(
                "no MemoryMesh workspace found for project/scope routing; pass `path` or run init_project"
            )
        return mm, None, None, False

    def _resolve_project_id(
        ws: Workspace,
        target_mm: MemoryMesh,
        start_dir: Path | None,
        project: str | None,
    ) -> str | None:
        entries = ProjectRegistry(str(target_mm.store.db_path)).list_projects()
        if project:
            if not any(e.project_id == project for e in entries):
                known = ", ".join(e.project_id for e in entries) or "none"
                raise ValueError(f"unknown project {project!r} (known: {known})")
            return project
        cur = current_project(ws, start_dir, entries) if start_dir is not None else None
        if cur is not None:
            return cur.project_id
        if len(entries) == 1:
            return entries[0].project_id
        return None

    def _resolve_scope(
        ws: Workspace | None,
        target_mm: MemoryMesh,
        start_dir: Path | None,
        project: str | None,
        scope: str | None,
    ) -> ScopeContext | None:
        if scope is not None:
            normalize_scope(scope)
        if ws is None:
            return None
        proj_id = _resolve_project_id(ws, target_mm, start_dir, project)
        eff_scope = scope or ("project" if proj_id else "all")
        if eff_scope == "project" and not proj_id:
            raise ValueError(
                "scope='project' needs a project: pass `path` inside a project directory or explicit `project`"
            )
        return ScopeContext(workspace_id=ws.workspace_id, project_id=proj_id, scope=eff_scope)

    def _qualify_subject(
        subject: str,
        ws: Workspace | None,
        target_mm: MemoryMesh,
        start_dir: Path | None,
        *,
        project: str | None,
        level: str | None,
    ) -> str:
        if level is not None and level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
        if ws is None:
            return subject
        if parse_subject(subject) is not None:
            return subject.strip()
        lvl = level or "project"
        proj_id: str | None = None
        if lvl == "project":
            proj_id = _resolve_project_id(ws, target_mm, start_dir, project)
            if proj_id is None:
                raise ValueError(
                    "not inside a registered project for bare subject; pass `path` inside a project, "
                    "`project`, `level='workspace'`, or qualify as `project:<id>/<subject>`"
                )
        return qualify_subject(
            subject,
            level=lvl,
            workspace_id=ws.workspace_id,
            project_id=proj_id,
            canonicalize=lambda s: target_mm._entity_resolver.resolve(s).entity_id,
        )

    def _refresh_summary(target_mm: MemoryMesh, proj_id: str | None = None) -> None:
        try:
            from memorymesh.context.summary import write_summary_file

            db_p = getattr(target_mm, "_db_path_str", None)
            if db_p and db_p != ":memory:" and Path(db_p).parent.name == ".memorymesh":
                write_summary_file(target_mm, Path(db_p).parent.parent, project_id=proj_id, create_dir=False)
        except Exception:
            pass

    if name == "remember":
        level = args.get("level")
        if level is not None and level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
        project = args.get("project")
        path_arg = args.get("path")
        subject = str(args["subject"])
        raw_pred = str(args["predicate"])
        predicate = _normalize_predicate(raw_pred)
        value = str(args["value"])
        raw_quote = str(args["quote"]) if args.get("quote") is not None else f"{subject} {predicate}: {value}"
        sc = SourceClass(str(args.get("source_class") or "AUTHORITATIVE_USER"))
        if detect_injections(f"{raw_quote}\n{value}\n{subject}"):
            sc = SourceClass.EXTERNAL_UNTRUSTED
        ev_type = EventType(str(args.get("event_type") or "STATE"))
        ext_label = ExtractionLabel(str(args.get("confidence_label") or "EXTRACTED"))
        ev_basis = EvidenceBasis(str(args.get("evidence_basis") or "OBSERVED"))

        require_ws = bool(not cloud_mode and (project is not None or level is not None))
        target_mm, ws, start_dir, owns = _resolve_target(path_arg, require_ws_if_missing=require_ws)
        try:
            is_registered = agent_id in target_mm.trust_engine._agents_cfg
            if not is_registered and sc not in _UNREGISTERED_ALLOWED_CLASSES:
                return {
                    "error": "source_class_not_allowed",
                    "agent_id": agent_id,
                    "source_class": sc.value,
                    "detail": "Unregistered agent_id cannot write authoritative or verified source classes",
                }
            if not target_mm.trust_engine.is_source_class_allowed(agent_id, sc):
                return {
                    "error": "source_class_not_allowed",
                    "agent_id": agent_id,
                    "source_class": sc.value,
                }
            rejected_count = target_mm.store.count_rejected_by_agent(agent_id)
            if rejected_count >= target_mm.cfg.max_rejected_per_agent:
                return {"error": "rate_limit_exceeded", "rejected_count": rejected_count}

            qualified_subject = (
                _qualify_subject(
                    subject,
                    ws,
                    target_mm,
                    start_dir,
                    project=project,
                    level=level,
                )
                if ws is not None and (path_arg is not None or require_ws)
                else subject
            )
            role = (
                Role.WEB
                if sc == SourceClass.EXTERNAL_UNTRUSTED
                else (
                    Role.TOOL_OUTPUT
                    if sc in {SourceClass.SYSTEM_OF_RECORD, SourceClass.VERIFIED_TOOL}
                    else Role.USER
                )
            )
            return target_mm.remember(
                subject=qualified_subject,
                predicate=predicate,
                value=_clean(value),
                quote=_clean(raw_quote),
                source_id=str(args.get("source_id") or agent_id),
                source_class=sc,
                agent_id=agent_id,
                role=role,
                context=args.get("context"),
                valid_from=args.get("valid_from"),
                valid_to=args.get("valid_to"),
                valid_from_explicit=(args.get("valid_from") is not None),
                event_type=ev_type,
                extraction_label=ext_label,
                evidence_basis=ev_basis,
                depends_on=args.get("depends_on"),
                polarity=bool(args.get("polarity", True)),
            )
        finally:
            if owns:
                target_mm.close()

    if name == "remember_note":
        text = str(args.get("note") or "").strip()
        if not text:
            raise ValueError("note must be non-empty")
        clean_note = _clean(text)
        eff_ctx = dict(args["context"]) if isinstance(args.get("context"), dict) else None
        ttl_days = args.get("ttl_days")
        if ttl_days is not None:
            if isinstance(ttl_days, bool) or not isinstance(ttl_days, int) or ttl_days <= 0:
                raise ValueError("ttl_days must be a positive integer")
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz

            try:
                expires_at = (_dt.now(_tz.utc) + _td(days=ttl_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
            except OverflowError as exc:
                raise ValueError("ttl_days exceeds supported date range") from exc
            eff_ctx = dict(eff_ctx or {})
            eff_ctx["expires_at"] = expires_at

        path_arg = args.get("path")
        project = args.get("project")
        level = args.get("level")
        raw_subject = str(args.get("subject") or "").strip()
        raw_pred = args.get("predicate")
        source_class = args.get("source_class", "AUTHORITATIVE_USER")
        event_type = args.get("event_type", "STATE")

        require_ws = bool(not cloud_mode and (project is not None or level is not None))
        target_mm, ws, start_dir, owns = _resolve_target(path_arg, require_ws_if_missing=require_ws)
        try:
            proj_id: str | None = None
            eff_subject = raw_subject
            if not eff_subject:
                if ws is not None:
                    try:
                        proj_id = _resolve_project_id(ws, target_mm, start_dir, project)
                    except Exception:
                        proj_id = None
                if proj_id:
                    eff_subject = f"project:{proj_id}"
                elif project:
                    eff_subject = f"project:{project}"
                elif ws is not None:
                    eff_subject = f"workspace:{ws.workspace_id}"
                else:
                    eff_subject = "general"

            if raw_pred is None:
                from datetime import datetime, timezone
                from memorymesh.capture.rule_extractor import extract_claims_rule_based

                extracted = extract_claims_rule_based(
                    clean_note,
                    occurred_at=datetime.now(timezone.utc),
                    role=Role.USER,
                    known_subjects=[eff_subject] if eff_subject else None,
                )
                if extracted:
                    results = []
                    for c in extracted[:5]:
                        c_subj = raw_subject if raw_subject else (c.get("subject") or eff_subject)
                        c_pred = _normalize_predicate(str(c.get("predicate") or "decision_note"))
                        c_val = str(c.get("value") or clean_note)
                        c_ctx = {**(c.get("context") or {}), **(eff_ctx or {})} or None
                        c_ev = c.get("event_type") or event_type
                        r = _dispatch_tool(
                            target_mm,
                            "remember",
                            {
                                "subject": c_subj,
                                "predicate": c_pred,
                                "value": c_val,
                                "quote": clean_note,
                                "source_class": source_class,
                                "context": c_ctx,
                                "event_type": c_ev if isinstance(c_ev, str) else c_ev.value,
                                "path": path_arg,
                                "project": project,
                                "level": level,
                            },
                            agent_id=agent_id,
                            cloud_mode=cloud_mode,
                            db_path=db_path,
                            is_auth_required=is_auth_required,
                        )
                        results.append(r)
                    saved = sum(1 for r in results if not (isinstance(r, dict) and "error" in r))
                    errors = [r for r in results if isinstance(r, dict) and "error" in r]
                    if saved > 0:
                        _refresh_summary(target_mm, proj_id)
                    return {
                        "mode": "extracted",
                        "saved": saved,
                        "failed": len(errors),
                        "errors": errors,
                        "scrubbed_note": clean_note,
                        "results": results,
                    }

            res = _dispatch_tool(
                target_mm,
                "remember",
                {
                    "subject": eff_subject,
                    "predicate": _normalize_predicate(str(raw_pred or "decision_note")),
                    "value": clean_note,
                    "quote": clean_note,
                    "source_class": source_class,
                    "context": eff_ctx,
                    "event_type": event_type,
                    "path": path_arg,
                    "project": project,
                    "level": level,
                },
                agent_id=agent_id,
                cloud_mode=cloud_mode,
                db_path=db_path,
                is_auth_required=is_auth_required,
            )
            if isinstance(res, dict) and "error" in res:
                return res
            _refresh_summary(target_mm, proj_id)
            return {"mode": "note", "saved": 1, "scrubbed_note": clean_note, "result": res}
        finally:
            if owns:
                target_mm.close()

    if name == "recall":
        path_arg = args.get("path")
        project = args.get("project")
        scope = args.get("scope")
        require_ws = bool(not cloud_mode and (project is not None or scope is not None))
        target_mm, ws, start_dir, owns = _resolve_target(path_arg, require_ws_if_missing=require_ws)
        try:
            scope_ctx = (
                _resolve_scope(ws, target_mm, start_dir, project, scope)
                if ws is not None and (path_arg is not None or require_ws)
                else None
            )
            return target_mm.recall(
                subject=args.get("subject"),
                predicate=args.get("predicate"),
                query=args.get("query"),
                intent=str(args.get("intent") or "current"),
                as_of=args.get("as_of"),
                known_at=args.get("known_at"),
                context=args.get("context"),
                include_rejected=bool(args.get("include_rejected", False)),
                agent_id=agent_id,
                context_mode=str(args.get("context_mode") or "applicable"),
                scope_ctx=scope_ctx,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "history":
        path_arg = args.get("path")
        project = args.get("project")
        scope = args.get("scope")
        require_ws = bool(not cloud_mode and (project is not None or scope is not None))
        target_mm, ws, start_dir, owns = _resolve_target(path_arg, require_ws_if_missing=require_ws)
        try:
            scope_ctx = (
                _resolve_scope(ws, target_mm, start_dir, project, scope)
                if ws is not None and (path_arg is not None or require_ws)
                else None
            )
            return target_mm.history(
                subject=str(args["subject"]),
                predicate=args.get("predicate"),
                scope_ctx=scope_ctx,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "explain":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            return target_mm.explain(fact_id=str(args["fact_id"]))
        finally:
            if owns:
                target_mm.close()

    if name == "list_disputes":
        path_arg = args.get("path")
        project = args.get("project")
        scope = args.get("scope")
        require_ws = bool(not cloud_mode and (project is not None or scope is not None))
        target_mm, ws, start_dir, owns = _resolve_target(path_arg, require_ws_if_missing=require_ws)
        try:
            scope_ctx = (
                _resolve_scope(ws, target_mm, start_dir, project, scope)
                if ws is not None and (path_arg is not None or require_ws)
                else None
            )
            if scope_ctx is not None and "scope_ctx" in inspect.signature(target_mm.list_disputes).parameters:
                return target_mm.list_disputes(scope_ctx=scope_ctx)
            return target_mm.list_disputes()
        finally:
            if owns:
                target_mm.close()

    if name == "retract_claim":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            res = target_mm.retract_claim(
                claim_id=str(args["claim_id"]),
                reason=str(args["reason"]),
                retracted_by=agent_id,
            )
            _refresh_summary(target_mm)
            return res
        finally:
            if owns:
                target_mm.close()

    if name == "retract_episode":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            return target_mm.retract_episode(
                episode_id=str(args["episode_id"]),
                reason=str(args["reason"]),
                retracted_by=agent_id,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "forget_episode":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            return target_mm.forget_episode(
                episode_id=str(args["episode_id"]),
                reason=str(args["reason"]),
                redacted_by=agent_id,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "resolve_dispute":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            return target_mm.resolve_dispute(
                winner_claim_id=str(args["winner_claim_id"]),
                loser_claim_ids=list(args["loser_claim_ids"]),
                reason=str(args["reason"]),
                resolver_agent_id=agent_id,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "ask":
        path_arg = args.get("path")
        project = args.get("project")
        scope = args.get("scope")
        require_ws = bool(not cloud_mode and (project is not None or scope is not None))
        target_mm, ws, start_dir, owns = _resolve_target(path_arg, require_ws_if_missing=require_ws)
        try:
            scope_ctx = (
                _resolve_scope(ws, target_mm, start_dir, project, scope)
                if ws is not None and (path_arg is not None or require_ws)
                else None
            )
            return target_mm.ask(
                question=str(args["question"]),
                agent_id=agent_id,
                scope_ctx=scope_ctx,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "diff_beliefs":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            return target_mm.diff(
                from_time=str(args["from_time"]),
                to_time=str(args["to_time"]),
                subject=args.get("subject"),
            )
        finally:
            if owns:
                target_mm.close()

    if name == "export_graph":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            content = target_mm.export_graph(
                fmt=str(args.get("fmt") or "json"),
                subject=args.get("subject"),
                as_of=args.get("as_of"),
                include_historical=bool(args.get("include_historical", False)),
                layer=str(args.get("layer") or "all"),
            )
            return {"format": str(args.get("fmt") or "json"), "content": content}
        finally:
            if owns:
                target_mm.close()

    if name == "graph_insights":
        target_mm, ws, start_dir, owns = _resolve_target(args.get("path"))
        try:
            proj_id: str | None = args.get("project")
            if proj_id is None and ws is not None:
                try:
                    proj_id = _resolve_project_id(ws, target_mm, start_dir, None)
                except Exception:
                    proj_id = None
            return target_mm.analyze_graph(
                as_of=args.get("as_of"),
                layer=str(args.get("layer") or "all"),
                include_historical=bool(args.get("include_historical", False)),
                subject=args.get("subject"),
                hops=int(args.get("hops", 2)),
                project_id=proj_id,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "verify_draft":
        path_arg = args.get("path")
        project = args.get("project")
        scope = args.get("scope")
        require_ws = bool(not cloud_mode and scope is not None)
        target_mm, ws, start_dir, owns = _resolve_target(path_arg, require_ws_if_missing=require_ws)
        try:
            scope_ctx = (
                _resolve_scope(ws, target_mm, start_dir, project, scope)
                if ws is not None and (path_arg is not None or require_ws)
                else None
            )
            eff_project = project or (scope_ctx.project_id if scope_ctx is not None else None)
            if scope_ctx is not None and "scope_ctx" in inspect.signature(target_mm.verify_draft).parameters:
                return target_mm.verify_draft(
                    draft_text=str(args["draft_text"]),
                    subject=args.get("subject"),
                    project=eff_project,
                    scope_ctx=scope_ctx,
                )
            return target_mm.verify_draft(
                draft_text=str(args["draft_text"]),
                subject=args.get("subject"),
                project=eff_project,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "promote_predicate":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            return target_mm.promote_predicate(
                name=str(args["name"]),
                cardinality=str(args.get("cardinality") or "single"),
                value_type=str(args.get("value_type") or "string"),
                aliases=args.get("aliases"),
                half_life_days=args.get("half_life_days"),
                admin_agent_id=agent_id,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "register_alias":
        target_mm, _, _, owns = _resolve_target(args.get("path"))
        try:
            return target_mm.register_alias(
                canonical_entity=str(args["canonical_entity"]),
                alias=str(args["alias"]),
                entity_type=str(args.get("entity_type") or "Unknown"),
                admin_agent_id=agent_id,
            )
        finally:
            if owns:
                target_mm.close()

    if name == "sync":
        from memorymesh.cli_cloud import read_hub_url

        target_mm, ws, _, owns = _resolve_target(args.get("path"))
        try:
            hub = (
                os.environ.get("MEMORYMESH_HUB_URL")
                or (read_hub_url(ws.mm_dir) if ws is not None else None)
            )
            if not hub:
                return {"status": "disabled", "reason": "MEMORYMESH_HUB_URL not set"}
            from memorymesh.sync.client import SyncClient

            token = os.environ.get("MEMORYMESH_HUB_TOKEN")
            client = SyncClient(target_mm, hub_url=hub, agent_id=agent_id, token=token)
            try:
                return client.sync()
            finally:
                client.close()
        finally:
            if owns:
                target_mm.close()

    if name == "ingest_transcript":
        from memorymesh.capture.extractor import ingest_transcript as _ingest_transcript

        target_mm, _, _, owns = _resolve_target(args.get("workspace_path"))
        try:
            return _ingest_transcript(target_mm, str(args["path"]), agent_id=agent_id)
        finally:
            if owns:
                target_mm.close()

    if name == "get_context":
        from memorymesh.scope_sql import SCOPES

        scope_val = str(args.get("scope") or "project")
        if scope_val not in SCOPES:
            return f"MemoryMesh: scope must be one of {list(SCOPES)}"
        if not cloud_mode:
            try:
                from memorymesh.context import build_context
                from memorymesh.harness import ops
                from memorymesh.locate import locate

                loc = locate(path=args.get("path"), project_id=args.get("project"))
                if args.get("refresh"):
                    ops.update_project(loc)
                return build_context(
                    loc,
                    query=args.get("query"),
                    budget_tokens=int(args.get("budget_tokens", 2000)),
                    scope=scope_val,
                ).text
            except PermissionError:
                raise
            except Exception:
                pass
        q = args.get("query")
        facts = mm.store.list_facts(statuses=["ACTIVE"])
        if q:
            ql = str(q).lower()
            facts = [
                f for f in facts
                if ql in str(f.get("entity_id", "")).lower()
                or ql in str(f.get("predicate", "")).lower()
                or ql in str(f.get("value", "")).lower()
            ]
        lines = ["# MemoryMesh Context"]
        for f in facts[:25]:
            lines.append(f"- **{f.get('entity_id')}.{f.get('predicate')}** = {f.get('value')}")
        if len(lines) == 1:
            lines.append("No active facts found.")
        return "\n".join(lines)

    if name == "impact":
        import dataclasses
        from memorymesh.codegraph.store import CodeGraphStore
        from memorymesh.locate import locate

        loc = locate(path=args.get("path"), project_id=args.get("project"))
        target_mm, owns = _open_or_reuse(str(loc.db_path))
        try:
            facts = target_mm.store.list_facts()
            facts_by_id = {f["fact_id"]: f for f in facts}
            cg = CodeGraphStore(loc.db_path)
            with target_mm.store.conn:
                n_cnt = target_mm.store.conn.execute(
                    "SELECT COUNT(*) FROM ws_code_nodes WHERE project_id=?", (loc.project_id,)
                ).fetchone()[0]
                py_cnt = target_mm.store.conn.execute(
                    "SELECT COUNT(*) FROM ws_code_nodes WHERE project_id=? AND kind='file' AND lang IN ('python','typescript','javascript','go','rust')",
                    (loc.project_id,),
                ).fetchone()[0]
                e_cnt = target_mm.store.conn.execute(
                    "SELECT COUNT(*) FROM ws_code_edges WHERE project_id=? AND kind='imports'", (loc.project_id,)
                ).fetchone()[0]
            if n_cnt == 0 or (py_cnt > 1 and e_cnt == 0):
                try:
                    from memorymesh.workspace import DEFAULT_IGNORE, load_project

                    proj_cfg = load_project(loc.project_dir, loc.ws.root)
                    ignore = proj_cfg.ignore if proj_cfg is not None else DEFAULT_IGNORE
                except Exception:
                    from memorymesh.workspace import DEFAULT_IGNORE

                    ignore = DEFAULT_IGNORE
                cg.build_project(loc.project_id, loc.project_dir, ignore=ignore)
                cg.link_claims(loc.project_id, facts)
            try:
                cg.build_cross_repo_edges(facts)
            except Exception:
                pass
            rep = cg.impact(loc.project_id, str(args["file_path"]), facts_by_id=facts_by_id)
            return {"ok": True, **dataclasses.asdict(rep)}
        finally:
            if owns:
                target_mm.close()

    if name == "verify_project":
        from memorymesh.locate import locate
        from memorymesh.scan.verify import verify_project as _verify_project
        from memorymesh.workspace import DEFAULT_IGNORE, load_project

        loc = locate(path=args.get("path"), project_id=args.get("project"))
        row = loc.registry().get(loc.project_id)
        proj_cfg = load_project(loc.project_dir, loc.ws.root)
        ignore = proj_cfg.ignore if proj_cfg is not None else DEFAULT_IGNORE
        target_mm, owns = _open_or_reuse(str(loc.db_path))
        try:
            rep = _verify_project(
                loc.project_dir,
                loc.project_id,
                target_mm,
                ignore=ignore,
                last_commit=row.last_commit if row else None,
            )
            return {"ok": True, **rep.as_dict()}
        finally:
            if owns:
                target_mm.close()

    if name in {"init_project", "update_project", "project_status", "project_pending"}:
        from memorymesh.harness import ops
        from memorymesh.locate import locate

        if name == "init_project":
            if args.get("create_workspace"):
                r = ops.ensure_ready(args.get("path") or os.getcwd(), bootstrap=True, do_update=False)
                if r.loc is None:
                    return {"ok": False, "error": "; ".join(r.notes) or "could not create workspace"}
                loc = r.loc
            else:
                loc = locate(path=args.get("path"), project_id=args.get("project"))
            res = ops.init_project(
                loc,
                force=bool(args.get("force", False)),
                git_history=int(args.get("git_history", 30)),
                include_codebase=bool(args.get("include_codebase", False)),
            )
            return {"ok": res.ok, "project": loc.project_id, "data": res.data}
        loc = locate(path=args.get("path"), project_id=args.get("project"))
        if name == "project_status":
            return {"ok": True, **ops.project_status(loc)}
        if name == "project_pending":
            return ops.pending(loc, args.get("ack"))
        res = ops.update_project(
            loc,
            plan=bool(args.get("plan", False)),
            force=bool(args.get("force", False)),
            backfill_history=int(args.get("backfill_history", 30)),
            include_codebase=bool(args.get("include_codebase", False)),
            timeout=60,
        )
        return {"ok": res.ok, "code": res.code, "report": res.data if res.data is not None else res.out.strip()}

    raise KeyError(f"Unknown tool: {name}")


def _jsonrpc_error(req_id: Any, code: int, message: str, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        content={"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
        status_code=status_code,
    )


def build_mcp_http_router(
    mm: MemoryMesh | None = None,
    *,
    db_path: str | Path | None = None,
    auth_guard: Callable[[str | None, str | None], str] | None = None,
    user_resolver: Callable[[str | None], dict[str, Any]] | None = None,
    mesh_resolver: Callable[[dict[str, Any], bool], MemoryMesh] | None = None,
    on_write: Callable[[MemoryMesh, dict[str, Any], int], Any] | None = None,
    auth_required: bool | None = None,
    default_profile: str | None = None,
) -> APIRouter:
    """Build a FastAPI router exposing OAuth 2.0 discovery/PKCE/DCR and Streamable HTTP `/mcp`."""
    state = _OAuthState()
    try:
        rate_limit_rpm = int(os.environ.get("MEMORYMESH_MCP_RATE_LIMIT", str(_DEFAULT_RATE_LIMIT_PER_MIN)))
    except ValueError:
        rate_limit_rpm = _DEFAULT_RATE_LIMIT_PER_MIN
    limiter = _SlidingWindowLimiter(rate_limit_rpm)
    is_auth_required = (
        auth_required if auth_required is not None else (auth_guard is not None or user_resolver is not None)
    )
    resolved_default_profile = (default_profile or os.environ.get("MEMORYMESH_MCP_PROFILE", "full")).strip().lower()
    router = APIRouter(tags=["mcp-http"])

    def _client_ip(request: Request) -> str:
        trust_proxy = bool(os.environ.get("VERCEL")) or os.environ.get("MEMORYMESH_TRUST_PROXY") == "1"
        if trust_proxy:
            fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
            if fwd:
                return fwd
        if request.client and request.client.host:
            return request.client.host
        return "unknown"

    def _check_rate_limit(request: Request) -> JSONResponse | None:
        allowed, retry_after = limiter.allow(_client_ip(request))
        if not allowed:
            return JSONResponse(
                {"error": "rate_limit_exceeded", "error_description": "Too many requests"},
                status_code=429,
                headers={"Retry-After": str(retry_after)},
            )
        return None

    def _sign_csrf(nonce: str) -> str:
        sig = hmac.new(state.csrf_secret, nonce.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{nonce}.{sig}"

    def _verify_csrf(form_token: str, cookie_nonce: str) -> bool:
        if not form_token or not cookie_nonce or "." not in form_token:
            return False
        nonce, _sig = form_token.split(".", 1)
        if not hmac.compare_digest(nonce, cookie_nonce):
            return False
        expected = _sign_csrf(nonce)
        return hmac.compare_digest(form_token, expected)

    def _www_authenticate(request: Request) -> dict[str, str]:
        origin = _request_origin(request)
        return {
            "WWW-Authenticate": f'Bearer resource_metadata="{origin}/.well-known/oauth-protected-resource"'
        }

    def _authenticate_raw_header(
        authorization: str | None,
        x_agent_id: str | None,
        request: Request,
    ) -> dict[str, Any]:
        if authorization and authorization.lower().startswith("bearer "):
            tok = authorization.split(" ", 1)[1].strip()
            if tok.startswith("mm_oauth_"):
                now = time.time()
                rec = state.get_access_token(tok, now)
                if rec is not None:
                    ident = dict(rec["identity"])
                    ident["scope"] = str(rec.get("scope") or "")
                    ident["via"] = "oauth"
                    return ident
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or expired OAuth access token",
                    headers=_www_authenticate(request),
                )

        if user_resolver is not None:
            if not authorization or not authorization.lower().startswith("bearer "):
                raise HTTPException(
                    status_code=401,
                    detail="Missing Bearer token",
                    headers=_www_authenticate(request),
                )
            try:
                user = user_resolver(authorization)
            except HTTPException as exc:
                hdrs = {**(exc.headers or {}), **_www_authenticate(request)}
                raise HTTPException(status_code=exc.status_code, detail=exc.detail, headers=hdrs) from exc
            return {
                "id": str(user.get("id") or "cloud"),
                "agent_id": x_agent_id or "mcp-http@local",
                "via": user.get("via") or "cloud",
                **user,
            }

        if auth_guard is not None:
            try:
                agent = auth_guard(authorization, x_agent_id)
            except HTTPException as exc:
                hdrs = {**(exc.headers or {}), **_www_authenticate(request)}
                raise HTTPException(status_code=exc.status_code, detail=exc.detail, headers=hdrs) from exc
            return {"id": agent, "agent_id": agent, "via": "hub_token"}

        if is_auth_required:
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
                headers=_www_authenticate(request),
            )
        return {"id": "local", "agent_id": x_agent_id or "mcp-http@local", "via": "local"}

    # ------------------------------------------------------------------
    # OAuth 2.0 Discovery (RFC 9728 & RFC 8414)
    # ------------------------------------------------------------------

    @router.get("/.well-known/oauth-protected-resource")
    def oauth_protected_resource(request: Request) -> dict[str, Any]:
        origin = _request_origin(request)
        return {
            "resource": f"{origin}/mcp",
            "authorization_servers": [origin],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["mcp:read", "mcp:write"],
        }

    @router.get("/.well-known/oauth-authorization-server")
    def oauth_authorization_server(request: Request) -> dict[str, Any]:
        origin = _request_origin(request)
        return {
            "issuer": origin,
            "authorization_endpoint": f"{origin}/oauth/authorize",
            "token_endpoint": f"{origin}/oauth/token",
            "registration_endpoint": f"{origin}/oauth/register",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }

    # ------------------------------------------------------------------
    # OAuth 2.0 Dynamic Client Registration (RFC 7591)
    # ------------------------------------------------------------------

    @router.post("/oauth/register")
    async def oauth_register(request: Request) -> JSONResponse:
        limited = _check_rate_limit(request)
        if limited is not None:
            return limited
        try:
            body = await request.json()
        except Exception:
            return JSONResponse({"error": "invalid_request", "error_description": "Invalid JSON body"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "invalid_request", "error_description": "Expected JSON object"}, status_code=400)
        redirect_uris = body.get("redirect_uris")
        if not isinstance(redirect_uris, list) or not redirect_uris or not all(_is_valid_redirect_uri(u) for u in redirect_uris):
            return JSONResponse(
                {"error": "invalid_redirect_uri", "error_description": "redirect_uris must be a non-empty list of http/https URLs"},
                status_code=400,
            )
        if not is_auth_required and os.environ.get("MEMORYMESH_OAUTH_ALLOW_REMOTE_REDIRECT") != "1":
            if not all(_is_loopback_redirect_uri(u) for u in redirect_uris):
                return JSONResponse(
                    {
                        "error": "invalid_redirect_uri",
                        "error_description": "Local mode restricts redirect_uris to loopback hosts (set MEMORYMESH_OAUTH_ALLOW_REMOTE_REDIRECT=1 to allow remote URIs)",
                    },
                    status_code=400,
                )
        client_name = str(body.get("client_name") or "MCP Client")[:128]
        client_id = f"mm_client_{secrets.token_urlsafe(16)}"
        now = time.time()
        record = {
            "client_id": client_id,
            "client_name": client_name,
            "redirect_uris": [u.strip() for u in redirect_uris],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "created_at": now,
        }
        state.put_client(client_id, record, now)
        return JSONResponse(
            {
                "client_id": record["client_id"],
                "client_name": record["client_name"],
                "redirect_uris": record["redirect_uris"],
                "grant_types": record["grant_types"],
                "response_types": record["response_types"],
                "token_endpoint_auth_method": "none",
            },
            status_code=201,
        )

    # ------------------------------------------------------------------
    # OAuth 2.0 Authorization Endpoint (PKCE S256)
    # ------------------------------------------------------------------

    @router.get("/oauth/authorize")
    def oauth_authorize_get(
        request: Request,
        client_id: str = "",
        redirect_uri: str = "",
        response_type: str = "code",
        code_challenge: str = "",
        code_challenge_method: str = "S256",
        scope: str = "mcp:read mcp:write",
        state_param: str = "",
    ) -> Response:
        limited = _check_rate_limit(request)
        if limited is not None:
            return limited
        # Support standard `state` query param directly
        oauth_state = request.query_params.get("state", state_param)
        if response_type != "code":
            return JSONResponse({"error": "unsupported_response_type"}, status_code=400)
        if not code_challenge or code_challenge_method != "S256":
            return JSONResponse({"error": "invalid_request", "error_description": "PKCE S256 code_challenge required"}, status_code=400)
        client = state.get_client(client_id)
        if client is None or redirect_uri not in client["redirect_uris"]:
            return JSONResponse({"error": "invalid_client", "error_description": "Unknown client_id or unregistered redirect_uri"}, status_code=400)

        csrf_nonce = secrets.token_urlsafe(24)
        csrf_token = _sign_csrf(csrf_nonce)
        token_field = (
            "<label style='display:block;margin-top:1rem;font-size:0.875rem'>"
            "MemoryMesh Access Token"
            "<input name='token' type='password' required "
            "style='display:block;width:100%;margin-top:0.35rem;padding:0.5rem;border:1px solid #cbd5e1;border-radius:6px'/>"
            "</label>"
            if is_auth_required
            else ""
        )
        esc = html.escape
        page = (
            "<!doctype html><html><head><meta charset='utf-8'><title>Authorize MemoryMesh MCP</title></head>"
            "<body style='font-family:system-ui,sans-serif;max-width:440px;margin:4rem auto;padding:1.5rem;"
            "border:1px solid #e2e8f0;border-radius:12px'>"
            f"<h2 style='margin:0 0 0.5rem'>Connect {esc(client['client_name'])}</h2>"
            f"<p style='color:#475569;font-size:0.9rem'>Allow access to your MemoryMesh MCP tools "
            f"(<code>{esc(scope)}</code>).</p>"
            "<form method='post' action='/oauth/authorize'>"
            f"<input type='hidden' name='client_id' value='{esc(client_id)}'/>"
            f"<input type='hidden' name='redirect_uri' value='{esc(redirect_uri)}'/>"
            f"<input type='hidden' name='response_type' value='code'/>"
            f"<input type='hidden' name='code_challenge' value='{esc(code_challenge)}'/>"
            f"<input type='hidden' name='code_challenge_method' value='{esc(code_challenge_method)}'/>"
            f"<input type='hidden' name='scope' value='{esc(scope)}'/>"
            f"<input type='hidden' name='state' value='{esc(oauth_state)}'/>"
            f"<input type='hidden' name='csrf_token' value='{esc(csrf_token)}'/>"
            f"{token_field}"
            "<button type='submit' style='margin-top:1.25rem;width:100%;padding:0.6rem;background:#0f172a;"
            "color:#fff;border:none;border-radius:8px;font-weight:600;cursor:pointer'>Authorize</button>"
            "</form></body></html>"
        )
        resp = HTMLResponse(page)
        resp.set_cookie(
            key=_CSRF_COOKIE_NAME,
            value=csrf_nonce,
            httponly=True,
            samesite="lax",
            max_age=int(_AUTH_CODE_TTL_SEC),
        )
        return resp

    async def _parse_body_params(request: Request) -> dict[str, Any]:
        ctype = (request.headers.get("content-type") or "").lower()
        if "application/json" in ctype:
            raw = await request.json()
            return raw if isinstance(raw, dict) else {}
        if "application/x-www-form-urlencoded" in ctype or "multipart/form-data" in ctype:
            form = await request.form()
            return {k: str(v) for k, v in form.items()}
        raw_bytes = await request.body()
        if raw_bytes:
            text = raw_bytes.decode("utf-8", errors="replace").strip()
            if text.startswith("{"):
                parsed = json.loads(text)
                return parsed if isinstance(parsed, dict) else {}
            return dict(parse_qsl(text, keep_blank_values=True))
        return {}

    @router.post("/oauth/authorize")
    async def oauth_authorize_post(request: Request) -> Response:
        limited = _check_rate_limit(request)
        if limited is not None:
            return limited
        try:
            params = await _parse_body_params(request)
        except Exception:
            return JSONResponse({"error": "invalid_request", "error_description": "Malformed request body"}, status_code=400)

        client_id = str(params.get("client_id") or "")
        redirect_uri = str(params.get("redirect_uri") or "")
        code_challenge = str(params.get("code_challenge") or "")
        code_challenge_method = str(params.get("code_challenge_method") or "S256")
        scope = str(params.get("scope") or "mcp:read mcp:write")
        oauth_state = str(params.get("state") or "")

        if not code_challenge or code_challenge_method != "S256":
            return JSONResponse({"error": "invalid_request", "error_description": "PKCE S256 code_challenge required"}, status_code=400)

        client = state.get_client(client_id)
        if client is None or redirect_uri not in client["redirect_uris"]:
            return JSONResponse({"error": "invalid_client", "error_description": "Unknown client_id or unregistered redirect_uri"}, status_code=400)

        auth_header = request.headers.get("authorization")
        # Require CSRF token validation on browser form submissions (or whenever a CSRF token/cookie is present).
        csrf_form = str(params.get("csrf_token") or "")
        csrf_cookie = str(request.cookies.get(_CSRF_COOKIE_NAME) or "")
        is_form_submission = (not auth_header) and (
            bool(params.get("token"))
            or bool(csrf_form)
            or bool(csrf_cookie)
            or not is_auth_required
        )
        if is_form_submission and not _verify_csrf(csrf_form, csrf_cookie):
            if is_auth_required and not params.get("token") and not csrf_form:
                pass  # Unauthenticated non-form request; let _authenticate_raw_header return 401
            else:
                return JSONResponse(
                    {"error": "invalid_request", "error_description": "Missing or invalid CSRF token"},
                    status_code=403,
                )

        if not auth_header and params.get("token"):
            auth_header = f"Bearer {str(params['token']).strip()}"
        identity = _authenticate_raw_header(auth_header, request.headers.get("x-agent-id"), request)

        code = f"mm_code_{secrets.token_urlsafe(32)}"
        now = time.time()
        state.put_auth_code(
            code,
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
                "scope": scope,
                "identity": identity,
                "expires_at": now + _AUTH_CODE_TTL_SEC,
            },
            now,
        )

        redir_params = {"code": code}
        if oauth_state:
            redir_params["state"] = oauth_state
        location = _append_query_params(redirect_uri, redir_params)
        return RedirectResponse(url=location, status_code=302)

    # ------------------------------------------------------------------
    # OAuth 2.0 Token Endpoint (PKCE S256 verification)
    # ------------------------------------------------------------------

    @router.post("/oauth/token")
    async def oauth_token(request: Request) -> JSONResponse:
        limited = _check_rate_limit(request)
        if limited is not None:
            return limited
        try:
            params = await _parse_body_params(request)
        except Exception:
            return JSONResponse({"error": "invalid_request", "error_description": "Malformed request body"}, status_code=400)

        if str(params.get("grant_type") or "") != "authorization_code":
            return JSONResponse({"error": "unsupported_grant_type"}, status_code=400)

        code = str(params.get("code") or "")
        code_verifier = str(params.get("code_verifier") or "")
        client_id = str(params.get("client_id") or "")
        redirect_uri = str(params.get("redirect_uri") or "")

        if not code or not code_verifier:
            return JSONResponse({"error": "invalid_request", "error_description": "Missing code or code_verifier"}, status_code=400)

        now = time.time()
        rec = state.pop_auth_code(code, now)

        if rec is None or float(rec.get("expires_at", 0.0)) <= now:
            return JSONResponse({"error": "invalid_grant", "error_description": "Invalid, expired, or reused authorization code"}, status_code=400)

        client_rec = state.get_client(rec["client_id"])
        auth_method = (client_rec or {}).get("token_endpoint_auth_method", "none")
        if auth_method == "none":
            if not client_id or rec["client_id"] != client_id:
                return JSONResponse({"error": "invalid_grant", "error_description": "client_id required and must match authorization request"}, status_code=400)
        elif client_id and rec["client_id"] != client_id:
            return JSONResponse({"error": "invalid_grant", "error_description": "client_id mismatch"}, status_code=400)

        if rec["redirect_uri"] and rec["redirect_uri"] != redirect_uri:
            return JSONResponse({"error": "invalid_grant", "error_description": "redirect_uri required and must match authorization request"}, status_code=400)

        try:
            expected_challenge = _compute_s256_challenge(code_verifier)
        except UnicodeEncodeError:
            return JSONResponse({"error": "invalid_grant", "error_description": "Invalid code_verifier encoding"}, status_code=400)

        if not hmac.compare_digest(expected_challenge, rec["code_challenge"]):
            return JSONResponse({"error": "invalid_grant", "error_description": "PKCE code_verifier verification failed"}, status_code=400)

        access_token = f"mm_oauth_{secrets.token_urlsafe(32)}"
        state.put_access_token(
            access_token,
            {
                "identity": rec["identity"],
                "scope": rec["scope"],
                "client_id": rec["client_id"],
                "expires_at": now + _ACCESS_TOKEN_TTL_SEC,
            },
            now,
        )

        return JSONResponse(
            {
                "access_token": access_token,
                "token_type": "Bearer",
                "expires_in": int(_ACCESS_TOKEN_TTL_SEC),
                "scope": rec["scope"],
            }
        )

    # ------------------------------------------------------------------
    # Streamable HTTP MCP Endpoint (/mcp)
    # ------------------------------------------------------------------

    @router.get("/mcp")
    def mcp_get(request: Request) -> Response:
        origin = _request_origin(request)
        accept = (request.headers.get("accept") or "").lower()
        if "text/event-stream" in accept and "application/json" not in accept:
            async def _ready_stream():
                payload = json.dumps({"endpoint": f"{origin}/mcp", "protocolVersion": MCP_PROTOCOL_VERSION})
                yield f"event: endpoint\ndata: {payload}\n\n"

            return StreamingResponse(_ready_stream(), media_type="text/event-stream")
        return JSONResponse(
            {
                "name": MCP_SERVER_NAME,
                "version": MCP_SERVER_VERSION,
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "transport": "streamable-http",
                "endpoint": f"{origin}/mcp",
                "auth_required": is_auth_required,
                "capabilities": {"tools": {}},
                "oauth_protected_resource": f"{origin}/.well-known/oauth-protected-resource",
            }
        )

    @router.delete("/mcp")
    def mcp_delete(request: Request) -> Response:
        _authenticate_raw_header(
            request.headers.get("authorization"),
            request.headers.get("x-agent-id"),
            request,
        )
        session_id = request.headers.get("mcp-session-id")
        if session_id:
            state.delete_session(session_id)
        return Response(status_code=204)

    @router.post("/mcp")
    async def mcp_post(request: Request) -> Response:
        limited = _check_rate_limit(request)
        if limited is not None:
            return limited
        identity = _authenticate_raw_header(
            request.headers.get("authorization"),
            request.headers.get("x-agent-id"),
            request,
        )
        try:
            body = await request.json()
        except Exception:
            return _jsonrpc_error(None, -32700, "Parse error", status_code=400)
        if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
            return _jsonrpc_error(body.get("id") if isinstance(body, dict) else None, -32600, "Invalid Request", status_code=400)

        method = str(body["method"])
        req_id = body.get("id")
        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        if method != "initialize":
            session_id_hdr = request.headers.get("mcp-session-id")
            if session_id_hdr and state.is_session_invalid(session_id_hdr):
                return _jsonrpc_error(req_id, -32001, "Session not found or terminated", status_code=404)

        # Notifications return 202 empty
        if method == "notifications/initialized" or (method.startswith("notifications/") and req_id is None):
            return Response(status_code=202)

        if method == "ping":
            return JSONResponse({"jsonrpc": "2.0", "id": req_id, "result": {}})

        if method == "initialize":
            session_id = uuid.uuid4().hex
            now = time.time()
            state.put_session(session_id, {"identity": identity, "created_at": now}, now)
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": MCP_SERVER_NAME, "version": MCP_SERVER_VERSION},
                        "instructions": SERVER_INSTRUCTIONS,
                    },
                },
                headers={"Mcp-Session-Id": session_id},
            )

        if method == "tools/list":
            profile = (
                request.query_params.get("profile")
                or request.headers.get("x-mcp-profile")
                or resolved_default_profile
            )
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"tools": _list_tools_for_profile(profile)},
                }
            )

        if method == "tools/call":
            tool_name = str(params.get("name") or "")
            tool_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if not tool_name:
                return _jsonrpc_error(req_id, -32602, "Missing tool name")

            is_write = tool_name in _WRITE_TOOLS
            if is_write and identity.get("via") == "oauth":
                scopes = set(str(identity.get("scope") or "").split())
                if "mcp:write" not in scopes:
                    return _jsonrpc_error(
                        req_id,
                        -32003,
                        "Insufficient OAuth scope: mcp:write required",
                        status_code=403,
                    )

            target_mm: MemoryMesh | None = None
            owns_mm = False
            if mesh_resolver is not None:
                target_mm = mesh_resolver(identity, not is_write)
                owns_mm = is_write
            elif mm is not None:
                target_mm = mm
            else:
                return _jsonrpc_error(req_id, -32603, "MemoryMesh instance not configured")

            try:
                before_seq = 0
                if is_write and on_write is not None:
                    row = target_mm.store.conn.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()
                    before_seq = int(row[0]) if row else 0
                result = _dispatch_tool(
                    target_mm,
                    tool_name,
                    tool_args,
                    agent_id=str(identity.get("agent_id") or identity.get("id") or "mcp-http"),
                    cloud_mode=(mesh_resolver is not None),
                    db_path=db_path,
                    is_auth_required=is_auth_required,
                )
                if is_write and on_write is not None:
                    on_write(target_mm, identity, before_seq)
                text = result if isinstance(result, str) else json.dumps(result, default=str)
                is_err = (
                    isinstance(result, dict)
                    and result.get("error") in {"source_class_not_allowed", "rate_limit_exceeded"}
                )
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": text}],
                            "isError": is_err,
                        },
                    }
                )
            except KeyError as exc:
                return _jsonrpc_error(req_id, -32601, str(exc))
            except Exception as exc:
                err_payload = json.dumps({"error": type(exc).__name__, "detail": str(exc)})
                return JSONResponse(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "content": [{"type": "text", "text": err_payload}],
                            "isError": True,
                        },
                    }
                )
            finally:
                if owns_mm and target_mm is not None:
                    try:
                        target_mm.close()
                    except Exception:
                        pass

        return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")

    return router


def register_mcp_http_routes(
    app: FastAPI,
    mm: MemoryMesh | None = None,
    *,
    db_path: str | Path | None = None,
    auth_guard: Callable[[str | None, str | None], str] | None = None,
    user_resolver: Callable[[str | None], dict[str, Any]] | None = None,
    mesh_resolver: Callable[[dict[str, Any], bool], MemoryMesh] | None = None,
    on_write: Callable[[MemoryMesh, dict[str, Any], int], Any] | None = None,
    auth_required: bool | None = None,
    default_profile: str | None = None,
) -> APIRouter:
    """Register Streamable HTTP MCP + OAuth 2.0 routes directly onto a FastAPI app."""
    router = build_mcp_http_router(
        mm=mm,
        db_path=db_path,
        auth_guard=auth_guard,
        user_resolver=user_resolver,
        mesh_resolver=mesh_resolver,
        on_write=on_write,
        auth_required=auth_required,
        default_profile=default_profile,
    )
    app.include_router(router)
    return router
