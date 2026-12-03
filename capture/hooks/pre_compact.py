"""PreCompact hook wrapper: capture the session transcript before compaction.

Reads the Claude Code hook JSON payload from stdin, extracts a transcript
path if present, and runs `memorymesh capture`. Idempotent via
content-addressed event dedup. Never blocks the harness: exits 0 on failure.
"""

from __future__ import annotations

import json
import sys


def _transcript_path(payload: dict) -> str | None:
    # Hook payload shapes vary by client version (TRD.md:651 ⚠️VERIFY);
    # accept any of the common keys.
    for key in ("transcript_path", "transcriptPath", "session_file", "file_path"):
        val = payload.get(key)
        if isinstance(val, str) and val:
            return val
    return None


def main() -> int:
    from memorymesh.cli import main as cli_main

    try:
        payload = json.load(sys.stdin) if not sys.stdin.isatty() else {}
    except Exception:
        payload = {}

    transcript = _transcript_path(payload)
    if not transcript:
        print("memorymesh pre_compact hook: no transcript path in payload; skipping", file=sys.stderr)
        return 0

    try:
        return cli_main(["capture", "--session", str(payload.get("session_id", "")),
                         "--transcript", transcript])
    except Exception as exc:  # hooks must never block the harness
        print(f"memorymesh pre_compact hook failed: {exc}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
