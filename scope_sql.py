"""Scope filtering that can be pushed into SQL, so top-k is taken *after* scoping.

Subjects: 'workspace:<id>' or 'workspace:<id>/x',
          'project:<id>' or 'project:<id>/x',
          anything else = legacy (always visible).
Scopes:   project   -> this project + workspace-shared + legacy
          workspace -> workspace-shared + legacy
          all       -> everything
GLOB is used (case-sensitive, '_' is not a wildcard), matching subject_visible().
"""
from __future__ import annotations

import re

SCOPES = ("project", "workspace", "all")
_COLUMN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?")
_QUALIFIED = ("project:", "workspace:")


def _check(scope: str, project_id: str | None) -> None:
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {SCOPES}, got {scope!r}")
    if scope == "project" and not project_id:
        raise ValueError("scope 'project' needs a project_id")


def glob_escape(text: str) -> str:
    return "".join(f"[{c}]" if c in "*?[" else c for c in text)


def _matches_owner(subject: str, kind: str, owner_id: str) -> bool:
    prefix = f"{kind}:"
    if not subject.lower().startswith(prefix):
        return False
    rest = subject[len(prefix):]
    return rest == owner_id or rest.startswith(owner_id + "/")


def subject_visible(
    subject: str,
    workspace_id: str,
    project_id: str | None,
    scope: str = "project",
) -> bool:
    _check(scope, project_id)
    s = subject.strip()
    if scope == "all" or not s.lower().startswith(_QUALIFIED):
        return True
    if _matches_owner(s, "workspace", workspace_id):
        return True
    return scope == "project" and project_id is not None and _matches_owner(
        s, "project", project_id
    )


def scope_sql(
    workspace_id: str,
    project_id: str | None,
    scope: str = "project",
    column: str = "subject",
) -> tuple[str, list[str]]:
    """Return (sql_fragment, params) to AND into a WHERE clause."""
    _check(scope, project_id)
    if not _COLUMN_RE.fullmatch(column):
        raise ValueError(f"unsafe column name: {column!r}")
    if scope == "all":
        return "1=1", []
    ws_exact = f"workspace:{workspace_id}"
    ws_glob = f"workspace:{glob_escape(workspace_id)}/*"
    clauses = [
        f"(LOWER({column}) NOT GLOB ? AND LOWER({column}) NOT GLOB ?)",
        f"({column} = ? OR {column} GLOB ?)",
    ]
    params = ["project:*", "workspace:*", ws_exact, ws_glob]
    if scope == "project":
        assert project_id is not None
        proj_exact = f"project:{project_id}"
        proj_glob = f"project:{glob_escape(project_id)}/*"
        clauses.append(f"({column} = ? OR {column} GLOB ?)")
        params.extend([proj_exact, proj_glob])
    return "(" + " OR ".join(clauses) + ")", params
