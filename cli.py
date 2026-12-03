"""Unified `memorymesh` CLI entry point (plan Phase 0).

Thin subcommand wrappers over existing modules so hooks, MCP configs, and
harnesses without MCP all call one stable command. Install with
`pip install -e .` to get the `memorymesh` console script.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from memorymesh.core.engine import MemoryMesh


def _db(args: argparse.Namespace) -> str:
    return getattr(args, "db", None) or os.environ.get("MEMORYMESH_DB", "memorymesh.db")


def _agent(args: argparse.Namespace) -> str:
    return getattr(args, "agent_id", None) or os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@laptop")


def cmd_brief(args: argparse.Namespace) -> int:
    from memorymesh.capture.hooks.brief import run_brief

    print(run_brief(db=_db(args), subjects=args.subjects, env=args.env, max_tokens=args.max_tokens, agent_id=_agent(args)))
    return 0


def cmd_capture(args: argparse.Namespace) -> int:
    from memorymesh.capture.extractor import ingest_transcript

    mm = MemoryMesh(db_path=_db(args))
    try:
        result = ingest_transcript(mm, args.transcript, agent_id=_agent(args))
    finally:
        mm.close()
    summary = {k: v for k, v in result.items() if k != "results"}
    print(json.dumps(summary, indent=2))
    return 0


def cmd_ingest(args: argparse.Namespace) -> int:
    return cmd_capture(args)


def cmd_hub(args: argparse.Namespace) -> int:
    import uvicorn

    from memorymesh.sync.hub import create_hub_app

    tokens: dict[str, str] = {}
    for pair in args.token or []:
        if "=" not in pair:
            print(f"error: --token expects agent_id=secret, got {pair!r}", file=sys.stderr)
            return 2
        agent, secret = pair.split("=", 1)
        tokens[agent] = secret
    app, _mm = create_hub_app(db_path=_db(args), agent_tokens=tokens or None)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    from memorymesh.sync.client import SyncClient

    mm = MemoryMesh(db_path=_db(args))
    client = SyncClient(mm, hub_url=args.hub, agent_id=_agent(args), token=args.token)
    try:
        result = client.sync()
    finally:
        client.close()
        mm.close()
    print(json.dumps(result, indent=2, default=str))
    return 0


def cmd_demo_seed(args: argparse.Namespace) -> int:
    from memorymesh.ui.demo_seed import seed_demo

    mm = MemoryMesh(db_path=_db(args))
    try:
        outcomes = seed_demo(mm, resolve_db_dispute=args.resolve_dispute)
    finally:
        mm.close()
    for i, o in enumerate(outcomes, 1):
        print(f"{i:2d}. {o}")
    return 0


def cmd_ui(args: argparse.Namespace) -> int:
    app_path = Path(__file__).resolve().parent / "ui" / "app.py"
    env = dict(os.environ, MEMORYMESH_DB=_db(args))
    return subprocess.call([sys.executable, "-m", "streamlit", "run", str(app_path)], env=env)


def cmd_recall(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.recall(
            subject=args.subject,
            predicate=args.predicate,
            intent=args.intent,
            as_of=args.as_of,
            known_at=args.known_at,
            log_recall=not args.no_log,
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_remember(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.remember(
            subject=args.subject,
            predicate=args.predicate,
            value=args.value,
            quote=args.quote,
            source_id=args.source_id,
            agent_id=_agent(args),
            context=json.loads(args.context) if args.context else None,
            valid_from=args.valid_from,
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        print(json.dumps(mm.history(args.subject, args.predicate), indent=2, default=str))
    finally:
        mm.close()
    return 0


def cmd_explain(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        print(json.dumps(mm.explain(args.fact_id), indent=2, default=str))
    finally:
        mm.close()
    return 0


def cmd_list_disputes(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        print(json.dumps(mm.list_disputes(), indent=2, default=str))
    finally:
        mm.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="memorymesh", description="MemoryMesh conflict-aware long-term memory CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_db(p: argparse.ArgumentParser) -> None:
        p.add_argument("--db", default=None, help="SQLite DB path (default: $MEMORYMESH_DB or memorymesh.db)")
        p.add_argument("--agent-id", default=None, help="Agent ID (default: $MEMORYMESH_AGENT_ID or claude-code@laptop)")

    p = sub.add_parser("brief", help="Print session-start briefing (PRD §9.3)")
    add_db(p)
    p.add_argument("--subjects", nargs="+", default=["Server A", "db-1", "api-gateway"])
    p.add_argument("--env", default=None, help="Optional env context filter")
    p.add_argument("--max-tokens", type=int, default=800)
    p.set_defaults(func=cmd_brief)

    p = sub.add_parser("capture", help="Capture a session transcript into memory (hook path C)")
    add_db(p)
    p.add_argument("--session", default=None, help="Session ID (informational)")
    p.add_argument("--transcript", required=True, help="Path to JSON/JSONL transcript")
    p.set_defaults(func=cmd_capture)

    p = sub.add_parser("ingest", help="Batch-ingest a JSON/JSONL file (hook path D)")
    add_db(p)
    p.add_argument("--session", default=None)
    p.add_argument("--transcript", required=True, help="Path to JSON/JSONL file")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("hub", help="Run the sync hub (FastAPI + uvicorn)")
    add_db(p)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--token", action="append", default=None, help="agent_id=secret (repeatable)")
    p.set_defaults(func=cmd_hub)

    p = sub.add_parser("sync", help="Push/pull against a sync hub (set-union)")
    add_db(p)
    p.add_argument("--hub", required=True, help="Hub base URL")
    p.add_argument("--token", default=None, help="Bearer token for the hub")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("demo-seed", help="Seed the demo scenarios (1-9)")
    add_db(p)
    p.add_argument("--resolve-dispute", action="store_true")
    p.set_defaults(func=cmd_demo_seed)

    p = sub.add_parser("ui", help="Launch the Streamlit explorer UI")
    add_db(p)
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("recall", help="Recall current/as-of beliefs")
    add_db(p)
    p.add_argument("--subject", default=None)
    p.add_argument("--predicate", default=None)
    p.add_argument("--intent", default="current", choices=["current", "as_of", "history", "disputes", "impact"])
    p.add_argument("--as-of", default=None)
    p.add_argument("--known-at", default=None)
    p.add_argument("--no-log", action="store_true", help="Do not write a recall_log entry (echo detection)")
    p.set_defaults(func=cmd_recall)

    p = sub.add_parser("remember", help="Remember a durable fact (CLI fallback for path A)")
    add_db(p)
    p.add_argument("--subject", required=True)
    p.add_argument("--predicate", required=True)
    p.add_argument("--value", required=True)
    p.add_argument("--quote", required=True, help="Verbatim quote from evidence")
    p.add_argument("--source-id", default="cli-user")
    p.add_argument("--context", default=None, help="Context JSON, e.g. '{\"env\": \"prod\"}'")
    p.add_argument("--valid-from", default=None)
    p.set_defaults(func=cmd_remember)

    p = sub.add_parser("history", help="Bi-temporal history for a subject")
    add_db(p)
    p.add_argument("--subject", required=True)
    p.add_argument("--predicate", default=None)
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("explain", help="Explain a fact: evidence, edges, decisions, episode")
    add_db(p)
    p.add_argument("--fact-id", required=True)
    p.set_defaults(func=cmd_explain)

    p = sub.add_parser("list-disputes", help="List open disputes and the review queue")
    add_db(p)
    p.set_defaults(func=cmd_list_disputes)

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
