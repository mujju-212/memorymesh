"""SessionStart hook wrapper: print the MemoryMesh briefing (PRD §9.3 path B).

Reads the Claude Code hook JSON payload from stdin (unused beyond parsing),
then prints `memorymesh brief` output for injection into context.
Never blocks the harness: any failure logs to stderr and exits 0.
"""

from __future__ import annotations

import os
import sys


def main() -> int:
    from memorymesh.capture.hooks.pre_compact import (
        read_hook_payload,
        resolve_hook_context,
    )
    from memorymesh.cli import main as cli_main

    try:
        payload = read_hook_payload()
        cwd, _, resolved_db = resolve_hook_context(payload)
        argv = ["brief"]
        if resolved_db:
            argv.extend(["--db", str(resolved_db)])
        if os.environ.get("MEMORYMESH_AUTO_INDEX") == "1":
            argv.extend(
                [
                    "--refresh-codebase",
                    os.environ.get("MEMORYMESH_CODEBASE_ROOT", str(cwd)),
                ]
            )
        return cli_main(argv)
    except (Exception, SystemExit) as exc:  # hooks must never block the harness
        print(f"memorymesh session_start hook failed: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
