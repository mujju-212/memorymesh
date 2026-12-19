"""Phase 5 CLI commands: `graph`, `verify`, and `search`."""
from __future__ import annotations

import argparse
import dataclasses
import json
from pathlib import Path

from memorymesh.cli_workspace import _guard, _resolve_project_id
from memorymesh.codegraph.store import CodeGraphStore
from memorymesh.core.engine import MemoryMesh
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.verify import verify_project
from memorymesh.search.hybrid import VectorIndex, hybrid_search
from memorymesh.workspace import (
    DEFAULT_IGNORE,
    load_project,
    require_workspace,
    resolve_runtime_db_path,
    resolve_project_path,
)


def _resolve_ws_db(args: argparse.Namespace):
    ws = require_workspace()
    db = resolve_runtime_db_path(getattr(args, "db", None), ws)
    reg = ProjectRegistry(db)
    return ws, db, reg


def _resolve_ctx(args: argparse.Namespace, *, require_project: bool = True):
    ws, db, reg = _resolve_ws_db(args)
    pid = _resolve_project_id(args, ws, reg)
    if pid is None:
        entries = reg.list_projects()
        if len(entries) == 1:
            pid = entries[0].project_id
    if pid is None:
        if require_project:
            raise ValueError("not inside a registered project; pass --project or cd into one")
        return ws, db, reg, None, None, None
    entry = reg.get(pid)
    root = resolve_project_path(ws, entry.rel_path)
    return ws, db, reg, pid, root, entry


@_guard
def cmd_graph_build(args: argparse.Namespace) -> int:
    ws, db, _, pid, root, _ = _resolve_ctx(args)
    proj = load_project(root, ws.root)
    ignore = proj.ignore if proj is not None else DEFAULT_IGNORE
    cg = CodeGraphStore(db)
    stats = cg.build_project(pid, root, ignore, full_rebuild=args.rebuild)
    mm = MemoryMesh(db_path=db)
    try:
        linked = cg.link_claims(pid, mm.store.list_facts())
    finally:
        mm.close()
    stats["linked_claims"] = linked
    print(json.dumps(stats, indent=2))
    return 0


@_guard
def cmd_graph_impact(args: argparse.Namespace) -> int:
    _, db, _, pid, _, _ = _resolve_ctx(args)
    cg = CodeGraphStore(db)
    mm = MemoryMesh(db_path=db)
    try:
        facts_by_id = {f["fact_id"]: f for f in mm.store.list_facts()}
    finally:
        mm.close()
    rep = cg.impact(pid, args.file, facts_by_id=facts_by_id)
    print(json.dumps(dataclasses.asdict(rep), indent=2, default=str))
    return 0


@_guard
def cmd_graph_explain(args: argparse.Namespace) -> int:
    _, db, _, pid, _, _ = _resolve_ctx(args)
    print(json.dumps(CodeGraphStore(db).explain_module(pid, args.file), indent=2))
    return 0


@_guard
def cmd_graph_export(args: argparse.Namespace) -> int:
    _, db, _, pid, _, _ = _resolve_ctx(args)
    out = CodeGraphStore(db).export(pid, fmt=args.format)
    if args.out:
        Path(args.out).write_text(out, encoding="utf-8")
        print(f"Exported {args.format} code graph to {args.out}")
    else:
        print(out)
    return 0


@_guard
def cmd_verify(args: argparse.Namespace) -> int:
    ws, db, _, pid, root, entry = _resolve_ctx(args)
    proj = load_project(root, ws.root)
    ignore = proj.ignore if proj is not None else DEFAULT_IGNORE
    mm = MemoryMesh(db_path=db)
    try:
        rep = verify_project(root, pid, mm, ignore=ignore, last_commit=entry.last_commit)
    finally:
        mm.close()
    if args.json:
        print(json.dumps(rep.as_dict(), indent=2))
    else:
        status = "OK" if rep.ok else "ISSUES FOUND"
        print(
            f"verify [{pid}]: {status} "
            f"(drifts={len(rep.drifts)}, injections={len(rep.injections)}, disputes={rep.open_disputes})"
        )
        for d in rep.drifts[:25]:
            print(f"  [{d.kind}] {d.subject}.{d.predicate}: memory={d.memory_value!r} vs file={d.file_value!r}")
        for hit in rep.injections[:10]:
            print(f"  [INJECTION:{hit.rule}] {hit.path}:{hit.line} -> {hit.snippet}")
    return 0 if rep.ok else 1


@_guard
def cmd_search_index(args: argparse.Namespace) -> int:
    _, db, _ = _resolve_ws_db(args)
    mm = MemoryMesh(db_path=db)
    try:
        stats = VectorIndex(db).sync_from_facts(mm.store.list_facts())
    finally:
        mm.close()
    print(json.dumps(stats, indent=2))
    return 0


@_guard
def cmd_search_query(args: argparse.Namespace) -> int:
    ws, db, _, pid, _, _ = _resolve_ctx(args, require_project=(args.scope == "project"))
    mm = MemoryMesh(db_path=db)
    try:
        vi = VectorIndex(db)
        vi.sync_from_facts(mm.store.list_facts())
        hits = hybrid_search(mm, vi, args.query, limit=args.limit, scope_filter=(ws.workspace_id, pid, args.scope))
    finally:
        mm.close()
    print(json.dumps(hits, indent=2, default=str))
    return 0


def register_phase5_commands(sub) -> None:
    def _add_proj(p: argparse.ArgumentParser) -> argparse.ArgumentParser:
        p.add_argument("--db", default=argparse.SUPPRESS, help="SQLite DB path (default: workspace DB)")
        p.add_argument("--project", dest="mm_project", default=None)
        return p

    g = sub.add_parser("graph", help="Python AST code graph and impact analysis")
    gs = g.add_subparsers(dest="graph_cmd", required=True)

    gb = _add_proj(gs.add_parser("build", help="Build or rebuild the code graph"))
    gb.add_argument("--rebuild", action="store_true")
    gb.set_defaults(func=cmd_graph_build)

    gi = _add_proj(gs.add_parser("impact", help="Show reverse importers, tests, and linked facts for a file"))
    gi.add_argument("file", help="Relative path to Python file")
    gi.set_defaults(func=cmd_graph_impact)

    ge = _add_proj(gs.add_parser("explain", help="Explain a module's definitions and imports"))
    ge.add_argument("file", help="Relative path to Python file")
    ge.set_defaults(func=cmd_graph_explain)

    gx = _add_proj(gs.add_parser("export", help="Export code graph as json, mermaid, or graphml"))
    gx.add_argument("--format", default="mermaid", choices=["json", "mermaid", "graphml"])
    gx.add_argument("--out", default=None)
    gx.set_defaults(func=cmd_graph_export)

    v = _add_proj(sub.add_parser("verify", help="Check memory against live files for drift and prompt injection"))
    v.add_argument("--json", action="store_true")
    v.set_defaults(func=cmd_verify)

    s = sub.add_parser("search", help="Hybrid FTS5 + vector search index")
    ss = s.add_subparsers(dest="search_cmd", required=True)
    _add_proj(ss.add_parser("index", help="Build or refresh the vector index")).set_defaults(func=cmd_search_index)
    sq = _add_proj(ss.add_parser("query", help="Run hybrid search"))
    sq.add_argument("query")
    sq.add_argument("--limit", type=int, default=15)
    sq.add_argument("--scope", default="project", choices=["project", "workspace", "all"])
    sq.set_defaults(func=cmd_search_query)
