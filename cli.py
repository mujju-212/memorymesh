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

from memorymesh.cli_cloud import register_cloud_commands
from memorymesh.cli_doctor import register_doctor_command
from memorymesh.cli_prune import register_prune_command
from memorymesh.cli_harness import register_harness_commands
from memorymesh.cli_init import register_init_command
from memorymesh.cli_phase5 import register_phase5_commands
from memorymesh.cli_update import register_update_commands
from memorymesh.capture.pr_ingest import register_ingest_pr_command
from memorymesh.cli_verify_diff import register_verify_diff_command
from memorymesh.context.wiki_export import register_export_wiki_command
from memorymesh.cli_workspace import (
    add_level_argument,
    add_scope_arguments,
    qualify_for_cli,
    register_workspace_commands,
    scope_context_from_args,
)
from memorymesh.core.engine import MemoryMesh
from memorymesh.workspace import WorkspaceError, find_workspace, resolve_runtime_db_path


def _db(args: argparse.Namespace) -> str:
    return resolve_runtime_db_path(getattr(args, "db", None), find_workspace())


def _agent(args: argparse.Namespace) -> str:
    return getattr(args, "agent_id", None) or os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@laptop")


def _admin_agent(args: argparse.Namespace) -> str:
    """Default local CLI admin operations (forget/retract/resolve) to admin@local unless explicitly overridden."""
    return getattr(args, "agent_id", None) or os.environ.get("MEMORYMESH_AGENT_ID") or "admin@local"


