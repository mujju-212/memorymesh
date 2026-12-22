"""Stop hook wrapper: capture the session transcript at session end and push to hub if configured.

Reads the Claude Code hook JSON payload from stdin once, runs ``memorymesh capture``
against the DB resolved from ``payload['cwd']``, and then triggers a fail-safe
``auto_sync(..., direction="push")`` against the same DB when a hub URL is configured.
Never blocks the harness: always exits 0 on failure.
"""

from __future__ import annotations

import contextlib
import os
import sys

from memorymesh.capture.hooks.pre_compact import (
    read_hook_payload,
    resolve_hook_context,
    run_pre_compact,
)


def main() -> int:
    try:
        payload = read_hook_payload()
        run_pre_compact(payload)
        from memorymesh.sync.auto import auto_sync

        _, ws, db_path = resolve_hook_context(payload)
        ws_mm_dir = getattr(ws, "mm_dir", None) if ws is not None else None
        with contextlib.redirect_stdout(sys.stderr):
            auto_sync(
                db_path,
                direction="push",
                agent_id=os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@local"),
                ws_mm_dir=ws_mm_dir,
            )
    except (Exception, SystemExit):
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
