"""Thin git helpers via the git binary. Every function degrades to None without git."""
from __future__ import annotations

import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


def _git(root: Path, *args: str, timeout: int = 30) -> Optional[str]:
    try:
        p = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, timeout=timeout
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8", "replace").strip()


def head_commit(root: Path) -> Optional[str]:
    return _git(root, "rev-parse", "HEAD") or None


def file_commit_time(root: Path, relpath: str) -> Optional[datetime]:
    """Last commit time of a CLEAN tracked file; None if untracked/dirty/no git."""
    status = _git(root, "status", "--porcelain", "--", relpath)
    if status is None or status:
        return None
    stamp = _git(root, "log", "-1", "--format=%cI", "--", relpath)
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp).astimezone(timezone.utc)
    except ValueError:
        return None


def file_mtime(root: Path, relpath: str) -> datetime:
    return datetime.fromtimestamp((root / relpath).stat().st_mtime, timezone.utc)


def iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def is_repo(root: Path) -> bool:
    return _git(root, "rev-parse", "--is-inside-work-tree") == "true"


def is_clean(root: Path, exclude: tuple[str, ...] = (".memorymesh",)) -> Optional[bool]:
    """True when nothing under `root` (ignoring excluded paths) is modified or untracked."""
    specs = [".", *(f":(exclude){e}" for e in exclude)]
    out = _git(root, "status", "--porcelain", "--", *specs)
    return None if out is None else out == ""


def commit_exists(root: Path, sha: str) -> bool:
    return _git(root, "cat-file", "-e", f"{sha}^{{commit}}") is not None


def log_since(root: Path, since: Optional[str], limit: int = 200) -> Optional[str]:
    """Raw log fields separated by \\x1f and records by \\x1e: sha, committer date, subject, body."""
    rng = [f"{since}..HEAD"] if since else []
    return _git(root, "log", f"-n{limit}", "--format=%H%x1f%cI%x1f%s%x1f%b%x1e", *rng)


def config_get(root: Path, key: str) -> Optional[str]:
    return _git(root, "config", "--get", key) or None


def git_hooks_dir(root: Path) -> Optional[Path]:
    out = _git(root, "rev-parse", "--git-path", "hooks")
    if not out:
        return None
    p = Path(out)
    return p if p.is_absolute() else (Path(root) / p).resolve()
