"""Safe, git-aware file discovery. Never returns secrets-bearing files."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

from memorymesh.workspace import MM_DIRNAME, PROJECT_FILE

MAX_FILE_BYTES = 512 * 1024

_ENV_EXAMPLES = {".env.example", ".env.sample", ".env.template", ".env.dist"}
_KEY_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")
_SECRET_NAMES = {
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", ".netrc", ".pgpass",
    "credentials", "credentials.json", "secrets.json", "secrets.yaml", "secrets.yml",
}


class SkipFile(Exception):
    pass


def is_sensitive(relpath: str) -> bool:
    name = PurePosixPath(relpath).name.lower()
    if name.startswith(".env") and name not in _ENV_EXAMPLES:
        return True
    return name in _SECRET_NAMES or name.endswith(_KEY_SUFFIXES)


def _git_listing(root: Path) -> Optional[list[str]]:
    try:
        p = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return [n.decode("utf-8", "surrogateescape") for n in p.stdout.split(b"\0") if n]


def _walk_listing(root: Path, ignore: set[str]) -> list[str]:
    names: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in ignore]
        base = Path(dirpath).relative_to(root)
        for fname in filenames:
            names.append((base / fname).as_posix())
    return names


def _nested_project_roots(root: Path, names: Iterable[str]) -> set[str]:
    dirs: set[str] = set()
    for rel in names:
        parent = PurePosixPath(rel).parent
        while str(parent) not in (".", ""):
            dirs.add(parent.as_posix())
            parent = parent.parent
    return {d for d in dirs if (root / d / MM_DIRNAME / PROJECT_FILE).is_file()}


def list_project_files(root: Path, ignore: Iterable[str]) -> list[str]:
    """Sorted POSIX relative paths of candidate files (respects .gitignore when in a git repo,
    skips ignored dirs, nested projects, symlinks and secret-bearing files)."""
    root = Path(root).resolve()
    ignore_set = set(ignore)
    names = _git_listing(root)
    if names is None:
        names = _walk_listing(root, ignore_set)
    nested = _nested_project_roots(root, names)
    kept = []
    for rel in set(names):
        parts = PurePosixPath(rel).parts
        if any(p in ignore_set for p in parts):
            continue
        if any(rel.startswith(n + "/") for n in nested):
            continue
        if is_sensitive(rel):
            continue
        full = root / rel
        try:
            if full.is_symlink() or not full.is_file():
                continue
        except OSError:
            continue
        kept.append(rel)
    return sorted(kept)


def read_file(root: Path, relpath: str) -> tuple[bytes, str]:
    path = Path(root) / relpath
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise SkipFile(f"larger than {MAX_FILE_BYTES} bytes")
        data = path.read_bytes()
    except OSError as exc:
        raise SkipFile(f"unreadable: {exc.strerror or exc}") from exc
    if b"\0" in data[:8192]:
        raise SkipFile("binary file")
    try:
        return data, data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise SkipFile("not valid UTF-8") from exc