def cmd_brief(args: argparse.Namespace) -> int:
    from memorymesh.capture.hooks.brief import run_brief

    try:
        ctx = scope_context_from_args(args)
    except WorkspaceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(
        run_brief(
            db=_db(args),
            subjects=args.subjects,
            env=args.env,
            max_tokens=args.max_tokens,
            agent_id=_agent(args),
            refresh_codebase=args.refresh_codebase,
            scope_ctx=ctx,
        )
    )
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
    try:
        app, _mm = create_hub_app(
            db_path=_db(args),
            agent_tokens=tokens or None,
            insecure_dev=args.insecure_dev,
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    from memorymesh.sync.client import SyncClient

    token = args.token or os.environ.get("MEMORYMESH_HUB_TOKEN")
    mm = MemoryMesh(db_path=_db(args))
    client = SyncClient(mm, hub_url=args.hub, agent_id=_agent(args), token=token)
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
    import uvicorn

    from memorymesh.sync.hub import create_hub_app

    app, _mm = create_hub_app(
        db_path=_db(args),
        insecure_dev=True,
        include_web_ui=True,
    )
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def cmd_recall(args: argparse.Namespace) -> int:
    try:
        ctx = scope_context_from_args(args)
    except WorkspaceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.recall(
            subject=args.subject,
            predicate=args.predicate,
            intent=args.intent,
            as_of=args.as_of,
            known_at=args.known_at,
            log_recall=not args.no_log,
            scope_ctx=ctx,
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_remember(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        subject = qualify_for_cli(
            args,
            args.subject,
            canonicalize=lambda s: mm._entity_resolver.resolve(s).entity_id,
        )
        res = mm.remember(
            subject=subject,
            predicate=args.predicate,
            value=args.value,
            quote=args.quote,
            source_id=args.source_id,
            agent_id=_agent(args),
            context=json.loads(args.context) if args.context else None,
            valid_from=args.valid_from,
        )
    except WorkspaceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_history(args: argparse.Namespace) -> int:
    try:
        ctx = scope_context_from_args(args)
    except WorkspaceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    mm = MemoryMesh(db_path=_db(args))
    try:
        print(json.dumps(mm.history(args.subject, args.predicate, scope_ctx=ctx), indent=2, default=str))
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


def cmd_resolve(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.resolve_dispute(
            winner_claim_id=args.winner,
            loser_claim_ids=args.losers,
            reason=args.reason,
            resolver_agent_id=_admin_agent(args),
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_retract(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.retract_episode(
            episode_id=args.episode_id,
            reason=args.reason,
            retracted_by=_admin_agent(args),
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_retract_claim(args: argparse.Namespace) -> int:
    db_path = _db(args)
    mm = MemoryMesh(db_path=db_path)
    try:
        res = mm.retract_claim(
            args.claim_id,
            reason=args.reason,
            retracted_by=_admin_agent(args),
        )
        if db_path and str(db_path) != ":memory:":
            try:
                p = Path(db_path)
                if p.parent.name == ".memorymesh":
                    from memorymesh.context.summary import write_summary_file

                    write_summary_file(mm, p.parent.parent, create_dir=False)
            except Exception:
                pass
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_forget(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.forget_episode(
            episode_id=args.episode_id,
            reason=args.reason,
            redacted_by=_admin_agent(args),
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.diff(from_time=args.from_time, to_time=args.to_time, subject=args.subject)
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    if args.format == "wiki-md":
        try:
            out_dir = Path(args.out or "./memorymesh_wiki")
            out_dir.mkdir(parents=True, exist_ok=True)
            facts = mm.store.list_facts()
            by_ent: dict[str, list[dict]] = {}
            for f in facts:
                by_ent.setdefault(str(f["entity_id"]), []).append(f)
            index_lines = ["# MemoryMesh Knowledge Wiki\n", f"Exported {len(by_ent)} entity pages.\n"]
            for ent, flist in sorted(by_ent.items()):
                safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in ent).strip("_") or "entity"
                index_lines.append(f"- [[{safe_name}|{ent}]] ({len(flist)} beliefs)")
                lines = [f"# {ent}\n"]
                for sec_title, st_name in [("Open Conflicts", "DISPUTED"), ("Active Verified Beliefs", "ACTIVE"), ("Historical / Superseded", "HISTORICAL")]:
                    subset = [f for f in flist if f["status"] == st_name]
                    if subset:
                        lines.append(f"## {sec_title}")
                        for item in subset:
                            lines.append(f"- **{item['predicate']}**: `{item['value']}` ({item['status']})")
                        lines.append("")
                (out_dir / f"{safe_name}.md").write_text("\n".join(lines), encoding="utf-8")
            (out_dir / "INDEX.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
            print(f"Exported {len(by_ent)} Obsidian/Markdown wiki pages to {out_dir}")
            return 0
        finally:
            mm.close()
    try:
        out = mm.export_graph(
            fmt=args.format,
            subject=args.subject,
            as_of=args.as_of,
            include_historical=args.include_historical,
            layer=args.layer,
            title=args.title,
        )
    finally:
        mm.close()
    if args.out:
        Path(args.out).write_text(out, encoding="utf-8")
        print(f"Exported {args.format} graph to {args.out}")
    else:
        print(out)
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.ask(args.question, agent_id=_agent(args))
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_review_queue(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        print(json.dumps(mm.store.list_review_queue(), indent=2, default=str))
    finally:
        mm.close()
    return 0


def cmd_promote_predicate(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.promote_predicate(
            name=args.name,
            cardinality=args.cardinality,
            value_type=args.value_type,
            aliases=args.alias or [],
            half_life_days=args.half_life_days,
            admin_agent_id=_admin_agent(args),
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_register_alias(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.register_alias(
            canonical_entity=args.entity,
            alias=args.alias,
            entity_type=args.entity_type,
            admin_agent_id=_admin_agent(args),
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_init_codebase(args: argparse.Namespace) -> int:
    from memorymesh.codebase.indexer import CodebaseIndexer

    mm = MemoryMesh(db_path=_db(args))
    try:
        indexer = CodebaseIndexer(
            mm,
            include_docs=not args.no_docs,
            exclude=args.exclude,
            use_default_excludes=not args.no_default_excludes,
        )
        res = indexer.init_or_update(
            args.path,
            update_only=args.update,
            subpaths=args.subpath,
            git_history=args.git_history,
        ).to_dict()
        print(json.dumps(res, indent=2, default=str))
        if args.watch:
            def _on_update(rep: Any) -> None:
                print(json.dumps(rep.to_dict(), default=str), flush=True)

            try:
                indexer.watch(args.path, interval_s=args.interval, on_update=_on_update)
            except KeyboardInterrupt:
                pass
    finally:
        mm.close()
    return 0


def cmd_graph_stats(args: argparse.Namespace) -> int:
    mm = MemoryMesh(db_path=_db(args))
    try:
        res = mm.analyze_graph(
            as_of=args.as_of,
            layer=args.layer,
            include_historical=args.include_historical,
            subject=args.subject,
            hops=args.hops,
            top_k=args.top_k,
        )
    finally:
        mm.close()
    print(json.dumps(res, indent=2, default=str))
    return 0


def cmd_install_hooks(args: argparse.Namespace) -> int:
    repo = Path(args.repo).resolve()
    hooks_dir = repo / ".git" / "hooks"
    if not hooks_dir.is_dir():
        print(f"error: git hooks directory not found at {hooks_dir}", file=sys.stderr)
        return 2
    hook_path = hooks_dir / "post-commit"
    marker = "# MemoryMesh codebase post-commit hook"
    db_resolved = Path(_db(args)).resolve()
    snippet = (
        f"\n{marker}\n"
        f'"{sys.executable}" -m memorymesh.cli --db "{db_resolved}" index "{repo}" --update >/dev/null 2>&1 || true\n'
    )
    if hook_path.exists():
        existing = hook_path.read_text(encoding="utf-8", errors="replace")
        if marker in existing:
            print(json.dumps({"status": "already_installed", "hook_path": str(hook_path)}, indent=2))
            return 0
        hook_path.write_text(existing.rstrip() + "\n" + snippet, encoding="utf-8")
    else:
        hook_path.write_text("#!/bin/sh\n" + snippet, encoding="utf-8")
    try:
        hook_path.chmod(hook_path.stat().st_mode | 0o111)
    except OSError:
        pass
    print(json.dumps({"status": "installed", "hook_path": str(hook_path)}, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="memorymesh", description="MemoryMesh conflict-aware long-term memory CLI")
    parser.add_argument("--db", default=None, help="SQLite DB path (default: $MEMORYMESH_DB or memorymesh.db)")
    parser.add_argument("--agent-id", default=None, help="Agent ID (default: $MEMORYMESH_AGENT_ID or claude-code@laptop)")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_db(p: argparse.ArgumentParser) -> None:
        p.add_argument("--db", default=argparse.SUPPRESS, help="SQLite DB path (default: $MEMORYMESH_DB or memorymesh.db)")
        p.add_argument("--agent-id", default=argparse.SUPPRESS, help="Agent ID (default: $MEMORYMESH_AGENT_ID or claude-code@laptop)")

    p = sub.add_parser("brief", help="Print session-start briefing (PRD §9.3)")
    add_db(p)
    p.add_argument("--subjects", nargs="+", default=None)
    p.add_argument("--env", default=None, help="Optional env context filter")
    p.add_argument("--max-tokens", type=int, default=800)
    p.add_argument("--refresh-codebase", default=None, help="Incremental repo refresh path before printing brief")
    add_scope_arguments(p)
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
    p.add_argument("--insecure-dev", action="store_true", help="Allow unauthenticated hub requests for local dev")
    p.set_defaults(func=cmd_hub)

    p = sub.add_parser("sync", help="Push/pull against a sync hub (set-union)")
    add_db(p)
    p.add_argument("--hub", required=True, help="Hub base URL")
    p.add_argument("--token", default=None, help="Bearer token for the hub (or $MEMORYMESH_HUB_TOKEN)")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("demo-seed", help="Seed the demo scenarios (1-9)")
    add_db(p)
    p.add_argument("--resolve-dispute", action="store_true")
    p.set_defaults(func=cmd_demo_seed)

    p = sub.add_parser("ui", aliases=["serve"], help="Launch the local MemoryMesh web interface & API server")
    add_db(p)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    p.set_defaults(func=cmd_ui)

    p = sub.add_parser("recall", help="Recall current/as-of beliefs")
    add_db(p)
    p.add_argument("--subject", default=None)
    p.add_argument("--predicate", default=None)
    p.add_argument("--intent", default="current", choices=["current", "as_of", "history", "disputes", "impact"])
    p.add_argument("--as-of", default=None)
    p.add_argument("--known-at", default=None)
    p.add_argument("--no-log", action="store_true", help="Do not write a recall_log entry (echo detection)")
    p.add_argument("--json", action="store_true", help="JSON output (default; accepted for compatibility)")
    add_scope_arguments(p)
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
    add_level_argument(p)
    p.set_defaults(func=cmd_remember)

    p = sub.add_parser("history", help="Bi-temporal history for a subject")
    add_db(p)
    p.add_argument("--subject", required=True)
    p.add_argument("--predicate", default=None)
    add_scope_arguments(p)
    p.set_defaults(func=cmd_history)

    p = sub.add_parser("explain", help="Explain a fact: evidence, edges, decisions, episode")
    add_db(p)
    p.add_argument("--fact-id", required=True)
    p.set_defaults(func=cmd_explain)

    p = sub.add_parser("list-disputes", aliases=["disputes"], help="List open disputes and the review queue")
    add_db(p)
    p.set_defaults(func=cmd_list_disputes)

    p = sub.add_parser("resolve", help="Admin-only: resolve an open dispute")
    add_db(p)
    p.add_argument("--winner", required=True, help="Winning claim_id")
    p.add_argument("--losers", nargs="+", required=True, help="Losing claim_ids")
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_resolve)

    p = sub.add_parser("retract", help="Admin-only: retract an episode and replay")
    add_db(p)
    p.add_argument("--episode-id", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_retract)

    p = sub.add_parser("retract-claim", help="Admin-only: retract a single claim by claim_id")
    add_db(p)
    p.add_argument("--claim-id", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_retract_claim)

    p = sub.add_parser("forget", help="Admin-only: tombstone/redact an episode")
    add_db(p)
    p.add_argument("--episode-id", required=True)
    p.add_argument("--reason", required=True)
    p.set_defaults(func=cmd_forget)

    p = sub.add_parser("diff", help="Compare belief state between two timestamps")
    add_db(p)
    p.add_argument("--from", dest="from_time", required=True, help="Start ISO timestamp")
    p.add_argument("--to", dest="to_time", required=True, help="End ISO timestamp")
    p.add_argument("--subject", default=None)
    p.set_defaults(func=cmd_diff)

    p_watch = sub.add_parser("watch", help="Watch a project folder and auto-sync memory + code graph on changes")
    add_db(p_watch)
    p_watch.add_argument("--path", default=".", help="project path (default: cwd)")
    p_watch.add_argument("--project", default=None, help="project id")
    p_watch.add_argument("--interval", type=float, default=1.0, help="poll interval in seconds")
    p_watch.add_argument("--once", action="store_true", help="run one watch check cycle and exit")
    p_watch.add_argument("--max-cycles", type=int, default=0, help="optional max poll cycles")
    p_watch.set_defaults(func=cmd_watch)

    p = sub.add_parser("export", help="Export memory graph (json, mermaid, graphml, html)")
    add_db(p)
    p.add_argument("--format", default="json", choices=["json", "mermaid", "graphml", "html", "wiki-md"])
    p.add_argument("--subject", default=None)
    p.add_argument("--as-of", default=None, help="Optional bi-temporal as_of ISO timestamp (HTML export)")
    p.add_argument("--include-historical", action="store_true", help="Include historical facts/edges in HTML export")
    p.add_argument("--layer", default="all", choices=["all", "code", "doc", "config", "chat", "external"])
    p.add_argument("--title", default="MemoryMesh Unified Knowledge Graph")
    p.add_argument("--out", default=None, help="Optional output file path")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("ask", help="Ask a natural-language question against memory")
    add_db(p)
    p.add_argument("question", help="Plain-English question")
    p.add_argument("--json", action="store_true", help="JSON output (default; accepted for compatibility)")
    p.set_defaults(func=cmd_ask)

    p = sub.add_parser("impact", help="Show reverse importers, tests, and linked facts for a file")
    add_db(p)
    p.add_argument("file", help="Relative path to Python file")
    p.add_argument("--project", dest="mm_project", default=None)
    p.set_defaults(func=_cmd_top_impact)

    p = sub.add_parser("mcp", help="Run the MemoryMesh MCP server (stdio/http)")
    add_db(p)
    p.add_argument("--profile", default=None, choices=["core", "full"], help="MCP tool profile (core or full)")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("review-queue", help="List items pending schema/entity review")
    add_db(p)
    p.set_defaults(func=cmd_review_queue)

    p = sub.add_parser("promote-predicate", help="Admin-only: promote an unmapped predicate")
    add_db(p)
    p.add_argument("--name", required=True)
    p.add_argument("--cardinality", default="single", choices=["single", "multi"])
    p.add_argument("--type", dest="value_type", default="string", choices=["string", "semver", "int", "quantity", "bool"])
    p.add_argument("--alias", action="append", default=None)
    p.add_argument("--half-life-days", type=float, default=None)
    p.set_defaults(func=cmd_promote_predicate)

    p = sub.add_parser("register-alias", help="Admin-only: bind a new alias to a canonical entity")
    add_db(p)
    p.add_argument("--entity", required=True)
    p.add_argument("--alias", required=True)
    p.add_argument("--entity-type", default="Unknown")
    p.set_defaults(func=cmd_register_alias)

    p = sub.add_parser("init-codebase", aliases=["index"], help="Initialize or incrementally update codebase memory")
    add_db(p)
    p.add_argument("path", nargs="?", default=".", help="Repository path to index")
    p.add_argument("--update", action="store_true", help="Run incremental hash delta update only")
    p.add_argument("--watch", action="store_true", help="Watch repository for edits and re-index continuously")
    p.add_argument("--interval", type=float, default=2.0, help="Watch polling interval in seconds")
    p.add_argument("--git-history", type=int, default=0, help="Replay last N git commits chronologically first")
    p.add_argument("--exclude", action="append", default=None, help="Additional ignore glob pattern (repeatable)")
    p.add_argument("--subpath", action="append", default=None, help="Limit indexing/deletion tracking to subpath")
    p.add_argument("--no-docs", action="store_true", help="Skip Markdown documentation extraction")
    p.add_argument("--no-default-excludes", action="store_true", help="Disable default ignore directories")
    p.set_defaults(func=cmd_init_codebase)

    p = sub.add_parser("graph-stats", aliases=["insights"], help="Inspect communities, god nodes, and code-chat bridges")
    add_db(p)
    p.add_argument("--subject", default=None)
    p.add_argument("--layer", default="all", choices=["all", "code", "doc", "config", "chat", "external"])
    p.add_argument("--as-of", default=None)
    p.add_argument("--include-historical", action="store_true")
    p.add_argument("--hops", type=int, default=2)
    p.add_argument("--top-k", type=int, default=10)
    p.set_defaults(func=cmd_graph_stats)

    p = sub.add_parser("install-hooks", help="Install opt-in git post-commit hook for incremental codebase sync")
    add_db(p)
    p.add_argument("--repo", default=".", help="Git repository root path")
    p.set_defaults(func=cmd_install_hooks)

    register_workspace_commands(sub)
    register_init_command(sub)
    register_update_commands(sub)
    register_harness_commands(sub)
    register_cloud_commands(sub)
    register_phase5_commands(sub)
    register_doctor_command(sub)
    register_prune_command(sub)
    register_verify_diff_command(sub)
    register_ingest_pr_command(sub)
    register_export_wiki_command(sub)

    return parser




def _cmd_top_impact(args: argparse.Namespace) -> int:
    from memorymesh.cli_phase5 import cmd_graph_impact

    return cmd_graph_impact(args)


def cmd_mcp(args: argparse.Namespace) -> int:
    prev_profile = os.environ.get("MEMORYMESH_MCP_PROFILE")
    prev_db = os.environ.get("MEMORYMESH_DB")
    set_profile = bool(getattr(args, "profile", None))
    set_db = bool(getattr(args, "db", None))
    if set_profile:
        os.environ["MEMORYMESH_MCP_PROFILE"] = args.profile
    if set_db:
        os.environ["MEMORYMESH_DB"] = args.db
    try:
        from memorymesh.mcp_server.server import main as mcp_main

        mcp_main()
        return 0
    finally:
        if set_profile:
            if prev_profile is None:
                os.environ.pop("MEMORYMESH_MCP_PROFILE", None)
            else:
                os.environ["MEMORYMESH_MCP_PROFILE"] = prev_profile
        if set_db:
            if prev_db is None:
                os.environ.pop("MEMORYMESH_DB", None)
            else:
                os.environ["MEMORYMESH_DB"] = prev_db


def cmd_watch(args: argparse.Namespace) -> int:
    """Poll a connected project directory and automatically run incremental update + codegraph rebuild on file changes."""
    import time as _time
    from memorymesh.codegraph.store import CodeGraphStore
    from memorymesh.locate import locate
    from memorymesh.registry import ProjectRegistry
    from memorymesh.scan.emit import MemoryMeshGateway
    from memorymesh.scan.update import update_project
    from memorymesh.scan.walker import list_project_files
    from memorymesh.workspace import DEFAULT_IGNORE

    loc = locate(path=args.path or ".", project_id=args.project)
    root = loc.project_dir
    reg = ProjectRegistry(loc.db_path)

    def _snapshot() -> dict[str, float]:
        snap: dict[str, float] = {}
        for rel in list_project_files(root, DEFAULT_IGNORE):
            try:
                snap[rel] = (root / rel).stat().st_mtime
            except OSError:
                pass
        return snap

    prev = _snapshot()
    print(f"Watching '{loc.project_id}' at {root} ({len(prev)} files, interval={args.interval}s)...")
    cycles = 0
    try:
        while True:
            _time.sleep(args.interval)
            cur = _snapshot()
            if cur != prev:
                changed_paths = {p for p in set(cur) | set(prev) if cur.get(p) != prev.get(p)}
                changed = len(changed_paths)
                print(f"[watch] Detected {changed} file change(s) -> syncing memory & code graph...")
                update_project(
                    loc.project_dir,
                    loc.project_id,
                    DEFAULT_IGNORE,
                    gateway_factory=lambda: MemoryMeshGateway(MemoryMesh(db_path=loc.db_path)),
                    registry=reg,
                )
                cg = CodeGraphStore(loc.db_path)
                stats = cg.build_project(loc.project_id, loc.project_dir)
                print(f"[watch] Synced cleanly ({stats.get('nodes', 0)} code nodes, {stats.get('edges', 0)} edges)")
                prev = cur
            cycles += 1
            if args.once or (args.max_cycles and cycles >= args.max_cycles):
                break
    except KeyboardInterrupt:
        print("Stopped memorymesh watch.")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        raw = ["ui"]
    args = build_parser().parse_args(raw)
    try:
        return args.func(args)
    except (PermissionError, ValueError, KeyError, FileNotFoundError, WorkspaceError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
