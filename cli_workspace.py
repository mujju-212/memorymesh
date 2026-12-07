"""CLI commands for workspaces and projects (Phase 1)."""
from __future__ import annotations

import argparse
import functools
import json
import os
import sqlite3
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Callable, Optional

from memorymesh.registry import ProjectRegistry
from memorymesh.scope import LEVELS, SCOPES, ScopeContext, qualify_subject
from memorymesh.workspace import (
    Workspace,
    WorkspaceError,
    add_project,
    current_project,
    discover_projects,
    find_workspace,
    init_workspace,
    require_workspace,
    resolve_runtime_db_path,
)


def _fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def _guard(fn: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    @functools.wraps(fn)
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return fn(args)
        except WorkspaceError as exc:
            return _fail(str(exc))
    return wrapper


def _registry(args: argparse.Namespace, ws: Workspace) -> ProjectRegistry:
    return ProjectRegistry(resolve_runtime_db_path(getattr(args, "db", None), ws))


# ------------------------------------------------------------- commands
@_guard
def cmd_workspace_init(args: argparse.Namespace) -> int:
    ws = init_workspace(Path(args.path), args.id)
    _registry(args, ws)  # creates the DB file and registry tables
    print(f"workspace '{ws.workspace_id}' created at {ws.root}")
    print(f"database: {ws.db_path}")
    print("next: memorymesh project add <path>")
    return 0


@_guard
def cmd_project_add(args: argparse.Namespace) -> int:
    ws = require_workspace()
    project = add_project(ws, Path(args.path), name=args.name, project_id=args.id)
    entry = _registry(args, ws).register(project, allow_move=args.move)
    print(f"project '{entry.project_id}' registered at {entry.rel_path}")
    return 0


@_guard
def cmd_project_list(args: argparse.Namespace) -> int:
    ws = require_workspace()
    entries = _registry(args, ws).list_projects()
    if args.json:
        print(json.dumps([asdict(e) for e in entries], indent=2))
        return 0
    if not entries:
        print("no projects registered; use 'memorymesh project add <path>'")
        return 0
    for e in entries:
        print(f"{e.project_id:<20} {e.rel_path:<30} last scan: {e.last_scan_at or 'never'}")
    return 0


@_guard
def cmd_project_remove(args: argparse.Namespace) -> int:
    ws = require_workspace()
    if not _registry(args, ws).remove(args.project_id):
        return _fail(f"unknown project {args.project_id!r}")
    print(f"project '{args.project_id}' removed from the registry")
    print("note: its memory events are immutable and were kept; project.toml was not deleted")
    return 0


@_guard
def cmd_project_discover(args: argparse.Namespace) -> int:
    ws = require_workspace()
    reg = _registry(args, ws)
    projects, errors = discover_projects(ws)
    problems = len(errors)
    for message in errors:
        print(f"warning: {message}", file=sys.stderr)
    for project in projects:
        try:
            reg.register(project, allow_move=args.move)
            print(f"registered {project.project_id} ({project.rel_path})")
        except WorkspaceError as exc:
            problems += 1
            print(f"warning: {project.project_id}: {exc}", file=sys.stderr)
    print(f"{len(projects)} project(s) found")
    return 1 if problems else 0


def _count_rows(db_path: str, tables: tuple[str, ...]) -> dict[str, Optional[int]]:
    out: dict[str, Optional[int]] = {t: None for t in tables}
    try:
        uri = Path(db_path).resolve().as_uri() + "?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=5)
    except sqlite3.Error:
        return out
    try:
        for table in tables:  # fixed names, never user input
            try:
                out[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            except sqlite3.Error:
                pass
    finally:
        conn.close()
    return out


@_guard
def cmd_status(args: argparse.Namespace) -> int:
    ws = find_workspace()
    if ws is None:
        print("no workspace here; run 'memorymesh workspace init'")
        return 1
    db_path = resolve_runtime_db_path(getattr(args, "db", None), ws)
    entries = ProjectRegistry(db_path).list_projects()
    cur = current_project(ws, Path.cwd(), entries)
    counts = _count_rows(db_path, ("events", "facts"))
    payload = {
        "workspace_id": ws.workspace_id,
        "root": str(ws.root),
        "database": db_path,
        "events": counts["events"],
        "facts": counts["facts"],
        "current_project": cur.project_id if cur else None,
        "projects": [asdict(e) for e in entries],
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0
    print(f"workspace : {ws.workspace_id}  ({ws.root})")
    print(f"database  : {db_path}  (events={counts['events']}, facts={counts['facts']})")
    print(f"current   : {payload['current_project'] or '-'}")
    print("projects  :")
    for e in entries:
        print(f"  {e.project_id:<18} {e.rel_path:<28} last scan: {e.last_scan_at or 'never'}")
    if not entries:
        print("  (none)")
    return 0


# ------------------------------------------------------ scope helpers
def _resolve_project_id(
    args: argparse.Namespace, ws: Workspace, reg: ProjectRegistry
) -> Optional[str]:
    entries = reg.list_projects()
    explicit = getattr(args, "mm_project", None) or os.environ.get("MEMORYMESH_PROJECT")
    if explicit:
        if not any(e.project_id == explicit for e in entries):
            known = ", ".join(e.project_id for e in entries) or "none"
            raise WorkspaceError(f"unknown project {explicit!r} (known: {known})")
        return explicit
    cur = current_project(ws, Path.cwd(), entries)
    return cur.project_id if cur else None


def _workspace_for_args(args: argparse.Namespace) -> Optional[Workspace]:
    """Resolve workspace for CLI commands, ignoring ambient CWD workspace when targeting an outside --db."""
    ws = find_workspace()
    if ws is None:
        return None
    explicit_db = getattr(args, "db", None) or os.environ.get("MEMORYMESH_DB")
    has_scope_flag = any(
        getattr(args, attr, None) is not None
        for attr in ("mm_project", "mm_scope", "mm_level")
    )
    if explicit_db and not has_scope_flag:
        if explicit_db == ":memory:":
            return None
        try:
            db_res = Path(explicit_db).resolve()
            ws_root = ws.root.resolve()
            if db_res != ws.db_path.resolve() and not db_res.is_relative_to(ws_root):
                return None
        except OSError:
            return None
    return ws


def scope_context_from_args(args: argparse.Namespace) -> Optional[ScopeContext]:
    """None when there is no workspace, so non-workspace usage behaves exactly as before."""
    ws = _workspace_for_args(args)
    if ws is None:
        return None
    requested = getattr(args, "mm_scope", None)
    scope = requested or "project"
    reg = _registry(args, ws)
    project_id = _resolve_project_id(args, ws, reg)
    if scope == "project" and project_id is None:
        if requested == "project":
            raise WorkspaceError(
                "--scope project needs a project: run inside one or pass --project"
            )
        print("note: not inside a project; showing all scopes", file=sys.stderr)
        scope = "all"
    return ScopeContext(workspace_id=ws.workspace_id, project_id=project_id, scope=scope)


def qualify_for_cli(
    args: argparse.Namespace,
    subject: str,
    canonicalize: Optional[Callable[[str], str]] = None,
) -> str:
    """Qualify a subject for `remember`. Outside a workspace the subject is unchanged."""
    ws = _workspace_for_args(args)
    if ws is None:
        return subject
    level = getattr(args, "mm_level", None) or "project"
    project_id = None
    if level == "project":
        project_id = _resolve_project_id(args, ws, _registry(args, ws))
        if project_id is None:
            raise WorkspaceError(
                "not inside a project; run from a project folder, pass --project, "
                "or use --level workspace"
            )
    return qualify_subject(
        subject,
        level=level,
        workspace_id=ws.workspace_id,
        project_id=project_id,
        canonicalize=canonicalize,
    )


# ------------------------------------------------------ parser wiring
def add_scope_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", dest="mm_project", default=None,
                        help="project id (default: the project containing the cwd)")
    parser.add_argument("--scope", dest="mm_scope", choices=SCOPES, default=None,
                        help="project (default) | workspace | all")


def add_level_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--project", dest="mm_project", default=None,
                        help="project id (default: the project containing the cwd)")
    parser.add_argument("--level", dest="mm_level", choices=LEVELS, default=None,
                        help="store this fact at project (default) or workspace level")


def register_workspace_commands(subparsers) -> None:
    ws = subparsers.add_parser("workspace", help="manage the workspace")
    ws_sub = ws.add_subparsers(dest="workspace_cmd", required=True)
    init = ws_sub.add_parser("init", help="create a workspace in a folder")
    init.add_argument("path", nargs="?", default=".")
    init.add_argument("--id", default=None, help="workspace id (default: folder name)")
    init.set_defaults(func=cmd_workspace_init)

    proj = subparsers.add_parser("project", help="manage projects in the workspace")
    proj_sub = proj.add_subparsers(dest="project_cmd", required=True)

    add = proj_sub.add_parser("add", help="register a folder as a project")
    add.add_argument("path")
    add.add_argument("--name", default=None)
    add.add_argument("--id", default=None)
    add.add_argument("--move", action="store_true", help="allow an id to move to a new path")
    add.set_defaults(func=cmd_project_add)

    lst = proj_sub.add_parser("list", help="list registered projects")
    lst.add_argument("--json", action="store_true")
    lst.set_defaults(func=cmd_project_list)

    rm = proj_sub.add_parser("remove", help="unregister a project (memory is kept)")
    rm.add_argument("project_id")
    rm.set_defaults(func=cmd_project_remove)

    disc = proj_sub.add_parser("discover", help="register every project.toml under the workspace")
    disc.add_argument("--move", action="store_true")
    disc.set_defaults(func=cmd_project_discover)

    st = subparsers.add_parser("status", help="workspace, projects and memory counts")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)
