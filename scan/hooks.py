"""Git hooks running `memorymesh update --quiet` in the background after commit/merge/checkout."""
from __future__ import annotations

import re
import shlex
import shutil
from pathlib import Path
from typing import Iterable

from memorymesh.scan import gitinfo
from memorymesh.workspace import WorkspaceError

HOOK_NAMES = ("post-commit", "post-merge", "post-checkout")


class HookError(WorkspaceError):
    pass


def block_markers(pid: str) -> tuple[str, str]:
    return f"# >>> memorymesh:{pid} >>>", f"# <<< memorymesh:{pid} <<<"


def render_block(hook: str, pid: str, project_dir: Path, command: str) -> str:
    begin, end = block_markers(pid)
    cond = '[ "${3:-}" = "1" ] && ' if hook == "post-checkout" else ""
    return "\n".join(
        [
            begin,
            "# managed by 'memorymesh hooks install'; remove with 'memorymesh hooks uninstall'",
            f"MM_CMD={shlex.quote(command)}",
            f"MM_DIR={shlex.quote(project_dir.as_posix())}",
            f'if {cond}command -v "$MM_CMD" >/dev/null 2>&1 && [ -d "$MM_DIR" ]; then',
            f'  ( unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE; cd "$MM_DIR" && '
            f'"$MM_CMD" update --quiet --project {shlex.quote(pid)} >/dev/null 2>&1'
            + (
                '; if [ "${MEMORYMESH_AUTO_SYNC:-1}" != "0" ] && '
                '([ -n "${MEMORYMESH_HUB_URL:-}" ] || [ -f "$MM_DIR/.memorymesh/hub_url" ]); then '
                '"$MM_CMD" sync >/dev/null 2>&1 || true; fi'
                if hook == "post-commit"
                else ""
            )
            + ' ) &',
            "fi",
            end,
            "",
        ]
    )


def _strip_block(text: str, pid: str) -> str:
    begin, end = block_markers(pid)
    return re.sub(rf"\n?{re.escape(begin)}.*?{re.escape(end)}\n?", "\n", text, flags=re.S)


def _is_shell(shebang: str) -> bool:
    return bool(re.search(r"\b(sh|bash|dash|zsh|ksh)\b", shebang))


def _read(path: Path) -> str:
    return path.read_bytes().decode("utf-8") if path.exists() else ""


def install_hooks(
    hooks_path: Path,
    pid: str,
    project_dir: Path,
    command: str,
    names: Iterable[str] = HOOK_NAMES,
) -> list[Path]:
    hooks_path = Path(hooks_path)
    existing: dict[str, str] = {}
    for name in names:
        text = _read(hooks_path / name)
        first = text.splitlines()[0] if text.strip() else ""
        if first.startswith("#!") and not _is_shell(first):
            raise HookError(
                f"{hooks_path / name} is not a shell script ({first!r}); "
                "add the memorymesh call to it manually"
            )
        existing[name] = text

    hooks_path.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in names:
        text = _strip_block(existing[name], pid)
        if not text.strip():
            text = "#!/bin/sh\n"
        if not text.endswith("\n"):
            text += "\n"
        text += render_block(name, pid, Path(project_dir), command)
        path = hooks_path / name
        path.write_bytes(text.encode("utf-8"))
        path.chmod(path.stat().st_mode | 0o111)
        written.append(path)
    return written


def uninstall_hooks(
    hooks_path: Path, pid: str, names: Iterable[str] = HOOK_NAMES
) -> list[Path]:
    changed: list[Path] = []
    for name in names:
        path = Path(hooks_path) / name
        if not path.exists():
            continue
        text = _read(path)
        new = _strip_block(text, pid)
        if new == text:
            continue
        body = [ln for ln in new.splitlines() if ln.strip() and not ln.startswith("#!")]
        if body:
            path.write_bytes(new.encode("utf-8"))
        else:
            path.unlink()
        changed.append(path)
    return changed


def hook_status(
    hooks_path: Path, pid: str, names: Iterable[str] = HOOK_NAMES
) -> dict[str, bool]:
    begin, _ = block_markers(pid)
    return {n: begin in _read(Path(hooks_path) / n) for n in names}


def resolve_hooks_dir(root: Path) -> Path:
    if not gitinfo.is_repo(root):
        raise HookError(f"{root} is not inside a git work tree")
    custom = gitinfo.config_get(root, "core.hooksPath")
    if custom:
        raise HookError(
            f"core.hooksPath is set to {custom!r} (shared hooks, e.g. husky); "
            "refusing to modify it. Add 'memorymesh update --quiet' there yourself"
        )
    d = gitinfo.git_hooks_dir(root)
    if d is None:
        raise HookError("cannot locate the git hooks directory")
    return d


def default_command() -> str:
    found = shutil.which("memorymesh")
    return Path(found).as_posix() if found else "memorymesh"
