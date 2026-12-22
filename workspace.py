"""Workspace and project model (filesystem only, no database access)."""
from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterable, Mapping, Optional, Protocol

MM_DIRNAME = ".memorymesh"
WORKSPACE_FILE = "workspace.toml"
PROJECT_FILE = "project.toml"
DB_FILENAME = "memory.db"
FORMAT_VERSION = 1

DEFAULT_IGNORE: tuple[str, ...] = (
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "node_modules",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", "dist", "build",
    MM_DIRNAME,
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")


class WorkspaceError(Exception):
    """Invalid workspace or project operation."""


# --------------------------------------------------------------------- ids
def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", text.strip().lower()).strip("-_")
    return slug[:63].strip("-_") or "project"


def validate_id(value: str, what: str = "id") -> str:
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise WorkspaceError(
            f"invalid {what} {value!r}: use lowercase letters, digits, '-' or '_' (max 63 chars)"
        )
    return value


# ------------------------------------------------------------------ models
@dataclass(frozen=True)
class Workspace:
    root: Path
    workspace_id: str
    _mm_dir: Optional[Path] = None

    @property
    def mm_dir(self) -> Path:
        return self._mm_dir if self._mm_dir is not None else self.root / MM_DIRNAME

    @property
    def db_path(self) -> Path:
        return self.mm_dir / DB_FILENAME


def resolve_project_path(ws: Workspace, rel_path: str) -> Path:
    """Absolute path for a project's relative path; refuses to leave the workspace."""
    root = ws.root.resolve()
    target = (root / rel_path).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise WorkspaceError(f"project path {rel_path!r} escapes the workspace root") from exc
    return target


@dataclass(frozen=True)
class Project:
    project_id: str
    name: str
    rel_path: str  # POSIX style, relative to the workspace root ("." for the root itself)
    ignore: tuple[str, ...] = DEFAULT_IGNORE

    def abs_path(self, ws: Workspace) -> Path:
        return resolve_project_path(ws, self.rel_path)


class ProjectLike(Protocol):
    @property
    def project_id(self) -> str: ...
    @property
    def rel_path(self) -> str: ...


# --------------------------------------------------------------- toml i/o
def _q(value: str) -> str:
    # JSON string escaping is a valid TOML basic string.
    return json.dumps(value, ensure_ascii=False)


def _toml_list(items: Iterable[str]) -> str:
    return "[" + ", ".join(_q(i) for i in items) + "]"


def _atomic_write(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _read_toml(path: Path, what: str) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise WorkspaceError(f"cannot read {what} {path}: {exc}") from exc


def _check_version(section: Mapping, path: Path) -> None:
    version = section.get("format_version", 1)
    if not isinstance(version, int) or version > FORMAT_VERSION:
        raise WorkspaceError(
            f"{path} was written by a newer MemoryMesh (format_version={version!r})"
        )


# --------------------------------------------------------------- workspace
def _load_workspace(root: Path, cfg: Path, mm_dir: Optional[Path] = None) -> Workspace:
    data = _read_toml(cfg, "workspace config")
    section = data.get("workspace")
    if not isinstance(section, dict) or not isinstance(section.get("id"), str):
        raise WorkspaceError(f"{cfg}: missing [workspace] id")
    _check_version(section, cfg)
    return Workspace(
        root=root,
        workspace_id=validate_id(section["id"], "workspace id"),
        _mm_dir=mm_dir,
    )


def _bootstrap_home_workspace(home_mm: Path) -> Workspace:
    """Create workspace.toml, .gitignore, and initialize memory.db inside `home_mm`."""
    home_mm.mkdir(parents=True, exist_ok=True)
    cfg = home_mm / WORKSPACE_FILE
    if not cfg.is_file():
        _atomic_write(
            cfg,
            "\n".join(
                ["[workspace]", f"id = {_q('global')}", f"format_version = {FORMAT_VERSION}", ""]
            ),
        )
    gitignore = home_mm / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*.db\n*.db-wal\n*.db-shm\n", encoding="utf-8")
    db_file = home_mm / DB_FILENAME
    if not db_file.exists():
        try:
            from memorymesh.core.store import MemoryStore

            s = MemoryStore(db_file)
            s.close()
        except Exception:
            pass
    mm_override = home_mm if home_mm.name != MM_DIRNAME else None
    return _load_workspace(home_mm.parent, cfg, mm_dir=mm_override)


def global_home_dir(env: Optional[Mapping[str, str]] = None) -> Path:
    """Return the central hidden MemoryMesh home directory (~/.memorymesh or $MEMORYMESH_HOME)."""
    source_env = os.environ if env is None else env
    raw = source_env.get("MEMORYMESH_HOME")
    if raw:
        return Path(raw).expanduser().resolve()
    home_override = source_env.get("HOME")
    if home_override and (os.name != "nt" or Path(home_override).drive or not home_override.startswith("/")):
        return (Path(home_override).expanduser() / MM_DIRNAME).resolve()
    return (Path.home() / MM_DIRNAME).resolve()


def ensure_global_workspace(env: Optional[Mapping[str, str]] = None) -> Workspace:
    """Ensure central ~/.memorymesh/workspace.toml and memory.db exist and return the Workspace."""
    home_mm = global_home_dir(env)
    return _bootstrap_home_workspace(home_mm)


def find_workspace(start: Optional[Path] = None) -> Optional[Workspace]:
    """Walk upward from `start` (default: cwd) looking for .memorymesh/workspace.toml."""
    cur = Path(start if start is not None else Path.cwd()).resolve()
    if cur.is_file():
        cur = cur.parent
    real_home_mm = (Path.home() / MM_DIRNAME).resolve()
    eff_home_mm = global_home_dir()
    temp_root: Optional[Path] = None
    try:
        cand_tmp = Path(tempfile.gettempdir()).resolve()
        if cur == cand_tmp or cand_tmp in cur.parents:
            temp_root = cand_tmp
    except OSError:
        temp_root = None
    for directory in (cur, *cur.parents):
        if temp_root is not None and directory in temp_root.parents:
            break
        if (directory / MM_DIRNAME).resolve() == real_home_mm and eff_home_mm != real_home_mm:
            continue
        cfg = directory / MM_DIRNAME / WORKSPACE_FILE
        if cfg.is_file():
            return _load_workspace(directory, cfg)
    # Fallback to central hidden home (~/.memorymesh/workspace.toml) when present
    home_cfg = eff_home_mm / WORKSPACE_FILE
    if home_cfg.is_file():
        mm_override = eff_home_mm if eff_home_mm.name != MM_DIRNAME else None
        return _load_workspace(home_cfg.parent.parent, home_cfg, mm_dir=mm_override)
    return None


def require_workspace(start: Optional[Path] = None) -> Workspace:
    ws = find_workspace(start)
    if ws is None:
        where = Path(start if start is not None else Path.cwd()).resolve()
        raise WorkspaceError(
            f"no MemoryMesh workspace found from {where} upward; run 'memorymesh workspace init'"
        )
    return ws


def init_workspace(
    root: Path, workspace_id: Optional[str] = None, *, exist_ok: bool = False
) -> Workspace:
    root = Path(root).resolve()
    if not root.is_dir():
        raise WorkspaceError(f"not a directory: {root}")
    mm_dir = root / MM_DIRNAME
    cfg = mm_dir / WORKSPACE_FILE
    if cfg.exists():
        if not exist_ok:
            raise WorkspaceError(f"workspace already initialised at {root}")
        return _load_workspace(root, cfg)

    wid = validate_id(workspace_id, "workspace id") if workspace_id else slugify(root.name)
    mm_dir.mkdir(exist_ok=True)
    _atomic_write(
        cfg,
        "\n".join(
            ["[workspace]", f"id = {_q(wid)}", f"format_version = {FORMAT_VERSION}", ""]
        ),
    )
    gitignore = mm_dir / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text("*.db\n*.db-wal\n*.db-shm\n", encoding="utf-8")
    return Workspace(root=root, workspace_id=wid)


# ---------------------------------------------------------------- projects
def _load_project(target: Path, root: Path) -> Project:
    cfg = target / MM_DIRNAME / PROJECT_FILE
    data = _read_toml(cfg, "project config")
    section = data.get("project")
    if not isinstance(section, dict) or not isinstance(section.get("id"), str):
        raise WorkspaceError(f"{cfg}: missing [project] id")
    _check_version(section, cfg)
    ignore = section.get("ignore", list(DEFAULT_IGNORE))
    if not isinstance(ignore, list) or not all(isinstance(i, str) for i in ignore):
        raise WorkspaceError(f"{cfg}: 'ignore' must be a list of strings")
    pid = validate_id(section["id"], "project id")
    name = section.get("name") if isinstance(section.get("name"), str) else pid
    rel = target.resolve().relative_to(root).as_posix()
    return Project(project_id=pid, name=name, rel_path=rel, ignore=tuple(ignore))


def load_project(path: Path, ws_root: Optional[Path] = None) -> Optional[Project]:
    """Load `<path>/.memorymesh/project.toml` if present, otherwise return None."""
    target = Path(path).resolve()
    cfg = target / MM_DIRNAME / PROJECT_FILE
    if not cfg.is_file():
        return None
    root = Path(ws_root).resolve() if ws_root is not None else target
    return _load_project(target, root)


def _write_project(target: Path, project: Project) -> None:
    mm_dir = target / MM_DIRNAME
    mm_dir.mkdir(exist_ok=True)
    lines = [
        "[project]",
        f"id = {_q(project.project_id)}",
        f"name = {_q(project.name)}",
        f"format_version = {FORMAT_VERSION}",
        f"ignore = {_toml_list(project.ignore)}",
        "",
    ]
    _atomic_write(mm_dir / PROJECT_FILE, "\n".join(lines))


def add_project(
    ws: Workspace,
    path: Path,
    *,
    name: Optional[str] = None,
    project_id: Optional[str] = None,
) -> Project:
    """Create (or load) <path>/.memorymesh/project.toml. Existing config keeps its id."""
    target = Path(path)
    if not target.is_absolute():
        target = Path.cwd() / target
    target = target.resolve()
    if not target.is_dir():
        raise WorkspaceError(f"not a directory: {target}")
    try:
        rel = target.relative_to(ws.root)
    except ValueError as exc:
        raise WorkspaceError(f"{target} is outside the workspace root {ws.root}") from exc

    cfg = target / MM_DIRNAME / PROJECT_FILE
    if cfg.is_file():
        project = _load_project(target, ws.root)
        if project_id is not None and project_id != project.project_id:
            raise WorkspaceError(
                f"{target} is already project {project.project_id!r}; cannot rename it to {project_id!r}"
            )
        if name and name != project.name:
            project = replace(project, name=name)
            _write_project(target, project)
        return project

    display = name or target.name
    pid = validate_id(project_id, "project id") if project_id else slugify(display)
    project = Project(project_id=pid, name=display, rel_path=rel.as_posix())
    _write_project(target, project)
    return project


def discover_projects(ws: Workspace, max_depth: int = 3) -> tuple[list[Project], list[str]]:
    """Find every project.toml under the workspace. Returns (projects, errors)."""
    skip = set(DEFAULT_IGNORE)
    found: list[Project] = []
    errors: list[str] = []
    for dirpath, dirnames, _ in os.walk(ws.root):
        here = Path(dirpath)
        depth = len(here.relative_to(ws.root).parts)
        if (here / MM_DIRNAME / PROJECT_FILE).is_file():
            try:
                found.append(_load_project(here, ws.root))
            except WorkspaceError as exc:
                errors.append(str(exc))
        dirnames[:] = [d for d in dirnames if d not in skip] if depth < max_depth else []
    return sorted(found, key=lambda p: p.project_id), errors


def current_project(
    ws: Workspace, cwd: Path, projects: Iterable[ProjectLike]
) -> Optional[ProjectLike]:
    """The registered project containing `cwd`; the deepest one wins."""
    cwd = Path(cwd).resolve()
    best: Optional[ProjectLike] = None
    best_depth = -1
    for p in projects:
        try:
            base = resolve_project_path(ws, p.rel_path)
            cwd.relative_to(base)
        except (WorkspaceError, ValueError, OSError):
            continue
        if len(base.parts) > best_depth:
            best, best_depth = p, len(base.parts)
    return best


def _db_is_empty(db_path: Path) -> bool:
    """Return True if an existing SQLite DB has zero events and zero registered projects."""
    import sqlite3

    try:
        conn = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True, timeout=2.0)
    except sqlite3.Error:
        return False
    try:
        ev = 0
        pr = 0
        try:
            ev = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        except sqlite3.Error:
            pass
        try:
            pr = int(conn.execute("SELECT COUNT(*) FROM ws_projects").fetchone()[0])
        except sqlite3.Error:
            pass
        return ev == 0 and pr == 0
    finally:
        conn.close()


def _is_under_temp(path: Path) -> bool:
    try:
        cand_tmp = Path(tempfile.gettempdir()).resolve()
        res = path.resolve()
        return res == cand_tmp or cand_tmp in res.parents
    except OSError:
        return False


def _same_env_tier_for_home(ws: Workspace, home_mm: Path, env: Optional[Mapping[str, str]]) -> bool:
    """Allow central home DB sharing unless a temp-dir workspace is paired with the real user home."""
    source_env = os.environ if env is None else env
    if source_env.get("MEMORYMESH_HOME") or source_env.get("HOME"):
        return True
    if _is_under_temp(ws.root) and not _is_under_temp(home_mm):
        return False
    return True


# ----------------------------------------------------------------- db path
def resolve_db_path(
    explicit: Optional[str],
    ws: Optional[Workspace],
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """Precedence: --db > $MEMORYMESH_DB > workspace DB > memorymesh.db"""
    if explicit:
        return explicit
    env_value = (env if env is not None else os.environ).get("MEMORYMESH_DB")
    if env_value:
        return env_value
    if ws is not None:
        return str(ws.db_path)
    return "memorymesh.db"


def resolve_runtime_db_path(
    explicit: Optional[str],
    ws: Optional[Workspace],
    env: Optional[Mapping[str, str]] = None,
) -> str:
    """Runtime DB resolution supporting central ~/.memorymesh/memory.db routing."""
    if explicit:
        return explicit
    env_value = (env if env is not None else os.environ).get("MEMORYMESH_DB")
    if env_value:
        return env_value
    home_mm = global_home_dir(env)
    home_db = home_mm / DB_FILENAME
    if ws is not None:
        if (
            _same_env_tier_for_home(ws, home_mm, env)
            and (home_mm / WORKSPACE_FILE).is_file()
            and home_db.is_file()
            and ws.mm_dir.resolve() != home_mm
            and (not ws.db_path.is_file() or _db_is_empty(ws.db_path))
        ):
            return str(home_db)
        return str(ws.db_path)
    if (home_mm / WORKSPACE_FILE).is_file() or home_db.is_file():
        return str(home_db)
    return "memorymesh.db"
