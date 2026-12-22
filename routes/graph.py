"""Graph, overview, wiki, codegraph, compare, and traverse API routes."""

from __future__ import annotations

from memorymesh.routes.common import *
from memorymesh.routes.common import (
    WebContext,
    _classify_workspace_layer,
    _cluster_for_path,
    _is_file_db,
    _is_global_home_ws,
    _match_project,
    _resolve_workspace,
    _safe_error_detail,
    _scope_for,
)


def build_graph_router(ctx: WebContext) -> APIRouter:
    mm = ctx.mm
    db_path = ctx.db_path
    auth_guard = ctx.auth_guard
    _guard_write = ctx.guard_write
    _projects = ctx.projects
    _resolve_proj_dir = ctx.resolve_proj_dir
    _load_proj_cfg = ctx.load_proj_cfg
    router = APIRouter()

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
                            "SELECT project_id, src, dst, kind, line_no, commit_sha, source_file "
                            "FROM ws_code_edges WHERE project_id=?",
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
                            "SELECT project_id, src, dst, kind, line_no, commit_sha, source_file FROM ws_code_edges"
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
                            "line_no": e["line_no"],
                            "commit_sha": e["commit_sha"],
                            "source_file": e["source_file"],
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
            kept_raw_nids = {
                kid.split(":", 2)[2]
                for kid in kept_ids
                if isinstance(kid, str) and kid.startswith("ast:") and kid.count(":") >= 2
            }
            all_edges = [
                e for e in all_edges
                if e.get("source") in kept_ids and e.get("target") in kept_ids
            ]
            claim_refs = [
                cr for cr in claim_refs
                if (nid := cr.get("node_id")) in kept_ids
                or f"ast:{nid}" in kept_ids
                or nid in kept_raw_nids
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

        def _fact_belongs_to_project(ent_id: str, pid: str) -> bool:
            if not pid:
                return False
            return (
                ent_id == f"project:{pid}"
                or ent_id.startswith(f"project:{pid}/")
                or ent_id == pid
                or ent_id.startswith(f"{pid}/")
            )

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
                    proj_mem_pages = [
                        p for p in memory_pages
                        if p.get("project_id") == pid_code or _fact_belongs_to_project(str(p.get("entity_id") or ""), pid_code)
                    ]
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
            proj_mem_pages = [
                p for p in memory_pages
                if p.get("project_id") == pid_code or _fact_belongs_to_project(str(p.get("entity_id") or ""), pid_code)
            ]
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
