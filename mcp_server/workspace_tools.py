"""MCP tools for workspace/project awareness. Keep runtime annotations intact for FastMCP."""
import os
from typing import Optional

from memorymesh.context import build_context
from memorymesh.harness import ops
from memorymesh.locate import LocateError, NoWorkspace, locate
from memorymesh.scope_sql import SCOPES


def _enrichment_text(loc, limit: int = 6000) -> Optional[str]:
    p = ops.enrichment_path(loc)
    return p.read_text("utf-8", errors="replace")[:limit] if p.is_file() else None


def _init_payload(loc, res, notes) -> dict:
    ok = res is None or res.ok
    data = getattr(res, "data", None)
    out = {
        "ok": ok,
        "project": loc.project_id,
        "workspace": loc.ws.workspace_id,
        "notes": list(notes),
        "init": data,
    }
    if not ok:
        out["error"] = res.tail()
        if res.code == 2:
            out["hint"] = (
                "already initialised? use update_project, or init_project(force=true)"
            )
        return out
    if isinstance(data, dict) and data.get("already_initialized"):
        out["already_initialized"] = True
        out["hint"] = (
            "already initialised; use update_project, or init_project(force=true) to rescan"
        )
        return out
    out["enrichment_brief"] = _enrichment_text(loc)
    out["next_steps"] = (
        "Read the listed docs; record durable facts (decisions, conventions, constraints) "
        "with `remember`; then call project_pending(ack=['enrichment'])."
    )
    return out


def register_workspace_tools(mcp, on_workspace=None) -> list:
    def get_context(
        query: Optional[str] = None,
        budget_tokens: int = 2000,
        path: Optional[str] = None,
        project: Optional[str] = None,
        scope: str = "project",
        refresh: bool = False,
    ) -> str:
        """Project memory for the current project: profile, open disputes, pending items, relevant facts,
        within a token budget. Call at session start. Pass `path` (project dir) when unsure of the cwd.
        `query` focuses it; `scope` is project|workspace|all; `refresh=true` re-scans files first."""
        try:
            if scope not in SCOPES:
                return f"MemoryMesh: scope must be one of {list(SCOPES)}"
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            if refresh:
                ops.update_project(loc)
            return build_context(
                loc, query=query, budget_tokens=budget_tokens, scope=scope
            ).text
        except NoWorkspace as e:
            return (
                f"MemoryMesh: {e}. Call init_project(path=<project dir>, create_workspace=true) "
                "to set up memory for this project."
            )
        except LocateError as e:
            return f"MemoryMesh: {e}"
        except Exception as e:
            return f"MemoryMesh error: {type(e).__name__}: {e}"

    def project_status(
        path: Optional[str] = None, project: Optional[str] = None
    ) -> dict:
        """Scan state of the project: last scan, staleness vs git HEAD, pending count."""
        try:
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            return {"ok": True, **ops.project_status(loc)}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def init_project(
        path: Optional[str] = None,
        project: Optional[str] = None,
        force: bool = False,
        create_workspace: bool = False,
    ) -> dict:
        """Scan the project's structured files (deterministic) and return an enrichment brief: docs you
        should read and summarise with `remember`. create_workspace=true also creates the workspace."""
        try:
            if create_workspace:
                r = ops.ensure_ready(
                    path or os.environ.get("MEMORYMESH_ROOT") or os.getcwd(),
                    bootstrap=True,
                    do_update=False,
                )
                if r.loc is None:
                    return {
                        "ok": False,
                        "error": "; ".join(r.notes) or "could not create workspace",
                    }
                if "init" in r.actions:
                    if on_workspace is not None:
                        on_workspace(r.loc.ws.root)
                    return _init_payload(r.loc, None, r.notes)
                loc, notes = r.loc, r.notes
            else:
                loc, notes = locate(path=path, project_id=project), []
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            return _init_payload(loc, ops.init_project(loc, force=force), notes)
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def update_project(
        path: Optional[str] = None,
        project: Optional[str] = None,
        plan: bool = False,
        force: bool = False,
    ) -> dict:
        """Re-scan changed files; new values supersede old, removed facts end. plan=true previews only."""
        try:
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            res = ops.update_project(loc, plan=plan, force=force, timeout=60)
            return {
                "ok": res.ok,
                "code": res.code,
                "report": res.data if res.data is not None else res.out.strip(),
                **({} if res.ok else {"error": res.tail()}),
            }
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def project_pending(
        path: Optional[str] = None,
        project: Optional[str] = None,
        ack: Optional[list] = None,
    ) -> dict:
        """List items needing attention (changed docs, decision candidates from commits). Pass `ack` with
        refs to acknowledge them; use ack=['enrichment'] when first-time doc reading is done."""
        try:
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            return ops.pending(loc, ack)
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def impact(
        file_path: str,
        path: Optional[str] = None,
        project: Optional[str] = None,
    ) -> dict:
        """Impact analysis for a Python file: direct/transitive importers, tests, and linked facts."""
        import dataclasses
        from memorymesh.codegraph.store import CodeGraphStore
        from memorymesh.core.engine import MemoryMesh

        try:
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            mm = MemoryMesh(db_path=str(loc.db_path))
            try:
                facts_by_id = {f["fact_id"]: f for f in mm.store.list_facts()}
            finally:
                mm.close()
            rep = CodeGraphStore(loc.db_path).impact(loc.project_id, file_path, facts_by_id=facts_by_id)
            return {"ok": True, **dataclasses.asdict(rep)}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def verify_project(
        path: Optional[str] = None,
        project: Optional[str] = None,
    ) -> dict:
        """Dry-run check comparing active memory facts against current project files and scanning docs for injection."""
        from memorymesh.core.engine import MemoryMesh
        from memorymesh.scan.verify import verify_project as _verify_project
        from memorymesh.workspace import DEFAULT_IGNORE, load_project

        try:
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            row = loc.registry().get(loc.project_id)
            proj_cfg = load_project(loc.project_dir, loc.ws.root)
            ignore = proj_cfg.ignore if proj_cfg is not None else DEFAULT_IGNORE
            mm = MemoryMesh(db_path=str(loc.db_path))
            try:
                rep = _verify_project(
                    loc.project_dir,
                    loc.project_id,
                    mm,
                    ignore=ignore,
                    last_commit=row.last_commit if row else None,
                )
            finally:
                mm.close()
            return {"ok": True, **rep.as_dict()}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    tools = [
        get_context,
        project_status,
        init_project,
        update_project,
        project_pending,
        impact,
        verify_project,
    ]
    for fn in tools:
        mcp.tool(name=fn.__name__, description=fn.__doc__)(fn)
    return [fn.__name__ for fn in tools]
