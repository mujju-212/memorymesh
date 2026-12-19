"""MCP tools for workspace/project awareness. Keep runtime annotations intact for FastMCP."""
import os
from pathlib import Path
from typing import Optional

from memorymesh.context import build_context
from memorymesh.harness import ops
from memorymesh.locate import LocateError, NoProject, NoWorkspace, locate
from memorymesh.scope_sql import SCOPES

_PKG_ROOT = Path(__file__).resolve().parent.parent
_STALE_IGNORE_DIRS = {
    "node_modules",
    "web_ui",
    "web_static",
    "__pycache__",
    ".pytest_cache",
    ".hypothesis",
    ".git",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
}


def _latest_pkg_mtime() -> float:
    latest = 0.0
    for dirpath, dirnames, filenames in os.walk(_PKG_ROOT):
        dirnames[:] = [
            d for d in dirnames if d not in _STALE_IGNORE_DIRS and not d.endswith(".egg-info")
        ]
        for fname in filenames:
            if not fname.endswith((".py", ".yaml")):
                continue
            try:
                mt = (Path(dirpath) / fname).stat().st_mtime
                if mt > latest:
                    latest = mt
            except OSError:
                continue
    return latest


_STARTUP_CODE_MTIME = _latest_pkg_mtime()


def code_staleness_info() -> dict:
    cur = _latest_pkg_mtime()
    stale = cur > _STARTUP_CODE_MTIME + 0.5
    return {
        "code_stale": stale,
        **(
            {"restart_hint": "MemoryMesh package files changed on disk since this MCP process started; restart the MCP server to load code changes."}
            if stale
            else {}
        ),
    }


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
        "Use get_context() before editing and remember_note() for durable decisions."
    )
    return out


def register_workspace_tools(mcp, on_workspace=None, *, allowed_tools: set[str] | frozenset[str] | None = None) -> list:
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
        except NoProject as e:
            from memorymesh.workspace import find_workspace, resolve_runtime_db_path

            ws = find_workspace(path or os.environ.get("MEMORYMESH_ROOT") or os.getcwd())
            hint = (
                "This directory is not initialized as a project yet. "
                "Call init_project(path=<project dir>, create_workspace=true) "
                "to scan its stack and enable project-scoped memory."
            )
            if ws is not None:
                try:
                    from memorymesh.context.summary import SCANNER_PREDICATES, _CODEBASE_PREDICATES
                    from memorymesh.core.engine import MemoryMesh
                    from memorymesh.core.retrieval import is_fact_expired
                    from memorymesh.scope import parse_subject

                    excluded = SCANNER_PREDICATES | _CODEBASE_PREDICATES
                    ws_prefix = f"workspace:{ws.workspace_id}"
                    db_path = resolve_runtime_db_path(None, ws, os.environ)
                    mm = MemoryMesh(db_path=str(db_path))
                    try:
                        all_facts = mm.store.list_facts(statuses=["ACTIVE"])
                    finally:
                        mm.close()
                    selected = []
                    for f in all_facts:
                        if not isinstance(f, dict) or is_fact_expired(f):
                            continue
                        pred = str(f.get("predicate") or "")
                        if pred in excluded:
                            continue
                        subj = str(f.get("entity_id") or "")
                        parsed = parse_subject(subj)
                        if parsed is not None:
                            if parsed.kind == "project":
                                continue
                            if parsed.kind == "workspace" and parsed.owner_id != ws.workspace_id:
                                continue
                        elif subj.lower().startswith("project:"):
                            continue
                        elif subj.lower().startswith("workspace:") and not subj.lower().startswith(ws_prefix.lower()):
                            continue
                        selected.append(f)
                        if len(selected) >= 15:
                            break
                    lines = [f"# MemoryMesh — workspace `{ws.workspace_id}`"]
                    if selected:
                        lines.append("## Active notes")
                        for f in selected:
                            val = " ".join(str(f.get("value") if f.get("value") is not None else "").split())
                            lines.append(f"- **{f.get('entity_id')}.{f.get('predicate')}** = {val}")
                    else:
                        lines.append("No active global/workspace notes yet.")
                    lines.append("")
                    lines.append(hint)
                    return "\n".join(lines)
                except Exception:
                    return f"MemoryMesh: {e}. {hint}"
            return f"MemoryMesh: {e}. {hint}"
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
            return {"ok": True, **ops.project_status(loc), **code_staleness_info()}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def init_project(
        path: Optional[str] = None,
        project: Optional[str] = None,
        force: bool = False,
        create_workspace: bool = False,
        git_history: int = 30,
        include_codebase: bool = False,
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
            return _init_payload(loc, ops.init_project(loc, force=force, git_history=git_history, include_codebase=include_codebase), notes)
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    def update_project(
        path: Optional[str] = None,
        project: Optional[str] = None,
        plan: bool = False,
        force: bool = False,
        backfill_history: int = 30,
        include_codebase: bool = False,
    ) -> dict:
        """Re-scan changed files; new values supersede old, removed facts end. plan=true previews only."""
        try:
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            res = ops.update_project(
                loc,
                plan=plan,
                force=force,
                backfill_history=backfill_history,
                include_codebase=include_codebase,
                timeout=60,
            )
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
        """Impact analysis for a source file (Python, TS/JS, Go, Rust): direct/transitive importers, tests, and linked facts."""
        import dataclasses
        from memorymesh.codegraph.store import CodeGraphStore
        from memorymesh.core.engine import MemoryMesh

        try:
            loc = locate(path=path, project_id=project)
            if on_workspace is not None:
                on_workspace(loc.ws.root)
            mm = MemoryMesh(db_path=str(loc.db_path))
            try:
                facts = mm.store.list_facts()
                facts_by_id = {f["fact_id"]: f for f in facts}
                cg = CodeGraphStore(loc.db_path)
                # Auto-build (or rebuild) code graph if missing or has 0 edges despite Python files
                with mm.store.conn:
                    n_cnt = mm.store.conn.execute(
                        "SELECT COUNT(*) FROM ws_code_nodes WHERE project_id=?", (loc.project_id,)
                    ).fetchone()[0]
                    py_cnt = mm.store.conn.execute(
                        "SELECT COUNT(*) FROM ws_code_nodes WHERE project_id=? AND kind='file' AND lang IN ('python','typescript','javascript','go','rust')",
                        (loc.project_id,),
                    ).fetchone()[0]
                    e_cnt = mm.store.conn.execute(
                        "SELECT COUNT(*) FROM ws_code_edges WHERE project_id=? AND kind='imports'", (loc.project_id,)
                    ).fetchone()[0]
                if n_cnt == 0 or (py_cnt > 1 and e_cnt == 0):
                    proj_cfg = None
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
            finally:
                mm.close()
            rep = cg.impact(loc.project_id, file_path, facts_by_id=facts_by_id)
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
    registered: list[str] = []
    for fn in tools:
        if allowed_tools is not None and fn.__name__ not in allowed_tools:
            continue
        mcp.tool(name=fn.__name__, description=fn.__doc__)(fn)
        registered.append(fn.__name__)
    return registered
