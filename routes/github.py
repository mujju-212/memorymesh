"""GitHub and local project connection/removal API routes."""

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


def build_github_router(ctx: WebContext) -> APIRouter:
    mm = ctx.mm
    db_path = ctx.db_path
    auth_guard = ctx.auth_guard
    _guard_write = ctx.guard_write
    _projects = ctx.projects
    _resolve_proj_dir = ctx.resolve_proj_dir
    _load_proj_cfg = ctx.load_proj_cfg
    router = APIRouter()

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
                mm.store.conn.execute(
                    "INSERT OR REPLACE INTO ws_meta(key, value) VALUES(?, ?)",
                    (f"deleted_project:{project_id}", "1"),
                )
                mm.store.conn.execute("DELETE FROM ws_meta WHERE key=?", (f"mined:{project_id}",))
                mm.store.conn.commit()
        except Exception:
            pass
        return {"ok": True, "removed": project_id}

    return router
