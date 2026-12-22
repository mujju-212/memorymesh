"""PreCompact hook wrapper: capture the session transcript before compaction.

Reads the Claude Code hook JSON payload from stdin, resolves the target project
workspace from ``payload['cwd']`` (falling back to ``Path.cwd()``), extracts a
transcript path if present, and runs ``memorymesh capture --db <db_path>``.
Idempotent via content-addressed event dedup. Never blocks the harness: always exits 0.
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any


def read_hook_payload() -> dict[str, Any]:
    """Read and parse the hook JSON payload from stdin once."""
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        raw = sys.stdin.read()
        if not raw or not raw.strip():
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _transcript_path(payload: dict[str, Any]) -> str | None:
    for key in ("transcript_path", "transcriptPath", "session_file", "file_path"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def resolve_hook_cwd(payload: dict[str, Any]) -> Path:
    """Use payload['cwd'] if it points to an existing directory, else Path.cwd()."""
    raw_cwd = payload.get("cwd")
    if isinstance(raw_cwd, str) and raw_cwd.strip():
        try:
            cand = Path(raw_cwd).expanduser().resolve()
            if cand.is_dir():
                return cand
        except (OSError, ValueError):
            pass
    return Path.cwd()


def resolve_hook_context(payload: dict[str, Any]) -> tuple[Path, Any, str]:
    """Resolve (cwd, workspace, db_path) consistently for PreCompact and Stop hooks."""
    from memorymesh.workspace import find_workspace, resolve_runtime_db_path

    cwd = resolve_hook_cwd(payload)
    ws = find_workspace(cwd)
    db_path = resolve_runtime_db_path(None, ws, os.environ)
    return cwd, ws, db_path


def run_pre_compact(payload: dict[str, Any]) -> int:
    """Capture session transcript against the DB resolved from payload['cwd']. Always returns 0."""
    from memorymesh.cli import main as cli_main

    transcript = _transcript_path(payload)
    if not transcript:
        print("memorymesh pre_compact hook: no transcript path in payload; skipping", file=sys.stderr)
        return 0

    try:
        _, _, db_path = resolve_hook_context(payload)
        with contextlib.redirect_stdout(sys.stderr):
            cli_main(
                [
                    "capture",
                    "--db",
                    str(db_path),
                    "--session",
                    str(payload.get("session_id", "")),
                    "--transcript",
                    transcript,
                ]
            )
    except (Exception, SystemExit) as exc:  # hooks must never block the harness
        print(f"memorymesh pre_compact hook failed: {exc}", file=sys.stderr)
        return 0
    return 0


def main() -> int:
    try:
        return run_pre_compact(read_hook_payload())
    except (Exception, SystemExit):
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
