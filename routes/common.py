"""FastAPI REST API & static SPA serving for the local MemoryMesh visual interface."""
from __future__ import annotations

import dataclasses
import html
import os
import re
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from memorymesh.capture.scrub import scrub_secrets
from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.context.builder import build_context
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, EventType, EvidenceBasis, Role, SourceClass, ensure_utc
from memorymesh.core.graph_analytics import analyze_graph
from memorymesh.core.replay import replay_store
from memorymesh.llm import chat_completion, is_llm_configured
from memorymesh.locate import Located, locate, resolve_entry_dir
from memorymesh.registry import ProjectEntry, ProjectRegistry
from memorymesh.scan import gitinfo
from memorymesh.scan.injection import detect_injections
from memorymesh.scan.runner import load_scrubber
from memorymesh.scan.update import update_project
from memorymesh.scan.verify import verify_project
from memorymesh.scope import ScopeContext, parse_subject, qualify_subject
from memorymesh.search.hybrid import VectorIndex, hybrid_search
from memorymesh.sync.github_repo import connect_github_repo, looks_like_github_repo
from memorymesh.workspace import DEFAULT_IGNORE, Project, Workspace, discover_projects, find_workspace, global_home_dir, load_project, resolve_project_path, slugify

_CONFIG_LOCAL_PREFIXES = (
    "dep.",
    "env:",
    "dockerfile:",
    "compose:",
    "ci:",
    "make:",
    "script:",
    "tool:",
)


class TokenCreateRequest(BaseModel):
    label: str = "My Laptop"


class RememberRequest(BaseModel):
    subject: str
    predicate: str
    value: str
    quote: str
    evidence_basis: str = "OBSERVED"
    source_id: str = "web-ui"
    source_class: str = "AUTHORITATIVE_USER"
    agent_id: str = "claude-code@laptop"
    context: dict[str, str] | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    event_type: str = "STATE"
    project: str | None = None
    level: str = "project"
    ttl_days: int | None = None


class ResolveDisputeRequest(BaseModel):
    winner_claim_id: str
    loser_claim_ids: list[str]
    reason: str = "Resolved via MemoryMesh Web UI"
    agent_id: str = "admin@local"


class EpisodeActionRequest(BaseModel):
    episode_id: str
    reason: str
    agent_id: str = "admin@local"


class ClaimRetractRequest(BaseModel):
    claim_id: str
    reason: str
    agent_id: str = "admin@local"


class PruneRequest(BaseModel):
    dry_run: bool = False
    reason: str = "Expired TTL fact pruned via Web UI"
    agent_id: str = "admin@local"


class AskRequest(BaseModel):
    question: str
    agent_id: str = "claude-code@laptop"
    project: str | None = None
    scope: str = "project"
    session_id: str | None = None
    conversation_history: list[dict[str, Any]] | None = None


class VerifyDraftRequest(BaseModel):
    draft_text: str
    subject: str | None = None
    project: str | None = None

class ContextRequest(BaseModel):
    query: str | None = None
    budget_tokens: int = 1500
    scope: str = "project"
    project: str | None = None


class ProjectActionRequest(BaseModel):
    project: str | None = None
    backfill_history: int = 0
    force: bool = False



class IngestRequest(BaseModel):
    text: str
    source_id: str = "web-chat"
    source_class: str = "AUTHORITATIVE_USER"
    role: str = "USER"
    agent_id: str = "claude-code@laptop"
    occurred_at: str | None = None


class MergeAliasRequest(BaseModel):
    canonical: str
    alias: str


class PromotePredicateRequest(BaseModel):
    name: str
    cardinality: str = "single"
    value_type: str = "string"


class ConnectProjectRequest(BaseModel):
    path: str = ""
    name: str | None = None
    git_history: int = 30
    repo_url: str | None = None
    branch: str | None = None
    github_token: str | None = None


def _safe_error_detail(exc: Exception, fallback: str = "Invalid request") -> str:
    """Return a sanitized, client-safe error message without internal paths, SQLite details, or tracebacks."""
    msg = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    lower = msg.lower()
    if (
        not msg
        or len(msg) > 160
        or any(tok in lower for tok in ("traceback", "sqlite", "errno", "/tmp/", "/home/", "/var/", "/working_dir/", "c:\\", 'file "'))
    ):
        return fallback
    return msg


def _is_file_db(db_path: str | Path) -> bool:
    return bool(db_path) and str(db_path) != ":memory:"


def _is_global_home_ws(ws: Workspace | None) -> bool:
    if ws is None:
        return False
    try:
        return ws.mm_dir.resolve() == global_home_dir()
    except OSError:
        return False


def _resolve_workspace(db_path: str | Path) -> Workspace | None:
    if _is_file_db(db_path):
        p = Path(db_path).resolve()
        try:
            in_global_home = p.parent.resolve() == global_home_dir()
        except OSError:
            in_global_home = False
        if in_global_home:
            cwd_ws = find_workspace(Path.cwd())
            if cwd_ws is not None and not _is_global_home_ws(cwd_ws):
                return cwd_ws
        ws = find_workspace(p.parent)
        if ws is not None:
            return ws
    return find_workspace(Path.cwd())


def _classify_workspace_layer(entity_id: str, default_layer: str) -> str:
    parsed = parse_subject(entity_id)
    if parsed is None:
        return default_layer
    local = parsed.local
    if not local:
        return "config"
    low = local.lower()
    if low.startswith(_CONFIG_LOCAL_PREFIXES):
        return "config"
    if low.endswith(".py") or low.startswith(("src/", "core/", "pkg/")):
        return "code"
    if low.endswith((".md", ".rst", ".txt", ".adoc")):
        return "doc"
    return default_layer


