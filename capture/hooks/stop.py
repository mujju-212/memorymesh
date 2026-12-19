"""Stop hook wrapper: capture the session transcript at session end and push to hub if configured.

Reads the Claude Code hook JSON payload from stdin, runs `memorymesh capture`
on the transcript if present, and then triggers a fail-safe `auto_sync(..., direction="push")`
when a hub URL is configured. Never blocks the harness: always exits 0 on failure.
"""

from __future__ import annotations

import os
from pathlib import Path

from memorymesh.capture.hooks.pre_compact import main as _pre_compact_main


def main() -> int:
    rc = _pre_compact_main()
    try:
        from memorymesh.sync.auto import auto_sync
        from memorymesh.workspace import find_workspace, resolve_runtime_db_path

        ws = find_workspace(Path.cwd())
        db_path = resolve_runtime_db_path(None, ws, os.environ)
        ws_mm_dir = ws.mm_dir if ws is not None else None
        auto_sync(
            db_path,
            direction="push",
            agent_id=os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@local"),
            ws_mm_dir=ws_mm_dir,
        )
    except Exception:
        pass
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
