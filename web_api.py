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
from memorymesh.workspace import DEFAULT_IGNORE, Project, Workspace, find_workspace, global_home_dir, load_project, resolve_project_path, slugify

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


class ResolveDisputeRequest(BaseModel):
    winner_claim_id: str
    loser_claim_ids: list[str]
    reason: str = "Resolved via MemoryMesh Web UI"
    agent_id: str = "admin@local"


class EpisodeActionRequest(BaseModel):
    episode_id: str
    reason: str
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


def create_web_router(
    mm: MemoryMesh,
    db_path: str | Path,
    *,
    auth_guard: Callable[[str | None, str | None], str] | None = None,
) -> APIRouter:
    """Create `/api/*` endpoints over MemoryMesh core, codegraph, hybrid search, and verify."""
    def _guard_write(authorization: str | None, x_agent_id: str | None) -> str:
        if auth_guard is not None:
            return auth_guard(authorization, x_agent_id)
        return x_agent_id or "web-ui"

    def _require_auth(
        request: Request,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> str | None:
        if auth_guard is None:
            return None
        path = request.url.path.rstrip("/")
        if path in {"/api/mode", "/api/health", "/api/overview"}:
            return None
        return auth_guard(authorization, x_agent_id)

    router = APIRouter(prefix="/api", tags=["web-ui"], dependencies=[Depends(_require_auth)])

    def _projects() -> tuple[Workspace | None, list[Any]]:
        if not _is_file_db(db_path):
            return None, derive_memory_projects(mm)
        ws = _resolve_workspace(db_path)
        try:
            entries = list(ProjectRegistry(db_path).list_projects())
            if entries:
                return ws, entries
        except Exception:
            pass
        return ws, derive_memory_projects(mm)

    def _resolve_proj_dir(ws: Workspace | None, entry: Any) -> Path | None:
        raw = Path(entry.rel_path)
        if raw.is_absolute():
            return raw.resolve()
        if _is_file_db(db_path):
            try:
                saved_root = ProjectRegistry(db_path).get_meta(f"project_root:{entry.project_id}")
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
        # Global home workspace (~/.memorymesh): never scan Path.home() unless a matching project.toml lives there.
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

    def _load_proj_cfg(ws: Workspace | None, proj_dir: Path) -> Project | None:
        ws_root = None
        if ws is not None:
            try:
                proj_dir.resolve().relative_to(ws.root.resolve())
                ws_root = ws.root
            except ValueError:
                ws_root = None
        return load_project(proj_dir, ws_root)

    @router.get("/overview")
    def api_overview(
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if auth_guard is not None:
            try:
                auth_guard(authorization, x_agent_id)
            except HTTPException:
                return {
                    "auth_required": True,
                    "authenticated": False,
                    "workspace_id": None,
                    "workspace_root": None,
                    "db_path": None,
                    "projects": [],
                    "counts": {},
                }
        ws, entries = _projects()
        facts = mm.store.list_facts()
        status_counts: dict[str, int] = {}
        for f in facts:
            st = str(f.get("status", "UNKNOWN"))
            status_counts[st] = status_counts.get(st, 0) + 1
        code_nodes = 0
        code_edges = 0
        vec_count = 0
        with mm.store._write_lock:
            events_count = mm.store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            if _is_file_db(db_path):
                conn = mm.store.conn
                for tbl, target in (("ws_code_nodes", "n"), ("ws_code_edges", "e"), ("ws_claim_vec", "v")):
                    try:
                        val = conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]
                        if target == "n":
                            code_nodes = val
                        elif target == "e":
                            code_edges = val
                        else:
                            vec_count = val
                    except Exception:
                        pass

        return {
            "workspace_id": ws.workspace_id if ws else None,
            "workspace_root": str(ws.root) if ws else None,
            "db_path": str(db_path),
            "projects": [dataclasses.asdict(e) for e in entries],
            "counts": {
                "events": events_count,
                "facts": len(facts),
                "by_status": status_counts,
                "code_nodes": code_nodes,
                "code_edges": code_edges,
                "vectors": vec_count,
                "disputes": len(mm.list_disputes().get("disputes", [])),
            },
        }

    @router.get("/projects")
    def api_projects() -> dict[str, Any]:
        ws, entries = _projects()
        return {
            "workspace_id": ws.workspace_id if ws else None,
            "projects": [dataclasses.asdict(e) for e in entries],
        }

    @router.get("/graph")
    def api_graph(
        kind: str = Query(default="unified", pattern="^(memory|code|unified)$"),
        project: str | None = None,
        layer: str = "all",
        include_historical: bool = False,
        include_symbols: bool = False,
        as_of: str | None = None,
        subject: str | None = None,
        max_nodes: int = Query(default=600, ge=50, le=5000),
    ) -> dict[str, Any]:
        if as_of and as_of.strip():
            try:
                ensure_utc(as_of.strip())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid as_of timestamp") from exc

        ws, entries = _projects()
        pid = project or (entries[0].project_id if len(entries) == 1 else None)

        mem_bundle: dict[str, Any] = {"nodes": [], "edges": [], "communities": [], "god_nodes": [], "summary": {}}
        if kind in {"memory", "unified"}:
            try:
                raw_bundle = analyze_graph(
                    mm.store,
                    as_of=as_of.strip() if as_of else None,
                    layer="all",
                    include_historical=include_historical,
                    subject=subject.strip() if subject else None,
                    entity_resolver=mm._entity_resolver,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid timestamp") from exc
            raw_meta = raw_bundle.get("_nodes_meta", {})
            raw_deg = raw_bundle.get("_degrees", {})
            mem_nodes: list[dict[str, Any]] = []
            for nid, m in raw_meta.items():
                if nid.startswith("ast:"):
                    continue
                node = dict(m)
                node["id"] = nid
                node["degree"] = max(int(node.get("degree", 0)), int(raw_deg.get(nid, 0)))
                node["layer"] = _classify_workspace_layer(nid, str(node.get("layer", "chat")))
                node["graph_kind"] = "memory"
                mem_nodes.append(node)
            mem_edges = [
                dict(e)
                for e in raw_bundle.get("_edges", [])
                if not str(e.get("source", "")).startswith("ast:") and not str(e.get("target", "")).startswith("ast:")
            ]

            if project or (layer and layer != "all"):
                allowed = {
                    n["id"]
                    for n in mem_nodes
                    if _match_project(n["id"], project)
                    and (layer == "all" or n["layer"] == layer)
                }
                mem_nodes = [n for n in mem_nodes if n["id"] in allowed]
                mem_edges = [
                    e for e in mem_edges if e["source"] in allowed and e["target"] in allowed
                ]
            # Expand memory facts into connected attribute/value nodes + labeled predicate edges
            # so memory-only graphs visualize real relationships, disputes, and cascades.
            existing_ids = {n["id"] for n in mem_nodes}
            existing_edge_keys = {(e.get("source"), e.get("target"), e.get("type")) for e in mem_edges}
            val_nodes: dict[str, dict[str, Any]] = {}
            visible_statuses = {"ACTIVE", "DISPUTED", "INVALIDATED_BY_CASCADE"}
            if include_historical:
                visible_statuses.add("HISTORICAL")

            for n in list(mem_nodes):
                ent_id = n["id"]
                ent_facts = n.get("facts") or []
                for f in ent_facts:
                    st = str(f.get("status", ""))
                    if st not in visible_statuses:
                        continue
                    pred = str(f.get("predicate", "")).strip()
                    val = str(f.get("value", "")).strip()
                    if not pred or not val:
                        continue
                    # Skip noisy internal file metadata predicates from bloating the memory graph
                    if pred in {"file_sha256", "file_line_count", "file_status", "file_language"}:
                        continue
                    # If the value itself is another known entity, connect directly; otherwise create a clean value node
                    if val in existing_ids and val != ent_id:
                        target_id = val
                    else:
                        short_val = val if len(val) <= 38 else val[:35] + "..."
                        target_id = f"val:{pred}:{short_val}"
                        if target_id not in val_nodes and target_id not in existing_ids:
                            val_nodes[target_id] = {
                                "id": target_id,
                                "label": short_val,
                                "kind": "value",
                                "layer": n.get("layer", "chat"),
                                "cluster": n.get("cluster", "memory"),
                                "graph_kind": "memory",
                                "facts": [f],
                                "active_count": 1 if st == "ACTIVE" else 0,
                                "historical_count": 1 if st == "HISTORICAL" else 0,
                                "disputed_count": 1 if st == "DISPUTED" else 0,
                                "cascade_count": 1 if st == "INVALIDATED_BY_CASCADE" else 0,
                                "degree": 1,
                                "summary": f"{pred} = {val}",
                            }
                        elif target_id in val_nodes:
                            vn = val_nodes[target_id]
                            vn["facts"].append(f)
                            vn["degree"] = int(vn.get("degree", 0)) + 1
                            if st == "DISPUTED":
                                vn["disputed_count"] = int(vn.get("disputed_count", 0)) + 1
                            elif st == "INVALIDATED_BY_CASCADE":
                                vn["cascade_count"] = int(vn.get("cascade_count", 0)) + 1
                            elif st == "ACTIVE":
                                vn["active_count"] = int(vn.get("active_count", 0)) + 1

                    ekey = (ent_id, target_id, pred)
                    if ekey not in existing_edge_keys:
                        existing_edge_keys.add(ekey)
                        mem_edges.append({
                            "source": ent_id,
                            "target": target_id,
                            "type": pred,
                            "status": st,
                            "confidence": str(f.get("extraction_label") or "EXTRACTED"),
                            "fact_id": f.get("fact_id"),
                            "graph_kind": "memory",
                        })
                        n["degree"] = int(n.get("degree", 0)) + 1

            mem_nodes.extend(val_nodes.values())

            mem_bundle = {
                "nodes": mem_nodes,
                "edges": mem_edges,
                "communities": raw_bundle.get("communities", []),
                "god_nodes": raw_bundle.get("god_nodes", []),
                "summary": raw_bundle.get("summary", {}),
            }

        ast_nodes: list[dict[str, Any]] = []
        ast_edges: list[dict[str, Any]] = []
        claim_refs: list[dict[str, Any]] = []
        if kind in {"code", "unified"} and _is_file_db(db_path) and (kind == "code" or layer in {"all", "code"}):
            try:
                CodeGraphStore(db_path)
                conn = mm.store.conn
                kind_filter = "('file','class','function','module')" if include_symbols else "('file')"
                with mm.store._write_lock:
                    if project:
                        raw_nodes = conn.execute(
                            f"SELECT project_id, node_id, kind, path, name, sha, lang FROM ws_code_nodes "
                            f"WHERE project_id=? AND kind IN {kind_filter} ORDER BY path, kind, name",
                            (project,),
                        ).fetchall()
                        raw_edges = conn.execute(
                            "SELECT project_id, src, dst, kind FROM ws_code_edges WHERE project_id=?",
                            (project,),
                        ).fetchall()
                        raw_refs = conn.execute(
                            "SELECT project_id, fact_id, node_id, reason FROM ws_claim_refs WHERE project_id=?",
                            (project,),
                        ).fetchall()
                    else:
                        raw_nodes = conn.execute(
                            f"SELECT project_id, node_id, kind, path, name, sha, lang FROM ws_code_nodes "
                            f"WHERE kind IN {kind_filter} ORDER BY project_id, path, kind, name"
                        ).fetchall()
                        raw_edges = conn.execute(
                            "SELECT project_id, src, dst, kind FROM ws_code_edges"
                        ).fetchall()
                        raw_refs = conn.execute(
                            "SELECT project_id, fact_id, node_id, reason FROM ws_claim_refs"
                        ).fetchall()
                node_set: set[tuple[str, str]] = set()
                ast_by_key: dict[tuple[str, str], dict[str, Any]] = {}
                distinct_projs = {str(r["project_id"]) for r in raw_nodes}
                multi_proj = not project and (len(distinct_projs) > 1 or len(entries) > 1)
                for r in raw_nodes:
                    r_pid = str(r["project_id"])
                    raw_nid = str(r["node_id"])
                    nid = f"ast:{r_pid}:{raw_nid}" if multi_proj else f"ast:{raw_nid}"
                    node_set.add((r_pid, raw_nid))
                    item = {
                        "id": nid,
                        "raw_node_id": raw_nid,
                        "project_id": r_pid,
                        "label": str(r["path"]) if r["kind"] == "file" else str(r["name"]),
                        "path": str(r["path"]),
                        "kind": str(r["kind"]),
                        "layer": "code",
                        "cluster": _cluster_for_path(str(r["path"])),
                        "graph_kind": "code",
                        "facts": [],
                        "active_count": 0,
                        "disputed_count": 0,
                        "cascade_count": 0,
                        "historical_count": 0,
                        "degree": 0,
                    }
                    ast_nodes.append(item)
                    ast_by_key[(r_pid, raw_nid)] = item

                for e in raw_edges:
                    r_pid = str(e["project_id"])
                    s_key = (r_pid, str(e["src"]))
                    d_key = (r_pid, str(e["dst"]))
                    if s_key in node_set and d_key in node_set:
                        ast_edges.append({
                            "source": ast_by_key[s_key]["id"],
                            "target": ast_by_key[d_key]["id"],
                            "type": str(e["kind"]),
                            "status": "ACTIVE",
                            "confidence": "EXTRACTED",
                            "graph_kind": "code",
                        })

                facts_by_id = {f["fact_id"]: f for f in mm.store.list_facts()}
                for rr in raw_refs:
                    fact = facts_by_id.get(str(rr["fact_id"]))
                    if fact is None:
                        continue
                    target_ast = ast_by_key.get((str(rr["project_id"]), str(rr["node_id"])))
                    claim_refs.append({
                        "fact_id": str(rr["fact_id"]),
                        "node_id": str(rr["node_id"]),
                        "entity_id": str(fact["entity_id"]),
                        "predicate": str(fact["predicate"]),
                        "value": str(fact["value"]),
                        "reason": str(rr["reason"]),
                    })
                    if target_ast is not None:
                        target_ast["facts"].append(fact)
                        if fact["status"] == "ACTIVE":
                            target_ast["active_count"] += 1
                    if kind == "unified":
                        mem_ids = {n["id"] for n in mem_bundle["nodes"]}
                        if fact["entity_id"] in mem_ids and target_ast is not None:
                            ast_edges.append({
                                "source": str(fact["entity_id"]),
                                "target": target_ast["id"],
                                "type": f"LINKED ({rr['reason']})",
                                "status": str(fact["status"]),
                                "confidence": "EXTRACTED",
                                "graph_kind": "bridge",
                            })
            except Exception:
                pass

        # Connect unlinked scoped entities (project:<id>/<local>) to their project:<id> root node
        # so freshly scanned workspaces form coherent hubs instead of isolated dots.
        if kind in {"memory", "unified"}:
            present_ids = {n["id"] for n in mem_bundle["nodes"]}
            linked_pairs = {
                (e["source"], e["target"]) for e in mem_bundle["edges"]
            } | {(e["target"], e["source"]) for e in mem_bundle["edges"]}
            for n in list(mem_bundle["nodes"]):
                nid = n["id"]
                parsed = parse_subject(nid)
                if parsed and parsed.kind == "project" and parsed.local:
                    root_id = f"project:{parsed.owner_id}"
                    if root_id not in present_ids and layer in {"all", "config"}:
                        present_ids.add(root_id)
                        mem_bundle["nodes"].append({
                            "id": root_id,
                            "label": parsed.owner_id,
                            "layer": "config",
                            "cluster": parsed.owner_id,
                            "graph_kind": "memory",
                            "facts": [],
                            "active_count": 0,
                            "historical_count": 0,
                            "disputed_count": 0,
                            "cascade_count": 0,
                            "degree": 0,
                            "summary": f"Project hub: {parsed.owner_id}",
                        })
                    if root_id in present_ids and (nid, root_id) not in linked_pairs:
                        linked_pairs.add((root_id, nid))
                        linked_pairs.add((nid, root_id))
                        mem_bundle["edges"].append({
                            "source": root_id,
                            "target": nid,
                            "type": "CONTAINS",
                            "status": "ACTIVE",
                            "confidence": "EXTRACTED",
                            "graph_kind": "hierarchy",
                        })

        # Compute degree & clusters for combined nodes
        all_nodes = (mem_bundle["nodes"] if kind in {"memory", "unified"} else []) + ast_nodes
        all_edges = (mem_bundle["edges"] if kind in {"memory", "unified"} else []) + ast_edges
        deg: dict[str, int] = {}
        for e in all_edges:
            deg[e["source"]] = deg.get(e["source"], 0) + 1
            deg[e["target"]] = deg.get(e["target"], 0) + 1
        clusters: dict[str, int] = {}
        for n in all_nodes:
            n["degree"] = max(n.get("degree", 0), deg.get(n["id"], 0))
            if not n.get("cluster"):
                parsed = parse_subject(n["id"])
                if parsed and parsed.local:
                    n["cluster"] = parsed.local.split(":")[0].split("/")[0]
                else:
                    n["cluster"] = n.get("layer", "general")
            cl = str(n["cluster"])
            clusters[cl] = clusters.get(cl, 0) + 1

        total_nodes_count = len(all_nodes)
        total_edges_count = len(all_edges)
        disputed_nodes_count = sum(1 for n in all_nodes if n.get("disputed_count", 0) > 0)
        cascade_alert_count = sum(1 for n in all_nodes if n.get("cascade_count", 0) > 0)
        truncated = total_nodes_count > max_nodes
        if truncated:
            # Keep highest-priority nodes (disputed/cascade alerts, then highest degree, then active facts)
            ranked = sorted(
                all_nodes,
                key=lambda n: (
                    1 if (n.get("disputed_count", 0) > 0 or n.get("cascade_count", 0) > 0) else 0,
                    int(n.get("degree", 0)),
                    int(n.get("active_count", 0)),
                    str(n.get("id", "")),
                ),
                reverse=True,
            )
            all_nodes = ranked[:max_nodes]
            kept_ids = {n["id"] for n in all_nodes}
            all_edges = [
                e for e in all_edges
                if e.get("source") in kept_ids and e.get("target") in kept_ids
            ]
            claim_refs = [
                cr for cr in claim_refs
                if cr.get("node_id") in kept_ids or f"ast:{cr.get('node_id')}" in kept_ids
            ]

        return {
            "kind": kind,
            "project_id": pid,
            "nodes": all_nodes,
            "edges": all_edges,
            "clusters": [{"name": k, "count": v} for k, v in sorted(clusters.items(), key=lambda kv: (-kv[1], kv[0]))],
            "communities": mem_bundle.get("communities", []),
            "god_nodes": mem_bundle.get("god_nodes", []),
            "claim_refs": claim_refs,
            "summary": {
                "total_nodes": total_nodes_count,
                "total_edges": total_edges_count,
                "returned_nodes": len(all_nodes),
                "returned_edges": len(all_edges),
                "truncated": truncated,
                "max_nodes": max_nodes,
                "memory_nodes": len(mem_bundle["nodes"]) if kind in {"memory", "unified"} else 0,
                "code_nodes": len(ast_nodes),
                "disputed_nodes": disputed_nodes_count,
                "cascade_alert_nodes": cascade_alert_count,
            },
        }

    @router.get("/facts")
    def api_facts(
        project: str | None = None,
        status: str | None = None,
        predicate: str | None = None,
        q: str | None = None,
        as_of: str | None = None,
        known_at: str | None = None,
        limit: int = Query(default=250, ge=1, le=2000),
    ) -> dict[str, Any]:
        parsed_as_of = None
        if as_of and as_of.strip():
            try:
                parsed_as_of = ensure_utc(as_of.strip())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid as_of timestamp") from exc
        if known_at and known_at.strip():
            try:
                ensure_utc(known_at.strip())
                rep = replay_store(mm.store, mm.cfg, known_at=known_at.strip(), persist=False)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid known_at timestamp") from exc
            facts = [
                {
                    "fact_id": f.fact_id,
                    "entity_id": f.entity_id,
                    "predicate": f.predicate,
                    "value": f.value,
                    "value_norm": f.value_norm,
                    "polarity": int(f.polarity),
                    "context": dict(f.context),
                    "valid_from": f.valid_from.isoformat(),
                    "valid_to": f.valid_to.isoformat() if f.valid_to else None,
                    "recorded_at": f.recorded_at.isoformat(),
                    "status": f.status.value,
                    "status_reason": f.status_reason,
                    "episode_id": f.episode_id,
                    "trust": f.trust,
                    "confidence": f.confidence,
                }
                for f in rep["facts"].values()
            ]
        else:
            statuses = [s.strip().upper() for s in status.split(",") if s.strip()] if status else None
            facts = mm.store.list_facts(predicate=predicate or None, statuses=statuses)

        # Attach episode quote previews cleanly in one lookup
        ep_ids = list({str(f["episode_id"]) for f in facts if f.get("episode_id")})
        events_map = mm.store.get_events_by_ids(ep_ids) if ep_ids else {}
        claim_ids = [str(f["fact_id"]) for f in facts if f.get("fact_id")]
        claim_events = mm.store.get_events_by_ids(claim_ids) if claim_ids else {}

        q_low = (q or "").strip().lower()
        filtered: list[dict[str, Any]] = []
        for f in facts:
            if not _match_project(str(f["entity_id"]), project):
                continue
            if status and known_at:
                allowed_st = {s.strip().upper() for s in status.split(",") if s.strip()}
                if str(f.get("status", "")).upper() not in allowed_st:
                    continue
            if parsed_as_of is not None:
                vf = ensure_utc(f["valid_from"])
                vt = ensure_utc(f["valid_to"]) if f.get("valid_to") else None
                if not (vf <= parsed_as_of and (vt is None or parsed_as_of < vt)):
                    continue
            ce = claim_events.get(str(f["fact_id"]))
            quote = ""
            src_cls = ""
            if ce is not None:
                quote = str(ce.payload.get("quote") or "")
                if not quote and ce.payload.get("quote_sha256"):
                    quote = mm.store.get_blob(str(ce.payload["quote_sha256"])) or ""
                src_cls = str(ce.payload.get("source_class") or "")
            if not src_cls:
                ep = events_map.get(str(f.get("episode_id", "")))
                if ep is not None:
                    src_cls = str(ep.payload.get("source_class") or "")
            if q_low and q_low not in f"{f['entity_id']} {f['predicate']} {f['value']} {quote}".lower():
                continue
            filtered.append({**f, "quote": quote, "source_class": src_cls})

        filtered.sort(key=lambda r: (str(r.get("recorded_at", "")), str(r.get("fact_id", ""))), reverse=True)
        return {"total": len(filtered), "facts": filtered[:limit]}

    @router.get("/facts/{fact_id}/explain")
    def api_explain(fact_id: str) -> dict[str, Any]:
        try:
            res = mm.explain(fact_id)
        except Exception as exc:
            raise HTTPException(status_code=404, detail=f"Fact {fact_id!r} not found") from exc
        if not res or (res.get("fact") is None and res.get("claim") is None):
            raise HTTPException(status_code=404, detail=f"Fact {fact_id!r} not found")
        return res

    @router.get("/history")
    def api_history(
        subject: str,
        predicate: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        ws, entries = _projects()
        ctx = _scope_for(ws, entries, project, scope="project" if project else "all")
        return mm.history(subject=subject, predicate=predicate, scope_ctx=ctx)

    @router.get("/diff")
    def api_diff(
        from_time: str,
        to_time: str,
        subject: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        try:
            res = mm.diff(from_time=from_time, to_time=to_time, subject=subject or None)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc
        if project:
            for key in ("added", "superseded", "newly_disputed", "cascade_invalidated", "retracted", "status_changed"):
                if isinstance(res.get(key), list):
                    res[key] = [
                        item for item in res[key]
                        if _match_project(str(item.get("entity_id", "")), project)
                    ]
        res["project"] = project
        return res

    @router.get("/search")
    def api_search(
        q: str,
        project: str | None = None,
        scope: str = "project",
        limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        ws, entries = _projects()
        pid = project or (entries[0].project_id if len(entries) == 1 else None)
        sf = (ws.workspace_id, pid, scope) if ws is not None and (pid or scope != "project") else None
        enforce_project = bool(pid and scope == "project")
        fetch_limit = min(max(limit * 4, 50), 200) if enforce_project else limit

        if _is_file_db(db_path):
            import re as _re

            extra_ids: list[str] = []
            if pid:
                try:
                    py_mentions = _re.findall(r"[\w./-]+\.py\b", q)
                    if py_mentions:
                        extra_ids = CodeGraphStore(db_path).nearby_fact_ids(pid, py_mentions)
                except Exception:
                    pass
            vi = VectorIndex(db_path)
            vi.sync_from_facts(mm.store.list_facts())
            hits = hybrid_search(mm, vi, q, limit=fetch_limit, scope_filter=sf, extra_fact_ids=extra_ids)
        else:
            rec = mm.recall(query=q, intent="current", scope_ctx=_scope_for(ws, entries, pid, scope))
            hits = rec.get("primary_beliefs", [])[:fetch_limit]

        if enforce_project and pid:
            def _hit_in_project(h: dict[str, Any]) -> bool:
                ent = str(h.get("entity_id") or h.get("entity") or "")
                ctx = h.get("context") if isinstance(h.get("context"), dict) else {}
                ctx_proj = str(ctx.get("project") or "")
                return _match_project(ent, pid) or (ctx_proj == pid)

            hits = [h for h in hits if _hit_in_project(h)][:limit]

        # Enrich hits with verbatim quote + source_class citations
        c_ids = [str(h.get("fact_id") or "") for h in hits if h.get("fact_id")]
        ce_map = mm.store.get_events_by_ids(c_ids) if c_ids else {}
        enriched: list[dict[str, Any]] = []
        for idx, h in enumerate(hits, start=1):
            fid = str(h.get("fact_id") or "")
            ce = ce_map.get(fid)
            quote = ""
            src_cls = str(h.get("source_class") or "")
            if ce is not None:
                quote = str(ce.payload.get("quote") or "")
                if not quote and ce.payload.get("quote_sha256"):
                    quote = mm.store.get_blob(str(ce.payload["quote_sha256"])) or ""
                src_cls = str(ce.payload.get("source_class") or src_cls)
            enriched.append({**h, "citation": idx, "quote": quote, "source_class": src_cls})
        return {"query": q, "hits": enriched}

    @router.get("/codegraph/impact")
    def api_codegraph_impact(file: str, project: str | None = None) -> dict[str, Any]:
        if not _is_file_db(db_path):
            raise HTTPException(status_code=400, detail="Code graph requires a file-backed workspace DB")
        _, entries = _projects()
        pid = project or (entries[0].project_id if len(entries) == 1 else None)
        if not pid:
            raise HTTPException(status_code=400, detail="Select a project to inspect code impact")
        cg = CodeGraphStore(db_path)
        facts_by_id = {f["fact_id"]: f for f in mm.store.list_facts()}
        rep = cg.impact(pid, file, facts_by_id=facts_by_id)
        ex = cg.explain_module(pid, file)
        return {**dataclasses.asdict(rep), "module_summary": ex}

    @router.post("/codegraph/rebuild")
    def api_codegraph_rebuild(
        req: ProjectActionRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _guard_write(authorization, x_agent_id)
        if not _is_file_db(db_path):
            raise HTTPException(status_code=400, detail="Requires file-backed workspace DB")
        ws, entries = _projects()
        pid = req.project or (entries[0].project_id if len(entries) == 1 else None)
        entry = next((e for e in entries if e.project_id == pid), None)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Unknown project {pid!r}")
        proj_dir = _resolve_proj_dir(ws, entry)
        if proj_dir is None or not proj_dir.is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"Project directory for {entry.project_id!r} could not be resolved on disk",
            )
        if _is_file_db(db_path):
            try:
                ProjectRegistry(db_path).set_meta(f"project_root:{entry.project_id}", str(proj_dir))
            except Exception:
                pass
        proj_cfg = _load_proj_cfg(ws, proj_dir)
        ignore = proj_cfg.ignore if proj_cfg else DEFAULT_IGNORE
        cg = CodeGraphStore(db_path)
        stats = cg.build_project(entry.project_id, proj_dir, ignore, full_rebuild=True)
        stats["linked_claims"] = cg.link_claims(entry.project_id, mm.store.list_facts())
        return {"ok": True, "project_id": entry.project_id, **stats}

    @router.get("/verify")
    def api_verify(project: str | None = None) -> dict[str, Any]:
        ws, entries = _projects()
        open_disputes = len(mm.list_disputes().get("disputes", []))
        if project:
            open_disputes = len(
                [
                    d
                    for d in mm.list_disputes().get("disputes", [])
                    if any(_match_project(str(c.get("entity", "")), project) for c in d.get("claims", []))
                ]
            )

        if not _is_file_db(db_path):
            return {
                "project_id": project,
                "ok": open_disputes == 0,
                "commit_stale": False,
                "drifts": [],
                "injections": [],
                "open_disputes": open_disputes,
                "unmapped_predicates": [],
                "warnings": [
                    "Repository drift verification runs locally (`memorymesh verify`); showing synced disputes in cloud mode."
                ],
            }

        if project:
            entry = next((e for e in entries if e.project_id == project), None)
            if entry is None:
                raise HTTPException(status_code=404, detail=f"Unknown project {project!r}")
            targets = [entry]
        else:
            targets = list(entries)

        if not targets:
            return {
                "project_id": project,
                "ok": True,
                "commit_stale": False,
                "drifts": [],
                "injections": [],
                "open_disputes": open_disputes,
                "unmapped_predicates": [],
            }

        all_drifts: list[dict[str, Any]] = []
        all_injections: list[dict[str, Any]] = []
        unmapped: set[str] = set()
        warnings: list[str] = []
        any_stale = False
        head: str | None = None
        last_commit: str | None = None
        verified_count = 0

        for entry in targets:
            proj_dir = _resolve_proj_dir(ws, entry)
            if proj_dir is None or not proj_dir.is_dir():
                warnings.append(
                    f"Project directory for {entry.project_id!r} could not be resolved locally (rel_path={entry.rel_path!r})."
                )
                continue
            if _is_file_db(db_path):
                try:
                    ProjectRegistry(db_path).set_meta(f"project_root:{entry.project_id}", str(proj_dir))
                except Exception:
                    pass
            proj_cfg = _load_proj_cfg(ws, proj_dir)
            ignore = proj_cfg.ignore if proj_cfg else DEFAULT_IGNORE
            rep = verify_project(proj_dir, entry.project_id, mm, ignore=ignore, last_commit=entry.last_commit)
            verified_count += 1
            if len(targets) == 1:
                head = rep.head
                last_commit = rep.last_commit
            any_stale = any_stale or rep.commit_stale
            unmapped.update(rep.unmapped_predicates)
            rep_d = rep.as_dict()
            all_drifts.extend(rep_d["drifts"])
            all_injections.extend(rep_d["injections"])

        error_msg = warnings[0] if (len(targets) == 1 and verified_count == 0 and warnings) else None
        return {
            "project_id": project or (targets[0].project_id if len(targets) == 1 else None),
            "ok": (not all_drifts and not all_injections and not any_stale and error_msg is None),
            "head": head,
            "last_commit": last_commit,
            "commit_stale": any_stale,
            "drifts": all_drifts,
            "injections": all_injections,
            "open_disputes": open_disputes,
            "unmapped_predicates": sorted(unmapped),
            "error": error_msg,
            "warnings": warnings,
        }

    @router.post("/update")
    def api_update(
        req: ProjectActionRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _guard_write(authorization, x_agent_id)
        if not _is_file_db(db_path):
            raise HTTPException(status_code=400, detail="Requires file-backed workspace DB")
        ws, entries = _projects()
        pid = req.project or (entries[0].project_id if len(entries) == 1 else None)
        entry = next((e for e in entries if e.project_id == pid), None)
        if entry is None:
            raise HTTPException(status_code=404, detail=f"Unknown project {pid!r}")
        proj_dir = _resolve_proj_dir(ws, entry)
        if proj_dir is None or not proj_dir.is_dir():
            raise HTTPException(
                status_code=400,
                detail=f"Project directory for {entry.project_id!r} could not be resolved on disk",
            )
        proj_cfg = _load_proj_cfg(ws, proj_dir)
        ignore = proj_cfg.ignore if proj_cfg else DEFAULT_IGNORE
        from memorymesh.scan.emit import MemoryMeshGateway

        reg = ProjectRegistry(db_path)
        bf_commits = req.backfill_history
        if bf_commits == 0 and gitinfo.is_repo(proj_dir):
            has_hist = any(
                f.get("status") == "HISTORICAL" and _match_project(str(f.get("entity_id", "")), entry.project_id)
                for f in mm.store.list_facts()
            )
            if not has_hist:
                bf_commits = 30
        rep = update_project(
            proj_dir,
            entry.project_id,
            ignore,
            gateway=MemoryMeshGateway(mm),
            registry=reg,
            force=req.force,
            backfill_history=bf_commits,
        )
        return {
            "ok": not rep.errors,
            "project_id": rep.project_id,
            "summary": rep.summary(),
            "facts_added": rep.facts_added,
            "facts_updated": rep.facts_updated,
            "facts_removed": rep.facts_removed,
            "files_added": rep.files_added,
            "files_changed": rep.files_changed,
            "files_deleted": rep.files_deleted,
            "errors": rep.errors,
        }

    @router.get("/disputes")
    def api_disputes(project: str | None = None) -> dict[str, Any]:
        bundle = mm.list_disputes()
        disputes = bundle.get("disputes", [])
        if project:
            disputes = [
                d for d in disputes if any(_match_project(str(c.get("entity", "")), project) for c in d.get("claims", []))
            ]
        unmapped_counts: dict[str, dict[str, Any]] = {}
        for f in mm.store.list_facts():
            pred = str(f.get("predicate") or "")
            if not pred.startswith("unmapped:"):
                continue
            if project and not _match_project(str(f.get("entity_id") or ""), project):
                continue
            clean_name = pred[len("unmapped:"):]
            slot = unmapped_counts.setdefault(
                clean_name,
                {
                    "predicate": pred,
                    "name": clean_name,
                    "count": 0,
                    "inferred_type": mm._predicate_registry.resolve(pred).value_type,
                    "sample_value": str(f.get("value") or "")[:80],
                },
            )
            slot["count"] += 1
        review_queue = list(bundle.get("review_queue", []))
        if project:
            rq_claim_ids = [str(item.get("claim_id") or "") for item in review_queue if item.get("claim_id")]
            rq_events = mm.store.get_events_by_ids(rq_claim_ids) if rq_claim_ids else {}
            filtered_rq: list[dict[str, Any]] = []
            for item in review_queue:
                detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
                ent_cand = str(
                    item.get("entity_id")
                    or item.get("entity")
                    or detail.get("entity_id")
                    or detail.get("subject")
                    or ""
                )
                if not ent_cand and item.get("claim_id"):
                    ce = rq_events.get(str(item["claim_id"]))
                    if ce is not None:
                        ent_cand = str(ce.payload.get("subject") or "")
                if ent_cand and _match_project(ent_cand, project):
                    filtered_rq.append(item)
            review_queue = filtered_rq
        return {
            "disputes": disputes,
            "review_queue": review_queue,
            "unmapped_predicates": sorted(unmapped_counts.values(), key=lambda x: (-x["count"], x["name"])),
        }

    @router.post("/disputes/resolve")
    def api_resolve_dispute(
        req: ResolveDisputeRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _guard_write(authorization, x_agent_id)
        acting_agent = authed_agent if auth_guard is not None else req.agent_id
        try:
            return mm.resolve_dispute(
                winner_claim_id=req.winner_claim_id,
                loser_claim_ids=req.loser_claim_ids,
                reason=req.reason,
                resolver_agent_id=acting_agent,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

    @router.post("/remember")
    def api_remember(
        req: RememberRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _guard_write(authorization, x_agent_id)
        acting_agent = authed_agent if auth_guard is not None else req.agent_id
        scrubber = load_scrubber()
        clean_quote = scrub_secrets(scrubber(req.quote))
        clean_value = scrub_secrets(scrubber(req.value))
        hits = detect_injections(f"{req.quote}\n{req.value}\n{req.subject}")
        try:
            sc = SourceClass.EXTERNAL_UNTRUSTED if hits else SourceClass(req.source_class)
            ev_type = EventType(req.event_type)
            basis = EvidenceBasis(req.evidence_basis)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

        if not mm.trust_engine.is_source_class_allowed(acting_agent, sc):
            raise HTTPException(
                status_code=403,
                detail=f"Agent {acting_agent!r} cannot assert source_class {sc.value!r}",
            )

        ws, entries = _projects()
        subject = req.subject.strip()
        if parse_subject(subject) is None:
            pid = req.project or (entries[0].project_id if len(entries) == 1 else None)
            if (req.level == "workspace" and ws is not None) or (req.level == "project" and pid):
                subject = qualify_subject(
                    subject,
                    level=req.level,
                    workspace_id=ws.workspace_id if ws else "cloud",
                    project_id=pid,
                    canonicalize=lambda s: mm._entity_resolver.resolve(s).entity_id,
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
        res = mm.remember(
            subject=subject,
            predicate=req.predicate,
            value=clean_value,
            quote=clean_quote,
            source_id=req.source_id,
            source_class=sc,
            agent_id=acting_agent,
            role=role,
            context=req.context,
            valid_from=req.valid_from or None,
            valid_to=req.valid_to or None,
            event_type=ev_type,
            evidence_basis=basis,
        )
        return {
            **res,
            "injection_detected": bool(hits),
            "injection_rules": [h.rule for h in hits],
        }

    @router.post("/retract")
    def api_retract(
        req: EpisodeActionRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _guard_write(authorization, x_agent_id)
        acting_agent = authed_agent if auth_guard is not None else req.agent_id
        try:
            return mm.retract_episode(req.episode_id, reason=req.reason, retracted_by=acting_agent)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=_safe_error_detail(exc, "Forbidden")) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

    @router.post("/forget")
    def api_forget(
        req: EpisodeActionRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _guard_write(authorization, x_agent_id)
        acting_agent = authed_agent if auth_guard is not None else req.agent_id
        try:
            return mm.forget_episode(req.episode_id, reason=req.reason, redacted_by=acting_agent)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=_safe_error_detail(exc, "Forbidden")) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

    @router.post("/ask")
    def api_ask(req: AskRequest) -> dict[str, Any]:
        ws, entries = _projects()
        pid = req.project or (entries[0].project_id if len(entries) == 1 else None)
        s_ctx = _scope_for(ws, entries, pid, scope=req.scope if req.project else "all")
        res = mm.ask(
            question=req.question,
            agent_id=req.agent_id,
            conversation_history=req.conversation_history,
            session_id=req.session_id,
            scope_ctx=s_ctx,
        )
        parsed = res.get("parsed") or {}
        if parsed.get("intent") == "impact" and parsed.get("target_file") and pid and _is_file_db(db_path):
            try:
                cg = CodeGraphStore(db_path)
                imp = cg.impact(pid, str(parsed["target_file"]))
                res["impact_report"] = {
                    "target_path": imp.target_path,
                    "direct_importers": list(imp.direct_importers),
                    "transitive_importers": list(imp.transitive_importers),
                    "related_tests": list(imp.related_tests),
                }
                res["result"]["primary_beliefs"] = [
                    {
                        "fact_id": f"impact:{imp.target_path}",
                        "entity": imp.target_path,
                        "predicate": "impact_blast_radius",
                        "value": f"{len(imp.direct_importers)} direct importers ({', '.join(imp.direct_importers[:6])}{'...' if len(imp.direct_importers) > 6 else ''}), {len(imp.transitive_importers)} transitive",
                        "status": "ACTIVE",
                        "confidence": 1.0,
                        "valid_from": "",
                    }
                ]
                res["result"]["notes"] = []
            except Exception:
                pass
        # Deterministic codebase category retrieval + offline answer synthesis (works with or without an LLM)
        try:
            res_obj = res.setdefault("result", {})
            beliefs = list(res_obj.get("primary_beliefs") or [])
            disputes = list(res_obj.get("disputes") or [])
            if len(beliefs) < 6 and not disputes:
                q_lower = req.question.lower()
                q_tokens = [
                    tok
                    for tok in re.findall(r"[a-z0-9_-]{3,}", q_lower)
                    if tok not in {"what", "does", "this", "that", "with", "uses", "used", "have", "about", "which", "from", "show", "list", "tell", "exist", "work", "how"}
                ]
                q_tok_set = set(q_tokens)
                candidates = [
                    f for f in mm.store.list_facts()
                    if f.get("status") == "ACTIVE"
                    and f.get("predicate") not in {"file_language", "file_line_count", "file_status", "file_sha256"}
                ]
                if pid:
                    candidates = [f for f in candidates if _match_project(str(f.get("entity_id") or ""), pid)]

                want_routes = bool(q_tok_set & {"route", "routes", "endpoint", "endpoints", "api", "rest", "flask", "fastapi"})
                want_contracts = bool(q_tok_set & {"contract", "contracts", "solidity", "blockchain", "smart", "ethereum", "web3", "sol"})
                want_schemas = bool(q_tok_set & {"database", "table", "tables", "sql", "schema", "schemas", "model", "models", "postgres", "postgresql"})
                want_ui = bool(q_tok_set & {"frontend", "react", "component", "components", "page", "pages", "ui", "jsx", "tsx"})
                want_auth = bool(q_tok_set & {"auth", "authentication", "login", "jwt", "token", "role", "roles"})
                want_overview = bool(q_tok_set & {"stack", "tech", "architecture", "overview", "summary", "purpose", "built"})

                seen_keys = {
                    (str(b.get("entity") or b.get("entity_id") or ""), str(b.get("predicate") or ""), str(b.get("value") or ""))
                    for b in beliefs
                }
                scored: list[tuple[int, dict[str, Any]]] = []
                for f in candidates:
                    ent = str(f.get("entity_id") or "")
                    fp = str(f.get("predicate") or "")
                    val = str(f.get("value") or "")
                    if (ent, fp, val) in seen_keys:
                        continue
                    blob = f"{ent} {fp} {val}".lower()
                    score = sum(2 for tok in q_tokens if tok in blob)
                    if want_routes and fp == "endpoint":
                        score += 6
                    if want_contracts and (".sol" in ent.lower() or "blockchain" in ent.lower() or "contract" in val.lower() or fp == "smart_contract"):
                        score += 6
                    if want_schemas and (fp in {"schema", "database"} or "/models/" in ent.lower()):
                        score += 6
                    if want_ui and fp in {"ui_component", "frontend_framework"}:
                        score += 6
                    if want_auth and (fp in {"auth_method", "auth_flow"} or "auth" in ent.lower() or "jwt" in blob or "login" in blob):
                        score += 6
                    if want_overview and (not ent.startswith("project:") or "/" not in ent):
                        score += 6
                        if fp in {"framework", "frontend_framework", "database", "deploy_target", "architecture", "auth_method", "security_policy", "schema", "feature", "unmapped:primary_purpose"}:
                            score += 2
                    if score > 0:
                        scored.append((score, f))

                if not scored and not beliefs:
                    for f in candidates:
                        ent = str(f.get("entity_id") or "")
                        if not ent.startswith("project:") or "/" not in ent:
                            scored.append((1, f))

                scored.sort(key=lambda kv: (-kv[0], str(kv[1].get("entity_id") or "")))
                limit_extra = max(0, 18 - len(beliefs))
                top_facts = [f for _, f in scored[:limit_extra]]
                if top_facts:
                    ce_map = mm.store.get_events_by_ids([str(f["fact_id"]) for f in top_facts if f.get("fact_id")])
                    for f in top_facts:
                        fid = str(f.get("fact_id") or "")
                        ce = ce_map.get(fid)
                        qtxt = ""
                        if ce is not None:
                            qtxt = str(ce.payload.get("quote") or "")
                            if not qtxt and ce.payload.get("quote_sha256"):
                                qtxt = mm.store.get_blob(str(ce.payload["quote_sha256"])) or ""
                        beliefs.append({**f, "entity": f.get("entity_id"), "quote": qtxt})
                    res_obj["primary_beliefs"] = beliefs

            if beliefs or disputes:
                facts_lines = [
                    f"- {b.get('entity') or b.get('entity_id')}.{b.get('predicate')} = {b.get('value')} (status={b.get('status')})"
                    + (f" — quote: {b.get('quote')}" if b.get("quote") else "")
                    for b in beliefs[:20]
                ]
                disp_lines = [
                    f"- DISPUTE on {d.get('entity_id')}.{d.get('predicate')}: "
                    + " vs ".join(str(c.get("value")) for c in (d.get("claims") or []))
                    for d in disputes[:5]
                ]
                # Synthesize deterministic grounded summary when offline (or as fallback)
                if not res_obj.get("answer"):
                    summary_parts = []
                    if disputes:
                        summary_parts.append("Open disputes: " + "; ".join(
                            f"{d.get('entity_id')}.{d.get('predicate')} ({' vs '.join(str(c.get('value')) for c in (d.get('claims') or []))})"
                            for d in disputes[:3]
                        ))
                    if beliefs:
                        summary_parts.append("; ".join(
                            f"{b.get('entity') or b.get('entity_id')}.{b.get('predicate')} = {b.get('value')}"
                            for b in beliefs[:8]
                        ))
                    synth = " | ".join(summary_parts)
                    res_obj["answer"] = synth
                    res["answer"] = synth

                if is_llm_configured():
                    prompt = (
                        "Answer the user's question concisely (2-5 sentences or compact bullets) using ONLY the grounded facts and disputes below. "
                        "If there is a dispute, explicitly state the conflicting values and do not pick a winner.\n\n"
                        f"Question: {req.question}\n\n"
                        "Active Beliefs:\n" + ("\n".join(facts_lines) or "(none)") + "\n\n"
                        "Open Disputes:\n" + ("\n".join(disp_lines) or "(none)")
                    )
                    llm_ans = chat_completion([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=1600)
                    if llm_ans:
                        res["llm_answer"] = llm_ans
                        res["answer"] = llm_ans
                        res_obj["answer"] = llm_ans
        except Exception:
            pass
        return {**res, "project_id": pid, "workspace_id": ws.workspace_id if ws else None}

    @router.post("/context")
    def api_context(req: ContextRequest) -> dict[str, Any]:
        ws, entries = _projects()
        if not _is_file_db(db_path):
            from memorymesh.tokens import estimate_tokens, truncate_to_tokens

            pid = req.project or (entries[0].project_id if len(entries) == 1 else "cloud")
            s_ctx = _scope_for(ws, entries, req.project, scope=req.scope if req.project else "all")
            rec = mm.recall(query=req.query or "", intent="current", scope_ctx=s_ctx)
            beliefs = rec.get("primary_beliefs") or []
            disputes = mm.list_disputes().get("disputes") or []
            if req.project:
                disputes = [
                    d
                    for d in disputes
                    if any(_match_project(str(c.get("entity", "")), req.project) for c in d.get("claims", []))
                ]
            lines = [f"# MemoryMesh Cloud Context ({pid})"]
            if disputes:
                lines.append(f"\n## Open disputes ({len(disputes)})")
                for d in disputes[:10]:
                    claims = d.get("claims") or []
                    vals = " vs ".join(str(c.get("value", "")) for c in claims[:3])
                    lines.append(f"- {d.get('entity_id', '')}.{d.get('predicate', '')}: {vals}")
            if beliefs:
                lines.append(f"\n## Active beliefs ({len(beliefs)})")
                for b in beliefs[:40]:
                    ent = b.get("entity") or b.get("entity_id") or ""
                    lines.append(f"- {ent}.{b.get('predicate', '')} = {b.get('value', '')}")
            text = truncate_to_tokens("\n".join(lines), max(200, int(req.budget_tokens)))
            return {
                "text": text,
                "tokens": estimate_tokens(text),
                "budget": max(200, int(req.budget_tokens)),
                "project_id": pid,
                "included": ["disputes", "facts"] if beliefs else ["disputes"],
                "omitted": {},
                "diagnostics": ["Cloud mode context preview built from synced Supabase events."],
            }
        if ws is None or not entries:
            raise HTTPException(status_code=400, detail="Context preview requires an initialized workspace project")
        pid = req.project or entries[0].project_id
        entry = next((e for e in entries if e.project_id == pid), None)
        if entry is not None:
            proj_dir = resolve_entry_dir(ws, db_path, entry)
            loc = Located(
                ws=Workspace(root=proj_dir, workspace_id=ws.workspace_id),
                db_path=Path(db_path),
                projects=entries,
                project=dataclasses.replace(entry, rel_path="."),
                start=proj_dir,
            )
        else:
            loc = locate(path=str(ws.root), project_id=pid)
        ctx = build_context(loc, query=req.query, budget_tokens=req.budget_tokens, scope=req.scope, mesh=mm)
        return ctx.as_dict()

    @router.get("/wiki")
    def api_wiki(project: str | None = None) -> dict[str, Any]:
        ws, entries = _projects()
        all_facts_raw = mm.store.list_facts()
        all_facts = list(all_facts_raw)
        if project:
            pid_low = project.strip().lower()
            all_facts = [
                f for f in all_facts
                if _match_project(str(f.get("entity_id", "")), project)
                or str(f.get("entity_id", "")).strip().lower() == pid_low
            ]

        # Load verbatim quotes and source provenance from CLAIM/EPISODE events
        claim_quotes: dict[str, tuple[str | None, str | None, str | None]] = {}
        try:
            import json as _j
            with mm.store._write_lock:
                claim_rows = mm.store.conn.execute("SELECT event_id, payload FROM events WHERE kind='CLAIM'").fetchall()
            for row in claim_rows:
                pl = _j.loads(row["payload"])
                cid = pl.get("claim_id") or row["event_id"]
                qtxt = pl.get("quote")
                if not qtxt and pl.get("quote_sha256"):
                    qtxt = mm.store.get_blob(str(pl["quote_sha256"]))
                claim_quotes[str(cid)] = (qtxt, pl.get("source_id"), pl.get("source_class"))
        except Exception:
            pass

        def _confidence_label(status: str, src_cls: str | None, conf: Any) -> str:
            if status == "DISPUTED":
                return "Disputed"
            if src_cls in {"SYSTEM_OF_RECORD", "VERIFIED_TOOL", "AUTHORITATIVE_USER", "DOCUMENT"}:
                return "Verified"
            if src_cls in {"UNVERIFIED_CHAT", "EXTERNAL_UNTRUSTED"} or (isinstance(conf, (int, float)) and conf < 0.55):
                return "Needs review"
            return "Inferred"

        def _human_pred(p: Any) -> str:
            s = str(p or "").strip()
            if s.lower().startswith("unmapped:"):
                s = s[len("unmapped:"):]
            return s.replace("_", " ")

        def _proj_of_ent(ent_id: str) -> str | None:
            ps = parse_subject(ent_id)
            if ps and ps.kind == "project":
                return ps.owner_id
            return None

        pages_by_entity: dict[str, dict[str, Any]] = {}
        collapsed_configs_by_proj: dict[str, list[dict[str, Any]]] = {}
        collapsed_config_seen: dict[str, set[tuple[str, str]]] = {}
        collapsed_config_fact_ids: dict[str, set[str]] = {}

        for f in all_facts:
            raw_ent = str(f.get("entity_id") or "").strip()
            if not raw_ent:
                continue
            # Collapse noisy per-dep / per-env scanner sub-entities into their parent project Wiki page
            if raw_ent.startswith("project:") and "/" in raw_ent:
                proj_root, sub = raw_ent.split("/", 1)
                if sub.startswith(("dep.", "env:", "dockerfile:", "compose:", "ci:", "make:")):
                    ent = proj_root
                else:
                    ent = raw_ent
            else:
                ent = raw_ent
            page = pages_by_entity.setdefault(
                ent,
                {
                    "entity_id": ent,
                    "project_id": _proj_of_ent(ent),
                    "title": ent.split("/", 1)[-1] if ent.startswith("project:") else ent,
                    "kind": "project" if ent.startswith("project:") else ("code" if ent.startswith("code:") else "entity"),
                    "active_facts": [],
                    "proposals": [],
                    "decisions": [],
                    "disputes": [],
                    "historical_facts": [],
                    "cascade_warnings": [],
                },
            )
            st = str(f.get("status", ""))
            pred = str(f.get("predicate", ""))
            raw_pred = f"{raw_ent.split('/', 1)[1]}" if (raw_ent != ent and "/" in raw_ent) else pred
            clean_pred = raw_pred[len("unmapped:"):] if raw_pred.lower().startswith("unmapped:") else raw_pred
            q_txt, s_id, s_cls = claim_quotes.get(str(f.get("fact_id", "")), (None, None, None))
            entry = {
                "fact_id": f.get("fact_id"),
                "predicate": clean_pred,
                "value": f.get("value"),
                "status": st,
                "confidence": f.get("confidence"),
                "confidence_label": _confidence_label(st, s_cls, f.get("confidence")),
                "trust": f.get("trust"),
                "valid_from": f.get("valid_from"),
                "valid_to": f.get("valid_to"),
                "context": f.get("context") or {},
                "quote": f.get("quote") or q_txt,
                "source_id": s_id,
                "source_class": s_cls,
            }
            if raw_ent != ent and st == "ACTIVE":
                p_owner = _proj_of_ent(ent)
                if p_owner:
                    fid_str = str(entry.get("fact_id") or "")
                    if fid_str:
                        collapsed_config_fact_ids.setdefault(p_owner, set()).add(fid_str)
                    dedupe_key = (str(entry.get("predicate") or ""), str(entry.get("value") or "").strip())
                    seen_cfg = collapsed_config_seen.setdefault(p_owner, set())
                    if dedupe_key not in seen_cfg:
                        seen_cfg.add(dedupe_key)
                        collapsed_configs_by_proj.setdefault(p_owner, []).append(entry)
            if st == "DISPUTED":
                page["disputes"].append(entry)
            elif st == "HISTORICAL":
                page["historical_facts"].append(entry)
            elif st == "INVALIDATED_BY_CASCADE":
                page["cascade_warnings"].append(entry)
            elif st == "ACTIVE":
                if pred == "proposed_change":
                    page["proposals"].append(entry)
                elif pred == "decision":
                    page["decisions"].append(entry)
                else:
                    page["active_facts"].append(entry)

        def _clean_readme_excerpt(raw_md: str, limit: int = 2400) -> str:
            txt = re.sub(r"<!--.*?-->", "", raw_md, flags=re.S)
            txt = re.sub(r"<(?:img|br|hr|source|meta|link)\b[^>]*>", " ", txt, flags=re.I)
            txt = re.sub(
                r"<h([1-6])\b[^>]*>(.*?)</h\1>",
                lambda m: f"\n{'#' * int(m.group(1))} {m.group(2).strip()}\n",
                txt,
                flags=re.I | re.S,
            )
            txt = re.sub(r"</?[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^>]*)?>", "", txt)
            txt = re.sub(r"\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)", "", txt)
            txt = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", txt)
            txt = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", txt)
            txt = html.unescape(txt)
            in_code = False
            cleaned_lines: list[str] = []
            blank_run = 0
            for raw_ln in txt.splitlines():
                if raw_ln.strip().startswith("```"):
                    in_code = not in_code
                    cleaned_lines.append(raw_ln.strip())
                    blank_run = 0
                    continue
                ln = raw_ln.rstrip() if in_code else raw_ln.strip()
                if not ln:
                    blank_run += 1
                    if blank_run <= 1 and cleaned_lines:
                        cleaned_lines.append("")
                else:
                    blank_run = 0
                    cleaned_lines.append(ln)
            return "\n".join(cleaned_lines).strip()[:limit]

        # Attach linked README / code summary for connected projects
        project_readmes: dict[str, str] = {}
        for e in entries:
            proj_dir = _resolve_proj_dir(ws, e)
            if proj_dir is None:
                continue
            readme_path = proj_dir / "README.md"
            if readme_path.is_file():
                try:
                    project_readmes[f"project:{e.project_id}"] = _clean_readme_excerpt(
                        readme_path.read_text(encoding="utf-8", errors="ignore")
                    )
                except OSError:
                    pass

        # Build entity relationship links across active facts for clickable navigation
        ent_by_local: dict[str, str] = {}
        for ent_key in pages_by_entity:
            loc_name = ent_key.split("/", 1)[-1] if "/" in ent_key else ent_key
            ent_by_local[loc_name.strip().lower()] = ent_key
        outgoing_rels: dict[str, list[dict[str, str]]] = {}
        incoming_rels: dict[str, list[dict[str, str]]] = {}
        for ent_key, pg in pages_by_entity.items():
            for af in pg["active_facts"]:
                target_key = ent_by_local.get(str(af.get("value") or "").strip().lower())
                if target_key and target_key != ent_key:
                    outgoing_rels.setdefault(ent_key, []).append({
                        "predicate": _human_pred(af["predicate"]),
                        "target_id": target_key,
                        "target_title": pages_by_entity[target_key]["title"],
                    })
                    incoming_rels.setdefault(target_key, []).append({
                        "predicate": _human_pred(af["predicate"]),
                        "source_id": ent_key,
                        "source_title": pg["title"],
                    })

        memory_pages: list[dict[str, Any]] = []
        for ent, page in sorted(pages_by_entity.items(), key=lambda kv: (-len(kv[1]["active_facts"]) - len(kv[1]["disputes"]), kv[0])):
            if ent in project_readmes and project_readmes[ent]:
                page["readme_excerpt"] = project_readmes[ent]

            agent_art = None
            filtered_active = []
            for af in page["active_facts"]:
                if af.get("predicate") == "wiki_article" and agent_art is None:
                    agent_art = str(af.get("value") or "")
                else:
                    filtered_active.append(af)
            page["active_facts"] = filtered_active
            page["agent_article"] = agent_art

            parts: list[str] = []
            title = page["title"]
            if page["active_facts"]:
                highlights = ", ".join(
                    f"{_human_pred(f['predicate'])} is {f['value']}"
                    + (f" ({','.join(f'{k}={v}' for k, v in (f.get('context') or {}).items())})" if f.get("context") else "")
                    for f in page["active_facts"][:4]
                )
                parts.append(f"{title} currently has verified state where {highlights}.")
            else:
                parts.append(f"{title} is tracked in MemoryMesh with no uncontested active attributes right now.")

            if page["disputes"]:
                d_vals = " vs. ".join(f"{d['value']} ({_human_pred(d['predicate'])})" for d in page["disputes"][:3])
                parts.append(
                    f"Attention: there are {len(page['disputes'])} conflicting claims awaiting resolution ({d_vals})."
                )
            if page["decisions"] or page["proposals"]:
                dp_items = [d["value"] for d in (page["decisions"] + page["proposals"])[:2]]
                parts.append(f"Recorded decisions and proposals include: {'; '.join(dp_items)}.")
            if page["historical_facts"]:
                h0 = page["historical_facts"][0]
                parts.append(
                    f"Historically, {_human_pred(h0['predicate'])} was {h0['value']} "
                    f"({str(h0.get('valid_from') or '')[:10]} to {str(h0.get('valid_to') or 'superseded')[:10]}), "
                    f"with {len(page['historical_facts'])} archived transition(s) preserved for time-travel."
                )
            if page["cascade_warnings"]:
                c0 = page["cascade_warnings"][0]
                parts.append(
                    f"Dependency cascade alert: {_human_pred(c0['predicate'])}={c0['value']} was automatically invalidated after a premise change."
                )

            page["narrative"] = " ".join(parts)
            page["summary"] = (
                f"{len(page['active_facts'])} active beliefs · "
                f"{len(page['decisions']) + len(page['proposals'])} decisions/proposals · "
                f"{len(page['disputes'])} disputes · "
                f"{len(page['historical_facts'])} historical"
            )
            page["category"] = "memory"
            page["relationships"] = {
                "outgoing": outgoing_rels.get(ent, []),
                "incoming": incoming_rels.get(ent, []),
            }
            memory_pages.append(page)

        # Auto-generate Overview + Detailed Code Subsystem Wiki pages from ws_code_nodes / ws_code_edges
        overview_pages: list[dict[str, Any]] = []
        subsystem_pages: list[dict[str, Any]] = []
        target_projects = [e for e in entries if (not project or e.project_id == project)]

        if _is_file_db(db_path) and target_projects:
            try:
                CodeGraphStore(db_path)
                conn = mm.store.conn

                def _subsys_key(rel: str) -> str:
                    parts = rel.replace("\\", "/").split("/")
                    if len(parts) == 1:
                        return "root"
                    if parts[0] in {"src", "backend", "frontend"} and len(parts) >= 3:
                        return f"{parts[0]}/{parts[1]}"
                    return parts[0]

                for proj_entry in target_projects:
                    pid_code = proj_entry.project_id
                    with mm.store._write_lock:
                        c_nodes = conn.execute(
                            "SELECT node_id, kind, path, name, lang FROM ws_code_nodes WHERE project_id=?",
                            (pid_code,),
                        ).fetchall()
                        c_edges = conn.execute(
                            "SELECT src, dst, kind FROM ws_code_edges WHERE project_id=?",
                            (pid_code,),
                        ).fetchall()
                    if not c_nodes:
                        continue

                    subsys_files: dict[str, list[dict[str, Any]]] = {}
                    subsys_syms: dict[str, list[dict[str, Any]]] = {}
                    file_to_subsys: dict[str, str] = {}
                    file_sym_counts: dict[str, int] = {}
                    node_out_deg: dict[str, int] = {}
                    node_in_deg: dict[str, int] = {}
                    file_out_targets: dict[str, set[str]] = {}
                    file_in_sources: dict[str, set[str]] = {}

                    for e in c_edges:
                        src_id = str(e["src"])
                        dst_id = str(e["dst"])
                        ek = str(e["kind"])
                        node_out_deg[src_id] = node_out_deg.get(src_id, 0) + 1
                        node_in_deg[dst_id] = node_in_deg.get(dst_id, 0) + 1
                        if ek in {"imports", "references"}:
                            file_out_targets.setdefault(src_id, set()).add(dst_id)
                            file_in_sources.setdefault(dst_id, set()).add(src_id)

                    for r in c_nodes:
                        nid = str(r["node_id"])
                        rel = str(r["path"]).replace("\\", "/")
                        sk = _subsys_key(rel)
                        file_to_subsys[nid] = sk
                        if r["kind"] == "file":
                            subsys_files.setdefault(sk, []).append(
                                {
                                    "node_id": nid,
                                    "path": rel,
                                    "name": str(r["name"]),
                                    "lang": str(r["lang"]),
                                    "out_edges": len(file_out_targets.get(nid, set())),
                                    "in_edges": len(file_in_sources.get(nid, set())),
                                    "is_test": ("test" in rel.lower().split("/")[-1]) or ("/tests/" in f"/{rel.lower()}"),
                                }
                            )
                        else:
                            file_sym_counts[rel] = file_sym_counts.get(rel, 0) + 1
                            subsys_syms.setdefault(sk, []).append(
                                {
                                    "node_id": nid,
                                    "kind": str(r["kind"]),
                                    "name": str(r["name"]),
                                    "path": rel,
                                    "lang": str(r["lang"]),
                                    "in_deg": node_in_deg.get(nid, 0),
                                    "out_deg": node_out_deg.get(nid, 0),
                                    "score": node_in_deg.get(nid, 0) * 2 + node_out_deg.get(nid, 0),
                                }
                            )

                    out_links: dict[str, dict[str, int]] = {}
                    in_links: dict[str, dict[str, int]] = {}
                    for e in c_edges:
                        if str(e["kind"]) not in {"imports", "calls", "references", "inherits"}:
                            continue
                        s_sub = file_to_subsys.get(str(e["src"]))
                        d_sub = file_to_subsys.get(str(e["dst"]))
                        if s_sub and d_sub and s_sub != d_sub:
                            out_links.setdefault(s_sub, {})[d_sub] = out_links.get(s_sub, {}).get(d_sub, 0) + 1
                            in_links.setdefault(d_sub, {})[s_sub] = in_links.get(d_sub, {}).get(s_sub, 0) + 1

                    # Map project-scoped memory beliefs for cross-linking into overview & subsystems
                    proj_mem_pages = [p for p in memory_pages if p.get("project_id") == pid_code]
                    proj_all_facts = [af for p in proj_mem_pages for af in p.get("active_facts", [])]
                    total_files = sum(len(v) for v in subsys_files.values())
                    total_syms = sum(len(v) for v in subsys_syms.values())
                    lang_counts: dict[str, int] = {}
                    for fl in subsys_files.values():
                        for fi in fl:
                            lg = fi["lang"] or "unknown"
                            lang_counts[lg] = lang_counts.get(lg, 0) + 1

                    # Top subsystem architecture diagram for Overview
                    ranked_subs = sorted(subsys_files.items(), key=lambda kv: (-len(kv[1]), kv[0]))
                    top_sub_names = [sk for sk, _ in ranked_subs[:12]]
                    ov_diag_nodes = [
                        {
                            "id": f"subsystem:{pid_code}:{sk}",
                            "label": f"{sk}/" if sk != "root" else "root/",
                            "files": len(subsys_files[sk]),
                            "symbols": len(subsys_syms.get(sk, [])),
                            "role": "core" if (len(in_links.get(sk, {})) >= len(out_links.get(sk, {}))) else "caller",
                        }
                        for sk in top_sub_names
                    ]
                    ov_diag_edges = []
                    top_sub_set = set(top_sub_names)
                    for s_sub, targets in out_links.items():
                        if s_sub not in top_sub_set:
                            continue
                        for d_sub, cnt in sorted(targets.items(), key=lambda kv: -kv[1])[:5]:
                            if d_sub in top_sub_set:
                                ov_diag_edges.append({
                                    "source": f"subsystem:{pid_code}:{s_sub}",
                                    "target": f"subsystem:{pid_code}:{d_sub}",
                                    "count": cnt,
                                })

                    lang_summary = ", ".join(f"{k} ({v})" for k, v in sorted(lang_counts.items(), key=lambda kv: -kv[1])[:6])
                    ov_narrative = (
                        f"{proj_entry.name} (`{pid_code}`) indexes {total_files} source files and {total_syms} symbols "
                        f"across {len(subsys_files)} subsystems ({lang_summary}), paired with {len(proj_all_facts)} verified memory beliefs."
                    )
                    proj_root_page = pages_by_entity.get(f"project:{pid_code}")
                    cfg_fact_ids = collapsed_config_fact_ids.get(pid_code, set())
                    root_active_facts = [
                        af for af in (proj_root_page["active_facts"] if proj_root_page else [])
                        if str(af.get("fact_id") or "") not in cfg_fact_ids
                    ]
                    overview_pages.append(
                        {
                            "entity_id": f"overview:{pid_code}",
                            "project_id": pid_code,
                            "title": f"{proj_entry.name} Overview",
                            "kind": "overview",
                            "category": "overview",
                            "summary": f"{total_files} files · {total_syms} symbols · {len(subsys_files)} subsystems · {len(proj_all_facts)} beliefs",
                            "narrative": ov_narrative,
                            "last_scan_at": proj_entry.last_scan_at,
                            "last_commit": proj_entry.last_commit,
                            "diagram": {
                                "title": "Repository Architecture & Subsystem Call Flow",
                                "caption": "Arrows point from caller/importer to callee. Hover a box to trace dependencies; click to open its subsystem page.",
                                "nodes": ov_diag_nodes,
                                "edges": ov_diag_edges,
                            },
                            "subsystem_index": [
                                {
                                    "entity_id": f"subsystem:{pid_code}:{sk}",
                                    "title": f"{sk}/" if sk != "root" else "Repository Root",
                                    "files": len(fl),
                                    "symbols": len(subsys_syms.get(sk, [])),
                                    "langs": sorted({x["lang"] for x in fl}),
                                }
                                for sk, fl in ranked_subs
                            ],
                            "config_facts": collapsed_configs_by_proj.get(pid_code, [])[:35],
                            "readme_excerpt": project_readmes.get(f"project:{pid_code}"),
                            "active_facts": root_active_facts,
                            "proposals": [],
                            "decisions": [],
                            "disputes": proj_root_page["disputes"] if proj_root_page else [],
                            "historical_facts": proj_root_page["historical_facts"] if proj_root_page else [],
                            "cascade_warnings": [],
                        }
                    )

                    # Build rich detailed Subsystem pages
                    for sk, flist in ranked_subs:
                        if not flist:
                            continue
                        flist_sorted = sorted(flist, key=lambda x: (-x["in_edges"] - x["out_edges"], x["path"]))
                        for fitem in flist_sorted:
                            fitem["symbols"] = file_sym_counts.get(fitem["path"], 0)
                        syms_sorted = sorted(
                            subsys_syms.get(sk, []),
                            key=lambda s: (-int(s.get("score", 0)), s["path"], s["name"]),
                        )
                        langs = sorted({fitem["lang"] for fitem in flist_sorted})
                        imports_from = sorted(out_links.get(sk, {}).keys())
                        used_by = sorted(in_links.get(sk, {}).keys())
                        test_files = [f for f in flist_sorted if f.get("is_test")]
                        impl_files = [f for f in flist_sorted if not f.get("is_test")]
                        hub_files = [f["name"] for f in impl_files[:5]]

                        narr = (
                            f"`{sk}/` spans {len(flist_sorted)} source file(s) ({', '.join(langs)}) and defines "
                            f"{len(syms_sorted)} indexed symbols ({len(test_files)} test file(s))."
                        )
                        if hub_files:
                            narr += f" Core entrypoints & load-bearing modules include {', '.join(hub_files)}."
                        if imports_from:
                            narr += f" Outbound dependencies reach {', '.join(imports_from[:6])}."
                        if used_by:
                            narr += f" Imported upstream by {', '.join(used_by[:6])}."

                        # Cross-link memory facts mentioning this subsystem or its filenames
                        sk_tokens = {tok for tok in re.split(r"[^a-z0-9]+", sk.lower()) if len(tok) >= 4}
                        file_names_low = {f["name"].lower() for f in flist_sorted[:25]}
                        related_mem: list[dict[str, Any]] = []
                        for p in proj_mem_pages:
                            if p["entity_id"] == f"project:{pid_code}":
                                continue
                            for af in p.get("active_facts", []):
                                blob = f"{p['title']} {af.get('predicate')} {af.get('value')} {af.get('quote') or ''}".lower()
                                if any(fn in blob for fn in file_names_low) or any(tok in blob for tok in sk_tokens):
                                    related_mem.append({**af, "entity_title": p["title"]})

                        # Build Call-Flow / Wiring Diagram for this subsystem
                        diag_nodes = [{
                            "id": f"subsystem:{pid_code}:{sk}",
                            "label": f"{sk}/" if sk != "root" else "root/",
                            "files": len(flist_sorted),
                            "symbols": len(syms_sorted),
                            "role": "focus",
                        }]
                        diag_edges = []
                        for imp in imports_from[:6]:
                            tid = f"subsystem:{pid_code}:{imp}"
                            diag_nodes.append({
                                "id": tid,
                                "label": f"{imp}/",
                                "files": len(subsys_files.get(imp, [])),
                                "symbols": len(subsys_syms.get(imp, [])),
                                "role": "foundation",
                            })
                            diag_edges.append({"source": f"subsystem:{pid_code}:{sk}", "target": tid, "count": out_links[sk][imp]})
                        for caller in used_by[:6]:
                            if caller == sk:
                                continue
                            cid_node = f"subsystem:{pid_code}:{caller}"
                            if not any(n["id"] == cid_node for n in diag_nodes):
                                diag_nodes.append({
                                    "id": cid_node,
                                    "label": f"{caller}/",
                                    "files": len(subsys_files.get(caller, [])),
                                    "symbols": len(subsys_syms.get(caller, [])),
                                    "role": "caller",
                                })
                            diag_edges.append({"source": cid_node, "target": f"subsystem:{pid_code}:{sk}", "count": in_links[sk][caller]})

                        diag_title = f"{sk}/ Dependency & Call Flow"
                        diag_caption = "Arrows point from importer to imported subsystem. Click any connected subsystem to navigate."
                        if not diag_edges:
                            # Intra-subsystem call/import flow between top functions/files in this subsystem
                            intra_counts: dict[tuple[str, str], int] = {}
                            node_meta: dict[str, tuple[str, str]] = {
                                str(r["node_id"]): (str(r["name"]), str(r["kind"])) for r in c_nodes
                            }
                            for e in c_edges:
                                ek = str(e["kind"])
                                if ek not in {"calls", "imports"}:
                                    continue
                                s_id, d_id = str(e["src"]), str(e["dst"])
                                if s_id != d_id and file_to_subsys.get(s_id) == sk and file_to_subsys.get(d_id) == sk:
                                    intra_counts[(s_id, d_id)] = intra_counts.get((s_id, d_id), 0) + 1
                            top_intra = sorted(intra_counts.items(), key=lambda kv: (-kv[1], kv[0][0]))[:8]
                            if top_intra:
                                diag_nodes = []
                                seen_intra: set[str] = set()
                                for (s_id, d_id), cnt in top_intra:
                                    for nid_i, role_i in ((s_id, "caller"), (d_id, "foundation")):
                                        if nid_i not in seen_intra:
                                            seen_intra.add(nid_i)
                                            nm, kd = node_meta.get(nid_i, (nid_i.split(":")[-1], "code"))
                                            diag_nodes.append({
                                                "id": nid_i,
                                                "label": nm,
                                                "files": 1,
                                                "symbols": node_in_deg.get(nid_i, 0) + node_out_deg.get(nid_i, 0),
                                                "role": "core" if node_in_deg.get(nid_i, 0) >= 2 else role_i,
                                            })
                                    diag_edges.append({"source": s_id, "target": d_id, "count": cnt})
                                diag_title = f"{sk}/ Internal Call & Import Flow"
                                diag_caption = "Arrows point from caller/importer to callee inside this subsystem. Click a node to inspect in Graph Explorer."

                        subsystem_pages.append(
                            {
                                "entity_id": f"subsystem:{pid_code}:{sk}",
                                "project_id": pid_code,
                                "title": f"{sk}/" if sk != "root" else "Repository Root",
                                "kind": "subsystem",
                                "category": "subsystem",
                                "summary": f"{len(flist_sorted)} files · {len(syms_sorted)} symbols · {', '.join(langs)}",
                                "narrative": narr,
                                "last_scan_at": proj_entry.last_scan_at,
                                "last_commit": proj_entry.last_commit,
                                "agent_article": None,
                                "source_files": flist_sorted[:60],
                                "test_files": test_files[:25],
                                "key_symbols": syms_sorted[:30],
                                "wiring": {"imports": imports_from, "imported_by": used_by},
                                "diagram": {
                                    "title": diag_title,
                                    "caption": diag_caption,
                                    "nodes": diag_nodes,
                                    "edges": diag_edges,
                                } if diag_edges else None,
                                "related_memory": related_mem[:15],
                                "active_facts": [],
                                "proposals": [],
                                "decisions": [],
                                "disputes": [],
                                "historical_facts": [],
                                "cascade_warnings": [],
                            }
                        )
            except Exception:
                pass

        # Cloud / memory-only fallback: synthesize Overview + Subsystem pages from project:* /code|doc|config claims
        built_pids = {str(op.get("project_id") or "") for op in overview_pages}
        for proj_entry in target_projects:
            pid_code = proj_entry.project_id
            if pid_code in built_pids:
                continue

            prefix_root = f"project:{pid_code}/"
            code_entities: list[tuple[str, str, str, dict[str, Any]]] = []
            for ent_key, pg in pages_by_entity.items():
                if not ent_key.startswith(prefix_root):
                    continue
                sub = ent_key[len(prefix_root):]
                for kind_prefix, kind_lbl in (("code:", "code"), ("doc:", "doc"), ("config:", "config")):
                    if sub.startswith(kind_prefix):
                        rel = sub[len(kind_prefix):].replace("\\", "/")
                        code_entities.append((ent_key, kind_lbl, rel, pg))
                        break
            if not code_entities:
                continue

            def _cloud_subsys_key(rel: str) -> str:
                parts = rel.replace("\\", "/").split("/")
                if len(parts) == 1:
                    return "root"
                if parts[0] in {"src", "backend", "frontend", "app"} and len(parts) >= 3:
                    return f"{parts[0]}/{parts[1]}"
                return parts[0]

            subsys_files: dict[str, list[dict[str, Any]]] = {}
            subsys_syms: dict[str, list[dict[str, Any]]] = {}
            ent_to_subsys: dict[str, str] = {}
            out_links: dict[str, dict[str, int]] = {}
            in_links: dict[str, dict[str, int]] = {}
            lang_counts: dict[str, int] = {}

            for ent_key, kind_lbl, rel, pg in code_entities:
                sk = _cloud_subsys_key(rel)
                ent_to_subsys[ent_key] = sk

            for ent_key, kind_lbl, rel, pg in code_entities:
                sk = ent_to_subsys[ent_key]
                facts = pg.get("active_facts", [])
                lang = next((str(f["value"]) for f in facts if f.get("predicate") == "file_language"), kind_lbl)
                lang_counts[lang] = lang_counts.get(lang, 0) + 1
                sym_items = [
                    f for f in facts
                    if f.get("predicate") in {"defines_symbol", "ui_component", "endpoint", "schema", "feature"}
                ]
                out_imp = [str(f["value"]) for f in facts if f.get("predicate") == "imports_module"]
                for tgt in out_imp:
                    d_sub = ent_to_subsys.get(tgt)
                    if d_sub and d_sub != sk:
                        out_links.setdefault(sk, {})[d_sub] = out_links.get(sk, {}).get(d_sub, 0) + 1
                        in_links.setdefault(d_sub, {})[sk] = in_links.get(d_sub, {}).get(sk, 0) + 1

                subsys_files.setdefault(sk, []).append(
                    {
                        "node_id": ent_key,
                        "path": rel,
                        "name": rel.rsplit("/", 1)[-1],
                        "lang": lang,
                        "symbols": len(sym_items),
                        "out_edges": len(out_imp),
                        "in_edges": len(incoming_rels.get(ent_key, [])),
                        "is_test": ("test" in rel.lower().split("/")[-1]) or ("/tests/" in f"/{rel.lower()}"),
                    }
                )
                for sfact in sym_items:
                    subsys_syms.setdefault(sk, []).append(
                        {
                            "node_id": ent_key,
                            "kind": str(sfact.get("predicate") or "symbol"),
                            "name": str(sfact.get("value") or ""),
                            "path": rel,
                            "lang": lang,
                            "in_deg": len(incoming_rels.get(ent_key, [])),
                            "out_deg": len(out_imp),
                            "score": len(incoming_rels.get(ent_key, [])) * 2 + len(out_imp) + 1,
                        }
                    )

            ranked_subs = sorted(subsys_files.items(), key=lambda kv: (-len(kv[1]), kv[0]))
            top_sub_names = [sk for sk, _ in ranked_subs[:12]]
            top_sub_set = set(top_sub_names)
            ov_diag_nodes = [
                {
                    "id": f"subsystem:{pid_code}:{sk}",
                    "label": f"{sk}/" if sk != "root" else "root/",
                    "files": len(subsys_files[sk]),
                    "symbols": len(subsys_syms.get(sk, [])),
                    "role": "core" if len(in_links.get(sk, {})) >= len(out_links.get(sk, {})) else "caller",
                }
                for sk in top_sub_names
            ]
            ov_diag_edges = []
            for s_sub, targets in out_links.items():
                if s_sub not in top_sub_set:
                    continue
                for d_sub, cnt in sorted(targets.items(), key=lambda kv: -kv[1])[:5]:
                    if d_sub in top_sub_set:
                        ov_diag_edges.append({
                            "source": f"subsystem:{pid_code}:{s_sub}",
                            "target": f"subsystem:{pid_code}:{d_sub}",
                            "count": cnt,
                        })

            total_files = sum(len(v) for v in subsys_files.values())
            total_syms = sum(len(v) for v in subsys_syms.values())
            proj_root_page = pages_by_entity.get(f"project:{pid_code}")
            cfg_fact_ids = collapsed_config_fact_ids.get(pid_code, set())
            root_active_facts = [
                af for af in (proj_root_page["active_facts"] if proj_root_page else [])
                if str(af.get("fact_id") or "") not in cfg_fact_ids
            ]
            proj_mem_pages = [p for p in memory_pages if p.get("project_id") == pid_code]
            proj_all_facts = [af for p in proj_mem_pages for af in p.get("active_facts", [])]
            lang_summary = ", ".join(f"{k} ({v})" for k, v in sorted(lang_counts.items(), key=lambda kv: -kv[1])[:6])
            ov_narrative = (
                f"{proj_entry.name} (`{pid_code}`) indexes {total_files} source/config/doc files and {total_syms} extracted symbols, routes, contracts, and schemas "
                f"across {len(subsys_files)} subsystems ({lang_summary}), paired with {len(proj_all_facts)} verified memory beliefs."
            )

            overview_pages.append(
                {
                    "entity_id": f"overview:{pid_code}",
                    "project_id": pid_code,
                    "title": f"{proj_entry.name} Overview",
                    "kind": "overview",
                    "category": "overview",
                    "summary": f"{total_files} files · {total_syms} symbols · {len(subsys_files)} subsystems · {len(proj_all_facts)} beliefs",
                    "narrative": ov_narrative,
                    "last_scan_at": proj_entry.last_scan_at,
                    "last_commit": proj_entry.last_commit,
                    "diagram": {
                        "title": "Repository Architecture & Subsystem Import Flow",
                        "caption": "Arrows point from importer to imported subsystem.",
                        "nodes": ov_diag_nodes,
                        "edges": ov_diag_edges,
                    } if ov_diag_nodes else None,
                    "subsystem_index": [
                        {
                            "entity_id": f"subsystem:{pid_code}:{sk}",
                            "title": f"{sk}/" if sk != "root" else "Repository Root",
                            "files": len(fl),
                            "symbols": len(subsys_syms.get(sk, [])),
                            "langs": sorted({x["lang"] for x in fl}),
                        }
                        for sk, fl in ranked_subs
                    ],
                    "config_facts": collapsed_configs_by_proj.get(pid_code, [])[:35],
                    "readme_excerpt": project_readmes.get(f"project:{pid_code}"),
                    "active_facts": root_active_facts,
                    "proposals": [],
                    "decisions": [],
                    "disputes": proj_root_page["disputes"] if proj_root_page else [],
                    "historical_facts": proj_root_page["historical_facts"] if proj_root_page else [],
                    "cascade_warnings": [],
                }
            )

            for sk, flist in ranked_subs:
                if not flist:
                    continue
                flist_sorted = sorted(flist, key=lambda x: (-x["in_edges"] - x["out_edges"], x["path"]))
                syms_sorted = sorted(subsys_syms.get(sk, []), key=lambda s: (-int(s.get("score", 0)), s["path"], s["name"]))
                langs = sorted({fitem["lang"] for fitem in flist_sorted})
                imports_from = sorted(out_links.get(sk, {}).keys())
                used_by = sorted(in_links.get(sk, {}).keys())
                test_files = [f for f in flist_sorted if f.get("is_test")]
                impl_files = [f for f in flist_sorted if not f.get("is_test")]
                hub_files = [f["name"] for f in impl_files[:5]]
                narr = (
                    f"`{sk}/` spans {len(flist_sorted)} file(s) ({', '.join(langs)}) and defines "
                    f"{len(syms_sorted)} indexed symbols, routes, contracts, and components."
                )
                if hub_files:
                    narr += f" Core modules include {', '.join(hub_files)}."
                if imports_from:
                    narr += f" Outbound dependencies reach {', '.join(imports_from[:6])}."
                if used_by:
                    narr += f" Imported upstream by {', '.join(used_by[:6])}."

                diag_nodes = [{
                    "id": f"subsystem:{pid_code}:{sk}",
                    "label": f"{sk}/" if sk != "root" else "root/",
                    "files": len(flist_sorted),
                    "symbols": len(syms_sorted),
                    "role": "focus",
                }]
                diag_edges = []
                for imp in imports_from[:6]:
                    tid = f"subsystem:{pid_code}:{imp}"
                    diag_nodes.append({
                        "id": tid,
                        "label": f"{imp}/",
                        "files": len(subsys_files.get(imp, [])),
                        "symbols": len(subsys_syms.get(imp, [])),
                        "role": "foundation",
                    })
                    diag_edges.append({"source": f"subsystem:{pid_code}:{sk}", "target": tid, "count": out_links[sk][imp]})
                for caller in used_by[:6]:
                    if caller == sk:
                        continue
                    cid_node = f"subsystem:{pid_code}:{caller}"
                    if not any(n["id"] == cid_node for n in diag_nodes):
                        diag_nodes.append({
                            "id": cid_node,
                            "label": f"{caller}/",
                            "files": len(subsys_files.get(caller, [])),
                            "symbols": len(subsys_syms.get(caller, [])),
                            "role": "caller",
                        })
                    diag_edges.append({"source": cid_node, "target": f"subsystem:{pid_code}:{sk}", "count": in_links[sk][caller]})

                subsystem_pages.append(
                    {
                        "entity_id": f"subsystem:{pid_code}:{sk}",
                        "project_id": pid_code,
                        "title": f"{sk}/" if sk != "root" else "Repository Root",
                        "kind": "subsystem",
                        "category": "subsystem",
                        "summary": f"{len(flist_sorted)} files · {len(syms_sorted)} symbols · {', '.join(langs)}",
                        "narrative": narr,
                        "last_scan_at": proj_entry.last_scan_at,
                        "last_commit": proj_entry.last_commit,
                        "agent_article": None,
                        "source_files": flist_sorted[:60],
                        "test_files": test_files[:25],
                        "key_symbols": syms_sorted[:30],
                        "wiring": {"imports": imports_from, "imported_by": used_by},
                        "diagram": {
                            "title": f"{sk}/ Dependency Flow",
                            "caption": "Arrows point from importer to imported subsystem.",
                            "nodes": diag_nodes,
                            "edges": diag_edges,
                        } if diag_edges else None,
                        "related_memory": [],
                        "active_facts": [],
                        "proposals": [],
                        "decisions": [],
                        "disputes": [],
                        "historical_facts": [],
                        "cascade_warnings": [],
                    }
                )

        pages = overview_pages + subsystem_pages + memory_pages
        return {
            "workspace_id": ws.workspace_id if ws else None,
            "projects": [{"project_id": e.project_id, "name": e.name} for e in entries],
            "total_pages": len(pages),
            "pages": pages,
        }

    @router.post("/ingest")
    def api_ingest(
        req: IngestRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        import tempfile
        from memorymesh.capture.extractor import ingest_transcript
        from memorymesh.core.events import iso_utc
        from datetime import datetime, timezone

        authed_agent = _guard_write(authorization, x_agent_id)
        acting_agent = authed_agent if auth_guard is not None else req.agent_id
        raw = req.text.strip()
        if not raw:
            raise HTTPException(status_code=400, detail="Input text cannot be empty")

        occ = req.occurred_at or iso_utc(datetime.now(timezone.utc))
        lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
        jsonl_lines: list[str] = []
        for ln in lines:
            if ln.startswith("{") and ln.endswith("}"):
                jsonl_lines.append(ln)
            else:
                import json as _json
                jsonl_lines.append(
                    _json.dumps(
                        {
                            "role": req.role,
                            "source_id": req.source_id,
                            "source_class": req.source_class,
                            "occurred_at": occ,
                            "text": ln,
                        }
                    )
                )

        llm_fn = None
        if is_llm_configured():
            def _cloud_llm_fn(prompt: str) -> str:
                return chat_completion([{"role": "user", "content": prompt}], temperature=0.0, max_tokens=800) or "[]"
            llm_fn = _cloud_llm_fn

        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tmp:
            tmp.write("\n".join(jsonl_lines) + "\n")
            tmp_path = Path(tmp.name)
        try:
            res = ingest_transcript(mm, tmp_path, agent_id=acting_agent, llm_fn=llm_fn, occurred_at=occ)
        finally:
            tmp_path.unlink(missing_ok=True)
        return res

    @router.post("/projects/connect")
    def api_connect_project(
        req: ConnectProjectRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        from memorymesh.scan.emit import MemoryMeshGateway
        from memorymesh.scan.gitinfo import head_commit
        from memorymesh.scan.init import InitOptions, _emit_and_commit, init_project
        from memorymesh.scan.runner import scan_project
        from memorymesh.workspace import _write_project

        authed_agent = _guard_write(authorization, x_agent_id)
        _ = authed_agent
        repo_ref = (req.repo_url or "").strip() or req.path.strip()
        if req.repo_url or (not _is_file_db(db_path) and looks_like_github_repo(repo_ref)):
            try:
                return connect_github_repo(
                    mm,
                    repo_ref,
                    name=req.name,
                    branch=req.branch,
                    github_token=req.github_token,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc
            except Exception as exc:
                raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Failed to index GitHub repository")) from exc
        if not _is_file_db(db_path):
            raise HTTPException(
                status_code=400,
                detail="Enter a GitHub repository URL or `owner/repo` (for example `mujju-212/memorymesh`) in Cloud Mode.",
            )
        repo_path = Path(req.path).expanduser().resolve()
        if not repo_path.is_dir():
            raise HTTPException(status_code=400, detail=f"Directory not found: {repo_path}")

        effective_db = str(db_path) if _is_file_db(db_path) else None
        ws, _ = _projects()
        inside_ws = False
        if ws is not None:
            try:
                repo_path.relative_to(ws.root.resolve())
                inside_ws = True
            except ValueError:
                inside_ws = False

        allowed_base: Path | None = None
        if os.environ.get("MEMORYMESH_ALLOWED_ROOT"):
            allowed_base = Path(os.environ["MEMORYMESH_ALLOWED_ROOT"]).expanduser().resolve()
        elif ws is not None and (auth_guard is not None or not _is_global_home_ws(ws)):
            allowed_base = ws.root.resolve()
        elif auth_guard is not None and effective_db is not None:
            allowed_base = Path(effective_db).resolve().parent

        if allowed_base is not None:
            try:
                repo_path.relative_to(allowed_base)
            except ValueError as exc:
                raise HTTPException(
                    status_code=403,
                    detail="Project path must be inside the configured workspace root",
                ) from exc

        try:
            display_name = (req.name or "").strip() or repo_path.name
            if ws is None or inside_ws:
                init_res = init_project(
                    InitOptions(
                        path=repo_path,
                        name=display_name,
                        db_path=effective_db,
                        init_workspace_if_missing=True,
                        git_history=req.git_history,
                    ),
                    mesh=mm,
                )
                pid = init_res.project_id
                out_db = str(init_res.db_path or effective_db or "")
                files_scanned = len(init_res.scan.files) if init_res.scan is not None else 0
                claims_stored = init_res.claims_written
                commits_replayed = init_res.commits_replayed
                historical_transitions = init_res.historical_transitions
            else:
                if effective_db is None:
                    raise HTTPException(status_code=400, detail="Connecting external repositories requires a file-backed workspace DB")
                reg = ProjectRegistry(effective_db)
                existing_cfg = load_project(repo_path, None)
                pid = existing_cfg.project_id if existing_cfg is not None else slugify(display_name)
                existing_entry = reg.get(pid)
                if existing_entry is not None and Path(existing_entry.rel_path).resolve() != repo_path:
                    pid = slugify(f"{display_name}-{abs(hash(str(repo_path))) % 10000}")
                ignore = existing_cfg.ignore if existing_cfg is not None else DEFAULT_IGNORE
                proj = Project(project_id=pid, name=display_name, rel_path=str(repo_path), ignore=ignore)
                _write_project(repo_path, proj)
                reg.register(proj, allow_move=True)
                scan = scan_project(repo_path, pid, ignore=ignore)
                receipts, _, commits_replayed, historical_transitions = _emit_and_commit(
                    repo_path,
                    pid,
                    scan,
                    gateway=MemoryMeshGateway(mm),
                    registry=reg,
                    commit=head_commit(repo_path),
                    ignore=ignore,
                    git_history=req.git_history,
                )
                out_db = effective_db
                files_scanned = len(scan.files)
                claims_stored = sum(r.claims_written for r in receipts)

            cg_stats: dict[str, Any] = {}
            if out_db and _is_file_db(out_db):
                try:
                    ProjectRegistry(out_db).set_meta(f"project_root:{pid}", str(repo_path))
                except Exception:
                    pass
                try:
                    cg = CodeGraphStore(out_db)
                    cg_stats = cg.build_project(pid, repo_path)
                    cg_stats["linked_claims"] = cg.link_claims(pid, mm.store.list_facts())
                except Exception:
                    cg_stats = {}
            try:
                mm.sync_vectors()
            except Exception:
                pass
            return {
                "ok": True,
                "project_id": pid,
                "path": str(repo_path),
                "db_path": out_db,
                "files_scanned": files_scanned,
                "claims_stored": claims_stored,
                "commits_replayed": commits_replayed,
                "historical_transitions": historical_transitions,
                "codegraph": cg_stats,
            }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

    @router.delete("/projects/{project_id}")
    def api_delete_project(
        project_id: str,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _guard_write(authorization, x_agent_id)
        if not _is_file_db(db_path):
            raise HTTPException(status_code=400, detail="Requires file-backed workspace DB")
        reg = ProjectRegistry(db_path)
        removed = reg.remove(project_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"Unknown project {project_id!r}")
        try:
            with mm.store._write_lock:
                for tbl in ("ws_code_nodes", "ws_code_edges", "ws_claim_refs"):
                    try:
                        mm.store.conn.execute(f"DELETE FROM {tbl} WHERE project_id=?", (project_id,))
                    except Exception:
                        pass
                mm.store.conn.execute("DELETE FROM ws_meta WHERE key=?", (f"project_root:{project_id}",))
                mm.store.conn.execute("DELETE FROM ws_meta WHERE key=?", (f"mined:{project_id}",))
                mm.store.conn.commit()
        except Exception:
            pass
        return {"ok": True, "removed": project_id}

    @router.post("/aliases/merge")
    def api_merge_alias(
        req: MergeAliasRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _guard_write(authorization, x_agent_id)
        _ = authed_agent
        try:
            res = mm.register_alias(req.canonical.strip(), req.alias.strip())
            mm.replay()
            return {"ok": True, "result": res}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

    @router.post("/predicates/promote")
    def api_promote_predicate(
        req: PromotePredicateRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _guard_write(authorization, x_agent_id)
        _ = authed_agent
        try:
            res = mm.promote_predicate(req.name.strip(), cardinality=req.cardinality, value_type=req.value_type)
            mm.replay()
            return {"ok": True, "result": res}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

    @router.post("/compare")
    def api_compare(req: AskRequest) -> dict[str, Any]:
        # 1. Real MemoryMesh conflict-aware, bi-temporal recall
        mm_ans = mm.ask(question=req.question, agent_id=req.agent_id)
        parsed = mm_ans.get("parsed") or {}
        mm_res = mm_ans.get("result") or {}
        mm_beliefs = mm_res.get("primary_beliefs") or []
        if req.project:
            mm_beliefs = [
                b for b in mm_beliefs
                if _match_project(str(b.get("entity") or b.get("entity_id") or ""), req.project)
            ]

        # 2. Real Naive Append-Only Baseline on the EXACT same DB (ignores status/history/trust/quarantine)
        all_facts = mm.store.list_facts()
        if req.project:
            all_facts = [f for f in all_facts if _match_project(str(f.get("entity_id") or ""), req.project)]
        subj = parsed.get("subject")
        pred = parsed.get("predicate")
        q_tokens = [tok for tok in req.question.lower().replace("?", "").split() if len(tok) >= 3]
        naive_hits = []
        for f in all_facts:
            ent = str(f.get("entity_id") or "")
            fp = str(f.get("predicate") or "")
            val = str(f.get("value") or "")
            if subj and pred:
                if ent.lower() == str(subj).lower() and fp.lower() == str(pred).lower():
                    naive_hits.append(f)
            elif subj:
                if ent.lower() == str(subj).lower():
                    naive_hits.append(f)
            else:
                blob = f"{ent} {fp} {val}".lower()
                if any(tok in blob for tok in q_tokens):
                    naive_hits.append(f)

        naive_chunks = [
            {
                "entity": str(f.get("entity_id") or ""),
                "predicate": str(f.get("predicate") or ""),
                "value": str(f.get("value") or ""),
                "status": str(f.get("status") or ""),
            }
            for f in naive_hits[:12]
        ]
        stale_or_risky = sum(1 for c in naive_chunks if c["status"] != "ACTIVE")
        return {
            "question": req.question,
            "memorymesh": {
                "beliefs": [
                    {
                        "entity": b.get("entity") or b.get("entity_id") or "",
                        "predicate": b.get("predicate") or "",
                        "value": b.get("value") or "",
                        "status": b.get("status") or "",
                        "confidence": b.get("confidence"),
                    }
                    for b in mm_beliefs
                ],
                "disputes": len(mm_res.get("disputes") or []),
                "abstain": bool(mm_res.get("abstain")),
                "stale_leaked": 0,
            },
            "naive_store": {
                "chunks": naive_chunks,
                "stale_or_conflicting_count": stale_or_risky,
            },
        }

    @router.get("/activity")
    def api_activity(
        limit: int = Query(default=100, ge=1, le=300),
        project: str | None = None,
    ) -> dict[str, Any]:
        import json as _j

        scan_limit = min(max(limit * 20, 2000), 10000)
        with mm.store._write_lock:
            if project:
                rows = mm.store.conn.execute(
                    "SELECT event_id, kind, payload, agent_id, recorded_at FROM events ORDER BY seq DESC LIMIT ?",
                    (scan_limit,),
                ).fetchall()
            else:
                rows = mm.store.conn.execute(
                    "SELECT event_id, kind, payload, agent_id, recorded_at FROM events ORDER BY seq DESC LIMIT ?",
                    (limit,),
                ).fetchall()

        proj_claim_ids: set[str] = set()
        proj_episode_ids: set[str] = set()
        if project:
            if _is_file_db(db_path):
                try:
                    for fe in ProjectRegistry(db_path).list_files(project):
                        if fe.episode_id:
                            proj_episode_ids.add(str(fe.episode_id))
                except Exception:
                    pass
            parsed_rows: list[tuple[Any, str, dict[str, Any]]] = []
            for r in rows:
                kind = str(r["kind"])
                try:
                    pl = _j.loads(r["payload"])
                except Exception:
                    pl = {}
                parsed_rows.append((r, kind, pl))
                if kind == "CLAIM" and _match_project(str(pl.get("subject", "")), project):
                    cid = str(pl.get("claim_id") or r["event_id"])
                    proj_claim_ids.add(cid)
                    if pl.get("episode_id"):
                        proj_episode_ids.add(str(pl["episode_id"]))
        else:
            parsed_rows = []
            for r in rows:
                kind = str(r["kind"])
                try:
                    pl = _j.loads(r["payload"])
                except Exception:
                    pl = {}
                parsed_rows.append((r, kind, pl))

        events_out = []
        for r, kind, pl in parsed_rows:
            if project:
                include = False
                if kind == "CLAIM":
                    include = _match_project(str(pl.get("subject", "")), project)
                elif kind == "EPISODE":
                    ep_key = str(pl.get("episode_id") or r["event_id"])
                    src_id = str(pl.get("source_id") or "")
                    include = ep_key in proj_episode_ids or src_id.startswith(f"{project}:")
                elif kind == "RETRACTION":
                    tid = str(pl.get("target_id") or "")
                    include = tid in proj_episode_ids or tid in proj_claim_ids
                elif kind == "TOMBSTONE":
                    include = str(pl.get("episode_id") or "") in proj_episode_ids
                elif kind == "RESOLUTION":
                    win = str(pl.get("winner_claim_id") or "")
                    losers = [str(x) for x in (pl.get("loser_claim_ids") or [])]
                    include = win in proj_claim_ids or any(l in proj_claim_ids for l in losers)
                if not include:
                    continue

            ep_id = None
            if kind == "CLAIM":
                summary = f"{pl.get('subject','?')}.{pl.get('predicate','?')} = {pl.get('value','?')} ({pl.get('event_type','STATE')})"
                ep_id = pl.get("episode_id")
            elif kind == "EPISODE":
                ep_id = pl.get("episode_id") or r["event_id"]
                summary = f"Episode from {pl.get('source_id','?')} ({pl.get('source_class','?')})"
            elif kind == "RETRACTION":
                summary = f"Retracted {pl.get('target_kind','?')} {str(pl.get('target_id',''))[:10]} — {pl.get('reason','')}"
            elif kind == "TOMBSTONE":
                summary = f"Redacted episode {str(pl.get('episode_id',''))[:10]} — {pl.get('reason','')}"
            elif kind == "RESOLUTION":
                summary = f"Resolved dispute -> winner {str(pl.get('winner_claim_id',''))[:10]} ({pl.get('reason','')})"
            else:
                summary = str(pl)[:120]
            events_out.append(
                {
                    "event_id": str(r["event_id"]),
                    "kind": kind,
                    "agent_id": str(r["agent_id"] or "system"),
                    "recorded_at": str(r["recorded_at"]),
                    "summary": summary,
                    "episode_id": ep_id,
                }
            )
            if len(events_out) >= limit:
                break
        return {"total": len(events_out), "events": events_out}


    def _ensure_local_tokens_table() -> None:
        with mm.store._write_lock:
            mm.store.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mm_local_tokens (
                    id TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    token_prefix TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    last_used_at TEXT
                )
                """
            )
            mm.store.conn.commit()

    @router.get("/mode")
    def api_mode() -> dict[str, Any]:
        return {
            "mode": "local",
            "auth_required": False,
            "db_path": str(db_path),
            "supabase_url": None,
            "supabase_anon_key": None,
        }

    @router.get("/tokens")
    def api_list_tokens() -> dict[str, Any]:
        _ensure_local_tokens_table()
        with mm.store._write_lock:
            rows = mm.store.conn.execute(
                "SELECT id, label, token_prefix, created_at, last_used_at FROM mm_local_tokens ORDER BY created_at DESC"
            ).fetchall()
        return {
            "tokens": [
                {
                    "id": str(r["id"]),
                    "label": str(r["label"]),
                    "token_prefix": str(r["token_prefix"]),
                    "created_at": str(r["created_at"]),
                    "last_used_at": r["last_used_at"],
                }
                for r in rows
            ]
        }

    @router.post("/tokens")
    def api_create_token(body: TokenCreateRequest) -> dict[str, Any]:
        import uuid as _uuid
        from datetime import datetime as _dt, timezone as _tz
        from memorymesh.sync.supabase_store import generate_sync_token, hash_token

        _ensure_local_tokens_table()
        raw_token, prefix, tok_hash = generate_sync_token()
        tid = str(_uuid.uuid4())
        now = _dt.now(_tz.utc).isoformat()
        with mm.store._write_lock:
            mm.store.conn.execute(
                "INSERT INTO mm_local_tokens (id, label, token_hash, token_prefix, created_at) VALUES (?, ?, ?, ?, ?)",
                (tid, body.label.strip() or "My Laptop", tok_hash, prefix, now),
            )
            mm.store.conn.commit()
        return {
            "id": tid,
            "label": body.label.strip() or "My Laptop",
            "token": raw_token,
            "token_prefix": prefix,
            "created_at": now,
        }

    @router.delete("/tokens/{token_id}")
    def api_revoke_token(token_id: str) -> dict[str, Any]:
        _ensure_local_tokens_table()
        with mm.store._write_lock:
            cur = mm.store.conn.execute("DELETE FROM mm_local_tokens WHERE id = ?", (token_id,))
            mm.store.conn.commit()
            rc = cur.rowcount
        if rc == 0:
            raise HTTPException(status_code=404, detail="Token not found")
        return {"ok": True, "revoked": token_id}


    @router.get("/contradictions/semantic")
    def api_semantic_contradictions(subject: str | None = None) -> dict[str, Any]:
        items = mm.detect_semantic_contradictions(subject=subject)
        return {"total": len(items), "contradictions": items}

    @router.post("/verify-draft")
    def api_verify_draft(req: VerifyDraftRequest) -> dict[str, Any]:
        return mm.verify_draft(req.draft_text, subject=req.subject, project=req.project)

    @router.get("/traverse")
    def api_traverse(
        start: str = Query(..., min_length=1),
        predicate: str | None = None,
        direction: str = Query(default="forward"),
        max_hops: int = Query(default=3, ge=1, le=5),
        as_of: str | None = None,
    ) -> dict[str, Any]:
        if as_of and as_of.strip():
            try:
                ensure_utc(as_of.strip())
            except ValueError as exc:
                raise HTTPException(status_code=400, detail="Invalid as_of timestamp") from exc
        try:
            paths = mm.traverse(
                start,
                target_predicate=predicate,
                direction=direction,
                max_hops=max_hops,
                as_of=as_of,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc
        return {"start": start, "direction": direction, "total": len(paths), "paths": paths}

    return router


def mount_web_ui(
    app: FastAPI,
    mm: MemoryMesh,
    db_path: str | Path,
    *,
    auth_guard: Callable[[str | None, str | None], str] | None = None,
    static_dir: Path | None = None,
) -> None:
    """Attach REST API routes, local CORS middleware, and built SPA static assets onto a FastAPI app."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8787",
            "http://localhost:8787",
        ],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(create_web_router(mm, db_path, auth_guard=auth_guard))

    dist = static_dir or (Path(__file__).resolve().parent / "web_static")
    index_html = dist / "index.html"
    assets_dir = dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="web-assets")
    docs_assets_dir = dist / "docs-assets"
    if docs_assets_dir.is_dir():
        app.mount("/docs-assets", StaticFiles(directory=str(docs_assets_dir)), name="web-docs-assets")

    @app.get("/", include_in_schema=False)
    def serve_index() -> Any:
        if index_html.is_file():
            return FileResponse(
                str(index_html),
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )
        return HTMLResponse(
            "<html><body style='font-family:sans-serif;padding:2rem;color:#00171f'>"
            "<h2>MemoryMesh API is running</h2>"
            "<p>Open <a href='/docs'>/docs</a> for the API explorer, or build <code>memorymesh/web_ui</code> to serve the UI here.</p>"
            "</body></html>"
        )
