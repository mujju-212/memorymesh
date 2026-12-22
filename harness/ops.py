"""Harness operations. Mutations shell out to the CLI contracts cleanly."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from memorymesh.locate import (
    Located,
    LocateError,
    NoProject,
    NoWorkspace,
    locate,
    project_row,
)

CLI_PREFIX = [
    sys.executable,
    "-P",
    "-c",
    "import sys; from memorymesh.cli import main; sys.exit(main())",
]


@dataclass
class CliResult:
    code: int
    out: str = ""
    err: str = ""
    data: object = None
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.code == 0

    def tail(self, n: int = 300) -> str:
        return (self.err.strip() or self.out.strip())[-n:]


def run_cli(
    args, *, cwd, env_extra: dict | None = None, timeout: float = 60.0
) -> CliResult:
    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    env.update(env_extra or {})
    try:
        p = subprocess.run(
            [*CLI_PREFIX, *args],
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return CliResult(124, err=f"timed out after {timeout:.0f}s", timed_out=True)
    except OSError as e:
        return CliResult(127, err=str(e))
    data, s = None, p.stdout.strip()
    if s and s[0] in "{[":
        try:
            data = json.loads(s)
        except ValueError:
            pass
    return CliResult(p.returncode, p.stdout, p.stderr, data)


def project_env(loc: Located) -> dict:
    return {
        "MEMORYMESH_PROJECT": loc.project_id,
        "MEMORYMESH_DB": str(loc.db_path),
    }


def enrichment_path(loc: Located) -> Path:
    return loc.ws.mm_dir / f"init-brief-{loc.project_id}.md"


def init_project(
    loc: Located, *, force: bool = False, git_history: int = 30, include_codebase: bool = False, timeout: float = 120.0
) -> CliResult:
    args = ["init", "--json", "--brief-file", str(enrichment_path(loc)), "--git-history", str(int(git_history))]
    if force:
        args.append("--force")
    if include_codebase:
        args.append("--include-codebase")
    return run_cli(args, cwd=loc.project_dir, env_extra=project_env(loc), timeout=timeout)


def update_project(
    loc: Located,
    *,
    plan: bool = False,
    force: bool = False,
    wait: int = 5,
    backfill_history: int = 0,
    include_codebase: bool = False,
    timeout: float = 30.0,
) -> CliResult:
    args = ["update", "--json", "--wait", str(int(wait))]
    if plan:
        args.append("--plan")
    if force:
        args.append("--force")
    if backfill_history > 0:
        args.extend(["--backfill-history", str(int(backfill_history))])
    if include_codebase:
        args.append("--include-codebase")
    return run_cli(args, cwd=loc.project_dir, env_extra=project_env(loc), timeout=timeout)


def pending(loc: Located, ack: list | None = None) -> dict:
    cleared = False
    refs = list(ack or [])
    if "enrichment" in refs:
        refs.remove("enrichment")
        try:
            enrichment_path(loc).unlink()
            cleared = True
        except FileNotFoundError:
            pass
    if refs:
        r = run_cli(
            ["pending", "--json", "--ack", *refs],
            cwd=loc.project_dir,
            env_extra=project_env(loc),
            timeout=30,
        )
        if not r.ok:
            return {"ok": False, "error": r.tail()}
    r = run_cli(
        ["pending", "--json"],
        cwd=loc.project_dir,
        env_extra=project_env(loc),
        timeout=30,
    )
    return {
        "ok": r.ok,
        "items": r.data if r.data is not None else r.out.strip(),
        "enrichment_pending": enrichment_path(loc).is_file(),
        "enrichment_cleared": cleared,
        **({} if r.ok else {"error": r.tail()}),
    }


def git_toplevel(start: Path) -> Path | None:
    try:
        p = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(start),
            capture_output=True,
            text=True,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return (
        Path(p.stdout.strip()).resolve()
        if p.returncode == 0 and p.stdout.strip()
        else None
    )


@dataclass
class Ready:
    loc: Located | None
    actions: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _bootstrap(start: Path, err: Exception, r: Ready) -> Located | None:
    root = git_toplevel(start) or start
    if isinstance(err, NoWorkspace):
        env_home = os.environ.get("MEMORYMESH_HOME", "").strip()
        ws_dir = root
        if env_home:
            cand = Path(env_home).expanduser().resolve()
            try:
                root.resolve().relative_to(cand)
                ws_dir = cand
                ws_dir.mkdir(parents=True, exist_ok=True)
            except ValueError:
                ws_dir = root
        res = run_cli(["workspace", "init"], cwd=ws_dir, timeout=30)
        r.actions.append("workspace init")
        if not res.ok:
            r.notes.append(f"workspace init failed ({res.code}): {res.tail()}")
            return None
    res = run_cli(["project", "add", str(root)], cwd=root, timeout=30)
    r.actions.append("project add")
    if not res.ok:
        r.notes.append(f"project add failed ({res.code}): {res.tail()}")
        return None
    try:
        return locate(start)
    except LocateError as e:
        r.notes.append(str(e))
        return None


def ensure_ready(
    start,
    *,
    bootstrap: bool = False,
    do_update: bool = True,
    init_timeout: float = 80.0,
    update_timeout: float = 20.0,
) -> Ready:
    """Make project ready: (bootstrap) -> init if unscanned -> else update."""
    r = Ready(None)
    start = Path(start).resolve()
    try:
        loc = locate(start)
    except (NoWorkspace, NoProject) as e:
        if not bootstrap:
            r.notes.append(str(e))
            return r
        loc = _bootstrap(start, e, r)
        if loc is None:
            return r
    except LocateError as e:
        r.notes.append(str(e))
        return r
    r.loc = loc
    row = project_row(loc.db_path, loc.project_id) or {}
    if not row.get("last_scan_at"):
        res = init_project(loc, timeout=init_timeout)
        r.actions.append("init")
        if not res.ok:
            r.notes.append(f"init failed ({res.code}): {res.tail()}")
    elif do_update:
        res = update_project(loc, timeout=update_timeout)
        r.actions.append("update")
        if res.timed_out:
            r.notes.append("update timed out; context may be stale")
        elif not res.ok:
            r.notes.append(f"update exited {res.code}: {res.tail(160)}")
    return r


def project_status(loc: Located) -> dict:
    row = project_row(loc.db_path, loc.project_id) or {}
    head = None
    try:
        from memorymesh.scan.gitinfo import head_commit

        head = head_commit(loc.project_dir)
    except Exception:
        pass
    last = None
    p = loc.ws.mm_dir / "last_update.json"
    if p.is_file():
        try:
            last = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            pass
    n_pending = None
    try:
        n_pending = len(list(loc.registry().list_pending(loc.project_id)))
    except Exception:
        pass
    return {
        "project": loc.project_id,
        "workspace": loc.ws.workspace_id,
        "root": str(loc.project_dir),
        "db": str(loc.db_path),
        "initialised": bool(row.get("last_scan_at")),
        "last_scan_at": row.get("last_scan_at"),
        "last_commit": row.get("last_commit"),
        "head": head,
        "stale": bool(
            head and row.get("last_commit") and head != row.get("last_commit")
        ),
        "scanner_version": row.get("scanner_version"),
        "pending": n_pending,
        "enrichment_pending": enrichment_path(loc).is_file(),
        "last_update": last,
    }
