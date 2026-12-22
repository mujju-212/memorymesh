"""Project verify/update, ingest, activity feed, mode, and token management API routes."""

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


def build_sync_router(ctx: WebContext) -> APIRouter:
    mm = ctx.mm
    db_path = ctx.db_path
    auth_guard = ctx.auth_guard
    _guard_write = ctx.guard_write
    _projects = ctx.projects
    _resolve_proj_dir = ctx.resolve_proj_dir
    _load_proj_cfg = ctx.load_proj_cfg
    router = APIRouter()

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

        value_hashes = [
            str(pl["value_sha256"])
            for _, kind, pl in parsed_rows
            if kind == "CLAIM" and pl.get("value_sha256")
        ]
        blob_values: dict[str, str] = mm.store.get_blobs_by_hashes(value_hashes) if value_hashes else {}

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
                v_hash = pl.get("value_sha256")
                if v_hash and str(v_hash) in blob_values:
                    val = blob_values[str(v_hash)]
                elif pl.get("value") is not None:
                    val = pl.get("value")
                else:
                    val = "[erased]" if v_hash else "?"
                summary = f"{pl.get('subject','?')}.{pl.get('predicate','?')} = {val} ({pl.get('event_type','STATE')})"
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

    @router.get("/doctor")
    def api_doctor() -> dict[str, Any]:
        from memorymesh.cli_doctor import run_doctor

        effective_db_path = getattr(mm, "_db_path_str", None)
        if not _is_file_db(effective_db_path):
            return {
                "ok": True,
                "status": "skipped",
                "summary": "Unavailable in Cloud :memory: mode",
                "checks": [],
                "counts": {"ok": 0, "warn": 0, "fail": 0},
            }

        ws, _ = _projects()
        ws_root = ws.root if ws is not None else None
        report = run_doctor(ws_root or Path("."), db_path=effective_db_path)
        counts = report.get("counts") or {}
        report.setdefault(
            "summary",
            f"{counts.get('ok', 0)} ok, {counts.get('warn', 0)} warn, {counts.get('fail', 0)} fail",
        )
        return report

    @router.post("/prune")
    def api_prune(
        req: PruneRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        from memorymesh.cli_prune import run_prune

        authed_agent = _guard_write(authorization, x_agent_id)
        effective_db_path = getattr(mm, "_db_path_str", None)
        if not _is_file_db(effective_db_path):
            return {
                "status": "skipped",
                "dry_run": req.dry_run,
                "expired_count": 0,
                "retracted_count": 0,
                "detail": "Unavailable in Cloud :memory: mode",
            }
        acting_agent = authed_agent if auth_guard is not None else req.agent_id
        ws, _ = _projects()
        ws_root = ws.root if ws is not None else None
        try:
            return run_prune(
                ws_root or Path("."),
                db_path=effective_db_path,
                dry_run=req.dry_run,
                reason=req.reason,
                retracted_by=acting_agent,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=_safe_error_detail(exc, "Forbidden")) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=_safe_error_detail(exc, "Invalid request")) from exc

    @router.get("/summary")
    def api_summary(project: str | None = None) -> dict[str, Any]:
        from memorymesh.context.summary import render_summary_markdown

        md = render_summary_markdown(mm, project_id=project)
        return {"project": project, "markdown": md}

    return router
