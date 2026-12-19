"""Facts, disputes, remember/retract/forget, ask, context, search, and verification API routes."""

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


def build_facts_router(ctx: WebContext) -> APIRouter:
    mm = ctx.mm
    db_path = ctx.db_path
    auth_guard = ctx.auth_guard
    _guard_write = ctx.guard_write
    _projects = ctx.projects
    _resolve_proj_dir = ctx.resolve_proj_dir
    _load_proj_cfg = ctx.load_proj_cfg
    router = APIRouter()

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
                    py_mentions = _re.findall(r"[\w./-]+\.(?:py|ts|tsx|js|jsx|mjs|cjs|go|rs)\b", q)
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

        req_ctx: dict[str, str] = dict(req.context) if req.context else {}
        if req.ttl_days is not None:
            if isinstance(req.ttl_days, bool) or req.ttl_days <= 0:
                raise HTTPException(status_code=400, detail="ttl_days must be a positive integer")
            from datetime import datetime, timedelta, timezone

            expires_at = (datetime.now(timezone.utc) + timedelta(days=int(req.ttl_days))).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            req_ctx["expires_at"] = expires_at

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
            context=req_ctx or None,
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

    @router.post("/retract-claim")
    def api_retract_claim(
        req: ClaimRetractRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _guard_write(authorization, x_agent_id)
        acting_agent = authed_agent if auth_guard is not None else req.agent_id
        try:
            return mm.retract_claim(req.claim_id, reason=req.reason, retracted_by=acting_agent)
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

    @router.get("/contradictions/semantic")
    def api_semantic_contradictions(subject: str | None = None) -> dict[str, Any]:
        items = mm.detect_semantic_contradictions(subject=subject)
        return {"total": len(items), "contradictions": items}

    @router.post("/verify-draft")
    def api_verify_draft(req: VerifyDraftRequest) -> dict[str, Any]:
        return mm.verify_draft(req.draft_text, subject=req.subject, project=req.project)

    return router
