"""Stop hook wrapper: capture the session transcript at session end (path C).

Same behavior as pre_compact: read hook payload from stdin, run
`memorymesh capture` on the transcript if a path is present.
Never blocks the harness: exits 0 on failure.
"""

from __future__ import annotations

from memorymesh.capture.hooks.pre_compact import main

if __name__ == "__main__":
    raise SystemExit(main())
