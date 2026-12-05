"""SessionStart hook wrapper: print the MemoryMesh briefing (PRD §9.3 path B).

Reads the Claude Code hook JSON payload from stdin (unused beyond parsing),
then prints `memorymesh brief` output for injection into context.
Never blocks the harness: any failure logs to stderr and exits 0.
"""

from __future__ import annotations

import json
import sys


def main() -> int:
    try:
        payload = json.load(sys.stdin) if not sys.stdin.isatty() else {}
        _ = payload.get("session_id", "")
    except Exception:
        pass  # payload shape varies by client version; brief does not need it

    import os
    from memorymesh.cli import main as cli_main

    try:
        argv = ["brief"]
        if os.environ.get("MEMORYMESH_AUTO_INDEX") == "1":
            argv.extend(["--refresh-codebase", os.environ.get("MEMORYMESH_CODEBASE_ROOT", ".")])
        return cli_main(argv)
    except Exception as exc:  # hooks must never block the harness
        print(f"memorymesh session_start hook failed: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