def derive_memory_projects(mm: MemoryMesh) -> list[ProjectEntry]:
    """Derive virtual project entries from synced `project:<id>/...` subjects in `:memory:` mode."""
    seen: dict[str, ProjectEntry] = {}
    for f in mm.store.list_facts():
        if str(f.get("status") or "") not in {"ACTIVE", "DISPUTED", "PROPOSAL"}:
            continue
        parsed = parse_subject(str(f.get("entity_id") or ""))
        if parsed and parsed.kind == "project" and parsed.owner_id not in seen:
            pid = parsed.owner_id
            seen[pid] = ProjectEntry(
                project_id=pid,
                name=pid,
                rel_path=".",
                created_at="",
                last_scan_at=None,
                last_commit=None,
                scanner_version=None,
            )
    return sorted(seen.values(), key=lambda e: e.project_id)


def _scope_for(
    ws: Workspace | None,
    entries: list[Any],
    project: str | None,
    scope: str = "project",
) -> ScopeContext | None:
    pid = project
    if pid is None and len(entries) == 1:
        pid = entries[0].project_id
    if ws is None:
        if not pid:
            return None
        return ScopeContext(workspace_id="cloud", project_id=pid, scope=scope)
    eff = scope if (pid or scope != "project") else "all"
    return ScopeContext(workspace_id=ws.workspace_id, project_id=pid, scope=eff)


def _match_project(entity_id: str, project: str | None) -> bool:
    if not project:
        return True
    prefix = f"project:{project}"
    return entity_id == prefix or entity_id.startswith(prefix + "/")


def _cluster_for_path(relpath: str) -> str:
    parts = [p for p in relpath.replace("\\", "/").split("/") if p]
    if len(parts) <= 1:
        return "root"
    if parts[0] == "src" and len(parts) >= 3:
        return parts[1]
    return parts[0]




from dataclasses import dataclass


@dataclass
class WebContext:
    """Shared dependency bundle passed into modular FastAPI sub-routers."""

    mm: MemoryMesh
    db_path: str | Path
    auth_guard: Callable[[str | None, str | None], str] | None = None

    def guard_write(self, authorization: str | None, x_agent_id: str | None) -> str:
        if self.auth_guard is not None:
            return self.auth_guard(authorization, x_agent_id)
        return x_agent_id or "web-ui"

    def projects(self) -> tuple[Workspace | None, list[Any]]:
        if not _is_file_db(self.db_path):
            return None, derive_memory_projects(self.mm)
        ws = _resolve_workspace(self.db_path)
        by_id: dict[str, Any] = {}
        try:
            for entry in ProjectRegistry(self.db_path).list_projects():
                by_id[entry.project_id] = entry
        except Exception:
            pass
        deleted_pids: set[str] = set()
        try:
            rows = self.mm.store.conn.execute(
                "SELECT key FROM ws_meta WHERE key LIKE 'deleted_project:%'"
            ).fetchall()
            for row in rows:
                k = str(row[0] if not isinstance(row, dict) else row.get("key") or "")
                if k.startswith("deleted_project:"):
                    deleted_pids.add(k[len("deleted_project:"):])
        except Exception:
            pass
        try:
            for entry in derive_memory_projects(self.mm):
                if entry.project_id not in by_id and entry.project_id not in deleted_pids:
                    by_id[entry.project_id] = entry
        except Exception:
            pass
        if not by_id and ws is not None and not _is_global_home_ws(ws):
            try:
                ws_projs, _ = discover_projects(ws)
                for p in ws_projs:
                    if p.project_id not in by_id:
                        by_id[p.project_id] = ProjectEntry(
                            project_id=p.project_id,
                            name=p.name,
                            rel_path=p.rel_path,
                            created_at="",
                            last_scan_at=None,
                            last_commit=None,
                            scanner_version=None,
                        )
            except Exception:
                pass
        return ws, sorted(by_id.values(), key=lambda e: e.project_id)

    def resolve_proj_dir(self, ws: Workspace | None, entry: Any) -> Path | None:
        raw = Path(entry.rel_path)
        if raw.is_absolute():
            return raw.resolve()
        if _is_file_db(self.db_path):
            try:
                saved_root = ProjectRegistry(self.db_path).get_meta(f"project_root:{entry.project_id}")
                if saved_root:
                    cand = Path(saved_root).resolve()
                    if cand.is_dir():
                        return cand
            except Exception:
                pass
        if ws is not None and not _is_global_home_ws(ws):
            try:
                return resolve_project_path(ws, entry.rel_path)
            except Exception:
                return None
        cwd_ws = find_workspace(Path.cwd())
        if cwd_ws is not None and not _is_global_home_ws(cwd_ws):
            try:
                cand = resolve_project_path(cwd_ws, entry.rel_path)
                cfg = load_project(cand, cwd_ws.root)
                if cfg is not None and cfg.project_id == entry.project_id:
                    return cand
            except Exception:
                pass
        cwd_cfg = load_project(Path.cwd(), None)
        if cwd_cfg is not None and cwd_cfg.project_id == entry.project_id:
            return Path.cwd().resolve()
        if ws is not None:
            try:
                cand = resolve_project_path(ws, entry.rel_path)
                cfg = load_project(cand, ws.root)
                if cfg is not None and cfg.project_id == entry.project_id:
                    return cand
            except Exception:
                pass
        return None

    def load_proj_cfg(self, ws: Workspace | None, proj_dir: Path) -> Project | None:
        ws_root = None
        if ws is not None:
            try:
                proj_dir.resolve().relative_to(ws.root.resolve())
                ws_root = ws.root
            except ValueError:
                ws_root = None
        return load_project(proj_dir, ws_root)
