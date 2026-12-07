"""FastAPI REST API & static SPA serving for the local MemoryMesh visual interface."""
from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from memorymesh.capture.scrub import scrub_secrets
from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.context.builder import build_context
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, EventType, EvidenceBasis, Role, SourceClass
from memorymesh.core.graph_analytics import analyze_graph
from memorymesh.core.replay import replay_store
from memorymesh.locate import locate
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.injection import detect_injections
from memorymesh.scan.runner import load_scrubber
from memorymesh.scan.update import update_project
from memorymesh.scan.verify import verify_project
from memorymesh.scope import ScopeContext, parse_subject, qualify_subject
from memorymesh.search.hybrid import VectorIndex, hybrid_search
from memorymesh.workspace import DEFAULT_IGNORE, Workspace, find_workspace, load_project, resolve_project_path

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


class ContextRequest(BaseModel):
    query: str | None = None
    budget_tokens: int = 1500
    scope: str = "project"
    project: str | None = None


class ProjectActionRequest(BaseModel):
    project: str | None = None


def _is_file_db(db_path: str | Path) -> bool:
    return bool(db_path) and str(db_path) != ":memory:"


def _resolve_workspace(db_path: str | Path) -> Workspace | None:
    if _is_file_db(db_path):
        p = Path(db_path).resolve()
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


