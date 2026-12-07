"""Find workspace + project from a path or environment variables for harness entry points."""
from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from memorymesh.registry import ProjectEntry, ProjectRegistry
from memorymesh.workspace import (
    Workspace,
    current_project,
    find_workspace,
    resolve_project_path,
    resolve_runtime_db_path,
)


class LocateError(Exception):
    pass


class NoWorkspace(LocateError):
    pass


class NoProject(LocateError):
    pass


def resolve_entry_dir(ws: Workspace, db_path: str | Path, entry: ProjectEntry) -> Path:
    """Resolve a registered project's directory, supporting external absolute paths and project_root metadata."""
    raw = Path(entry.rel_path)
    if raw.is_absolute():
        return raw.resolve()
    if str(db_path) != ":memory:" and Path(db_path).is_file():
        try:
            saved_root = ProjectRegistry(db_path).get_meta(f"project_root:{entry.project_id}")
            if saved_root:
                cand = Path(saved_root).resolve()
                if cand.is_dir():
                    return cand
        except Exception:
            pass
    return resolve_project_path(ws, entry.rel_path)


@dataclass
class Located:
    ws: Workspace
    db_path: Path
    projects: list[ProjectEntry]
    project: ProjectEntry
    start: Path

    @property
    def project_id(self) -> str:
        return self.project.project_id

    @property
    def project_dir(self) -> Path:
        return resolve_entry_dir(self.ws, self.db_path, self.project)

    def registry(self) -> ProjectRegistry:
        return ProjectRegistry(self.db_path)


def locate(
    path: str | os.PathLike | None = None,
    project_id: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Located:
    """Resolve workspace & project: explicit path > $MEMORYMESH_ROOT > cwd."""
    env = os.environ if env is None else env
    start = Path(path or env.get("MEMORYMESH_ROOT") or os.getcwd()).expanduser().resolve()
    if start.is_file():
        start = start.parent
    ws = find_workspace(start)
    if ws is None:
        raise NoWorkspace(f"no MemoryMesh workspace at or above {start}")
    db_path = Path(resolve_runtime_db_path(None, ws, env))
    projects = list(ProjectRegistry(db_path).list_projects())

    pid = project_id or env.get("MEMORYMESH_PROJECT")
    if pid:
        project = next((p for p in projects if p.project_id == pid), None)
        if project is None:
            known = ", ".join(p.project_id for p in projects) or "none"
            raise NoProject(f"unknown project {pid!r} (known: {known})")
    else:
        project = current_project(ws, start, projects)
        if project is None:
            best_depth = -1
            for cand in projects:
                try:
                    cand_dir = resolve_entry_dir(ws, db_path, cand)
                    start.relative_to(cand_dir)
                except (LocateError, ValueError, OSError, Exception):
                    continue
                if len(cand_dir.parts) > best_depth:
                    project = cand
                    best_depth = len(cand_dir.parts)
        if project is None and len(projects) == 1:
            project = projects[0]
        if project is None:
            known = ", ".join(p.project_id for p in projects) or "none registered"
            raise NoProject(f"{start} is not inside a registered project (known: {known})")
    return Located(ws=ws, db_path=db_path, projects=projects, project=project, start=start)


def project_row(db_path: Path, project_id: str) -> dict | None:
    """Read-only peek at ws_projects without opening the full engine."""
    conn = sqlite3.connect(str(db_path), timeout=10)
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT last_scan_at, last_commit, scanner_version FROM ws_projects WHERE project_id=?",
            (project_id,),
        ).fetchone()
        return dict(row) if row else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()
