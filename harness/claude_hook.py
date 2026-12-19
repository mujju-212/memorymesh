"""Claude Code SessionStart hook (`python -m memorymesh.harness.claude_hook session-start`).

Never breaks a session: any failure -> log + empty output + exit 0."""
from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path

from memorymesh.context import build_context
from memorymesh.harness.ops import ensure_ready

LOG_CAP = 200_000


def _log(msg: str) -> None:
    try:
        p = Path(
            os.environ.get("MEMORYMESH_HOOK_LOG")
            or Path.home() / ".memorymesh-hook.log"
        )
        if p.is_file() and p.stat().st_size > LOG_CAP:
            p.write_text(p.read_text("utf-8", errors="replace")[-50_000:], "utf-8")
        with p.open("a", encoding="utf-8") as fh:
            fh.write(msg.rstrip() + "\n")
    except OSError:
        pass


def _read_payload() -> dict:
    if sys.stdin is None or sys.stdin.isatty():
        return {}
    try:
        data = json.loads(sys.stdin.read() or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def session_start(
    payload: dict,
    *,
    bootstrap: bool = False,
    budget: int = 1500,
    do_update: bool = True,
    ensure=None,
    build=None,
) -> str | None:
    ensure, build = ensure or ensure_ready, build or build_context
    cwd = payload.get("cwd") or os.getcwd()
    source = payload.get("source") or "startup"
    ready = ensure(
        cwd, bootstrap=bootstrap, do_update=do_update and source != "compact"
    )
    for n in ready.notes:
        _log(f"[{cwd}] {n}")
    if ready.loc is None:
        return None
    try:
        from memorymesh.sync.auto import auto_sync

        sync_res = auto_sync(
            ready.loc.db_path,
            direction="pull",
            agent_id=os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@local"),
            ws_mm_dir=ready.loc.ws.mm_dir,
        )
        if sync_res.get("status") == "error":
            _log(f"[{cwd}] auto_sync pull failed: {sync_res.get('error')}")
    except Exception:
        pass
    text = build(ready.loc, budget_tokens=budget).text
    if ready.notes:
        text += (
            "\n_MemoryMesh notes: " + "; ".join(n[:140] for n in ready.notes[:2]) + "_"
        )
    return text


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="memorymesh.harness.claude_hook")
    ap.add_argument("event", choices=["session-start"])
    ap.add_argument("--budget", type=int, default=1500)
    ap.add_argument(
        "--bootstrap",
        action="store_true",
        help="create workspace/project + scan when none exists (for user-level hooks)",
    )
    ap.add_argument("--no-update", action="store_true")
    ap.add_argument(
        "--plain", action="store_true", help="print plain text instead of JSON"
    )
    args = ap.parse_args(argv)
    try:
        text = session_start(
            _read_payload(),
            bootstrap=args.bootstrap,
            budget=args.budget,
            do_update=not args.no_update,
        )
    except Exception:
        _log(traceback.format_exc())
        return 0
    if not text:
        return 0
    if args.plain:
        sys.stdout.buffer.write(text.encode("utf-8"))
    else:
        json.dump(
            {
                "hookSpecificOutput": {
                    "hookEventName": "SessionStart",
                    "additionalContext": text,
                }
            },
            sys.stdout,
        )
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