def _scope_for(
    ws: Workspace | None,
    entries: list[Any],
    project: str | None,
    scope: str = "project",
) -> ScopeContext | None:
    if ws is None:
        return None
    pid = project
    if pid is None and len(entries) == 1:
        pid = entries[0].project_id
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
    router = APIRouter(prefix="/api", tags=["web-ui"])

    def _guard_write(authorization: str | None, x_agent_id: str | None) -> str:
        if auth_guard is not None:
            return auth_guard(authorization, x_agent_id)
        return x_agent_id or "web-ui"

    def _projects() -> tuple[Workspace | None, list[Any]]:
        ws = _resolve_workspace(db_path)
        if not _is_file_db(db_path):
            return ws, []
        try:
            return ws, list(ProjectRegistry(db_path).list_projects())
        except Exception:
            return ws, []

    def _resolve_proj_dir(ws: Workspace | None, entry: Any) -> Path:
        if ws is not None:
            return resolve_project_path(ws, entry.rel_path)
        return Path(entry.rel_path).resolve()

    @router.get("/overview")
    def api_overview() -> dict[str, Any]:
        ws, entries = _projects()
        facts = mm.store.list_facts()
        status_counts: dict[str, int] = {}
        for f in facts:
            st = str(f.get("status", "UNKNOWN"))
            status_counts[st] = status_counts.get(st, 0) + 1
        events_count = mm.store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

        code_nodes = 0
        code_edges = 0
        vec_count = 0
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
    ) -> dict[str, Any]:
        ws, entries = _projects()
        pid = project or (entries[0].project_id if len(entries) == 1 else None)

        mem_bundle: dict[str, Any] = {"nodes": [], "edges": [], "communities": [], "god_nodes": [], "summary": {}}
        if kind in {"memory", "unified"}:
            raw_bundle = analyze_graph(
                mm.store,
                as_of=as_of.strip() if as_of else None,
                layer="all",
                include_historical=include_historical,
                subject=subject.strip() if subject else None,
                entity_resolver=mm._entity_resolver,
            )
            raw_meta = raw_bundle.get("_nodes_meta", {})
            raw_deg = raw_bundle.get("_degrees", {})
            mem_nodes: list[dict[str, Any]] = []
            for nid, m in raw_meta.items():
                node = dict(m)
                node["id"] = nid
                node["degree"] = max(int(node.get("degree", 0)), int(raw_deg.get(nid, 0)))
                node["layer"] = _classify_workspace_layer(nid, str(node.get("layer", "chat")))
                node["graph_kind"] = "memory"
                mem_nodes.append(node)
            mem_edges = [dict(e) for e in raw_bundle.get("_edges", [])]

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
        if kind in {"code", "unified"} and _is_file_db(db_path) and pid:
            try:
                CodeGraphStore(db_path)
                conn = mm.store.conn
                kind_filter = "('file','class','function','module')" if include_symbols else "('file')"
                raw_nodes = conn.execute(
                    f"SELECT node_id, kind, path, name, sha, lang FROM ws_code_nodes "
                    f"WHERE project_id=? AND kind IN {kind_filter} ORDER BY path, kind, name",
                    (pid,),
                ).fetchall()
                node_set = set()
                for r in raw_nodes:
                    nid = f"ast:{r['node_id']}"
                    node_set.add(str(r["node_id"]))
                    ast_nodes.append({
                        "id": nid,
                        "raw_node_id": str(r["node_id"]),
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
                    })

                raw_edges = conn.execute(
                    "SELECT src, dst, kind FROM ws_code_edges WHERE project_id=?",
                    (pid,),
                ).fetchall()
                for e in raw_edges:
                    if str(e["src"]) in node_set and str(e["dst"]) in node_set:
                        ast_edges.append({
                            "source": f"ast:{e['src']}",
                            "target": f"ast:{e['dst']}",
                            "type": str(e["kind"]),
                            "status": "ACTIVE",
                            "confidence": "EXTRACTED",
                            "graph_kind": "code",
                        })

                raw_refs = conn.execute(
                    "SELECT fact_id, node_id, reason FROM ws_claim_refs WHERE project_id=?",
                    (pid,),
                ).fetchall()
                facts_by_id = {f["fact_id"]: f for f in mm.store.list_facts()}
                ast_by_raw = {n["raw_node_id"]: n for n in ast_nodes}
                for rr in raw_refs:
                    fact = facts_by_id.get(str(rr["fact_id"]))
                    if fact is None:
                        continue
                    claim_refs.append({
                        "fact_id": str(rr["fact_id"]),
                        "node_id": str(rr["node_id"]),
                        "entity_id": str(fact["entity_id"]),
                        "predicate": str(fact["predicate"]),
                        "value": str(fact["value"]),
                        "reason": str(rr["reason"]),
                    })
                    target_ast = ast_by_raw.get(str(rr["node_id"]))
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
            for n in mem_bundle["nodes"]:
                nid = n["id"]
                parsed = parse_subject(nid)
                if parsed and parsed.kind == "project" and parsed.local:
                    root_id = f"project:{parsed.owner_id}"
                    if root_id in present_ids and (nid, root_id) not in linked_pairs:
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
                "total_nodes": len(all_nodes),
                "total_edges": len(all_edges),
                "memory_nodes": len(mem_bundle["nodes"]) if kind in {"memory", "unified"} else 0,
                "code_nodes": len(ast_nodes),
                "disputed_nodes": sum(1 for n in all_nodes if n.get("disputed_count", 0) > 0),
                "cascade_alert_nodes": sum(1 for n in all_nodes if n.get("cascade_count", 0) > 0),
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
        if known_at and known_at.strip():
            rep = replay_store(mm.store, mm.cfg, known_at=known_at.strip(), persist=False)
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
            if as_of and as_of.strip():
                from memorymesh.core.events import ensure_utc

                as_dt = ensure_utc(as_of.strip())
                vf = ensure_utc(f["valid_from"])
                vt = ensure_utc(f["valid_to"]) if f.get("valid_to") else None
                if not (vf <= as_dt and (vt is None or as_dt < vt)):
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
            raise HTTPException(status_code=404, detail=f"Fact {fact_id!r} not found: {exc}") from exc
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
    def api_diff(from_time: str, to_time: str, subject: str | None = None) -> dict[str, Any]:
        try:
            return mm.diff(from_time=from_time, to_time=to_time, subject=subject or None)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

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
            hits = hybrid_search(mm, vi, q, limit=limit, scope_filter=sf, extra_fact_ids=extra_ids)
        else:
            rec = mm.recall(query=q, intent="current", scope_ctx=_scope_for(ws, entries, pid, scope))
            hits = rec.get("primary_beliefs", [])[:limit]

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
        proj_cfg = load_project(proj_dir, ws.root if ws else None)
        ignore = proj_cfg.ignore if proj_cfg else DEFAULT_IGNORE
        cg = CodeGraphStore(db_path)
        stats = cg.build_project(entry.project_id, proj_dir, ignore, full_rebuild=True)
        stats["linked_claims"] = cg.link_claims(entry.project_id, mm.store.list_facts())
        return {"ok": True, "project_id": entry.project_id, **stats}

    @router.get("/verify")
    def api_verify(project: str | None = None) -> dict[str, Any]:
        ws, entries = _projects()
        pid = project or (entries[0].project_id if len(entries) == 1 else None)
        entry = next((e for e in entries if e.project_id == pid), None)
        if entry is None:
            return {
                "project_id": pid,
                "ok": True,
                "commit_stale": False,
                "drifts": [],
                "injections": [],
                "open_disputes": len(mm.list_disputes().get("disputes", [])),
                "unmapped_predicates": [],
            }
        proj_dir = _resolve_proj_dir(ws, entry)
        proj_cfg = load_project(proj_dir, ws.root if ws else None)
        ignore = proj_cfg.ignore if proj_cfg else DEFAULT_IGNORE
        rep = verify_project(proj_dir, entry.project_id, mm, ignore=ignore, last_commit=entry.last_commit)
        return rep.as_dict()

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
        proj_cfg = load_project(proj_dir, ws.root if ws else None)
        ignore = proj_cfg.ignore if proj_cfg else DEFAULT_IGNORE
        from memorymesh.scan.emit import MemoryMeshGateway

        reg = ProjectRegistry(db_path)
        rep = update_project(proj_dir, entry.project_id, ignore, gateway=MemoryMeshGateway(mm), registry=reg)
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
        return {"disputes": disputes, "review_queue": bundle.get("review_queue", [])}

    @router.post("/disputes/resolve")
    def api_resolve_dispute(
        req: ResolveDisputeRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _guard_write(authorization, x_agent_id)
        try:
            return mm.resolve_dispute(
                winner_claim_id=req.winner_claim_id,
                loser_claim_ids=req.loser_claim_ids,
                reason=req.reason,
                resolver_agent_id=req.agent_id,
            )
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/remember")
    def api_remember(
        req: RememberRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _guard_write(authorization, x_agent_id)
        scrubber = load_scrubber()
        clean_quote = scrub_secrets(scrubber(req.quote))
        clean_value = scrub_secrets(scrubber(req.value))
        hits = detect_injections(f"{req.quote}\n{req.value}\n{req.subject}")
        try:
            sc = SourceClass.EXTERNAL_UNTRUSTED if hits else SourceClass(req.source_class)
            ev_type = EventType(req.event_type)
            basis = EvidenceBasis(req.evidence_basis)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if not mm.trust_engine.is_source_class_allowed(req.agent_id, sc):
            raise HTTPException(
                status_code=403,
                detail=f"Agent {req.agent_id!r} cannot assert source_class {sc.value!r}",
            )

        ws, entries = _projects()
        subject = req.subject.strip()
        if ws is not None and parse_subject(subject) is None:
            pid = req.project or (entries[0].project_id if len(entries) == 1 else None)
            if req.level == "workspace" or (req.level == "project" and pid):
                subject = qualify_subject(
                    subject,
                    level=req.level,
                    workspace_id=ws.workspace_id,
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
            agent_id=req.agent_id,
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
        _guard_write(authorization, x_agent_id)
        try:
            return mm.retract_episode(req.episode_id, reason=req.reason, retracted_by=req.agent_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/forget")
    def api_forget(
        req: EpisodeActionRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _guard_write(authorization, x_agent_id)
        try:
            return mm.forget_episode(req.episode_id, reason=req.reason, redacted_by=req.agent_id)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/ask")
    def api_ask(req: AskRequest) -> dict[str, Any]:
        ws, entries = _projects()
        pid = req.project or (entries[0].project_id if len(entries) == 1 else None)
        res = mm.ask(question=req.question, agent_id=req.agent_id)
        return {**res, "project_id": pid, "workspace_id": ws.workspace_id if ws else None}

    @router.post("/context")
    def api_context(req: ContextRequest) -> dict[str, Any]:
        ws, entries = _projects()
        if not _is_file_db(db_path) or ws is None or not entries:
            raise HTTPException(status_code=400, detail="Context preview requires an initialized workspace project")
        pid = req.project or entries[0].project_id
        loc = locate(path=str(ws.root), project_id=pid)
        ctx = build_context(loc, query=req.query, budget_tokens=req.budget_tokens, scope=req.scope, mesh=mm)
        return ctx.as_dict()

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

    @app.get("/", include_in_schema=False)
    def serve_index() -> Any:
        if index_html.is_file():
            return FileResponse(str(index_html))
        return HTMLResponse(
            "<html><body style='font-family:sans-serif;padding:2rem;color:#00171f'>"
            "<h2>MemoryMesh API is running</h2>"
            "<p>Open <a href='/docs'>/docs</a> for the API explorer, or build <code>memorymesh/web_ui</code> to serve the UI here.</p>"
            "</body></html>"
        )
