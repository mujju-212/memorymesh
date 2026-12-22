"""`setup` and `context` CLI commands (Phase 4)."""
from __future__ import annotations

import inspect
import json
import sys

from memorymesh.cli_workspace import add_scope_arguments
from memorymesh.context import build_context
from memorymesh.harness.setup import install_global_skill, render_rules, setup_harness
from memorymesh.locate import LocateError, locate
from memorymesh.scope_sql import SCOPES


def _err(msg: str) -> int:
    print(f"error: {msg}", file=sys.stderr)
    return 2


def _shape(v, depth: int = 0) -> str:
    if depth > 2:
        return type(v).__name__
    if isinstance(v, dict):
        return (
            "dict{"
            + ", ".join(f"{k}: {_shape(x, depth + 1)}" for k, x in list(v.items())[:12])
            + "}"
        )
    if isinstance(v, (list, tuple)):
        return f"{type(v).__name__}[{len(v)}]" + (
            f" of {_shape(v[0], depth + 1)}" if v else ""
        )
    if isinstance(v, str):
        return f"str({len(v)})"
    return type(v).__name__ + (
        "{" + ", ".join(list(vars(v))[:12]) + "}" if hasattr(v, "__dict__") else ""
    )


def _probe(loc) -> int:
    from memorymesh.context import reader
    from memorymesh.scan.emit import open_engine

    mesh = open_engine(loc.db_path)
    reg = loc.registry()
    try:
        for obj, names in (
            (mesh, ("recall", "brief", "list_disputes", "remember", "add_episode")),
            (reg, ("get_findings", "list_pending", "list_files")),
        ):
            for n in names:
                try:
                    print(f"{type(obj).__name__}.{n}{inspect.signature(getattr(obj, n))}")
                except Exception as e:
                    print(f"{type(obj).__name__}.{n}: {e}")
        sf = (loc.ws.workspace_id, loc.project_id, "project")
        for label, fn in (
            ("recall('test')", lambda: reader.recall(mesh, "test", 5, sf)),
            ("list_disputes()", lambda: mesh.list_disputes()),
            ("brief()", lambda: reader.brief_raw(mesh, sf)),
        ):
            try:
                print(f"{label} -> {_shape(fn())}")
            except Exception as e:
                print(f"{label} -> ERROR {type(e).__name__}: {e}")
    finally:
        mesh.close()
    return 0


def cmd_context(args) -> int:
    scope = getattr(args, "mm_scope", None) or "project"
    if scope not in SCOPES:
        return _err(f"--scope must be one of {SCOPES}")
    try:
        loc = locate(project_id=getattr(args, "mm_project", None))
    except LocateError as e:
        return _err(str(e))
    if args.probe:
        return _probe(loc)
    res = build_context(
        loc, query=args.query, budget_tokens=args.budget, scope=scope
    )
    if args.json:
        print(json.dumps(res.as_dict(), indent=2, default=str))
    else:
        print(res.text)
        print(
            f"\n[{res.tokens}/{res.budget} tokens; included={res.included}; omitted={res.omitted}]",
            file=sys.stderr,
        )
    return 0


def cmd_setup(args) -> int:
    from memorymesh.harness.setup import resolve_harness

    harness = resolve_harness(args.harness)
    if getattr(args, "global_skill", False):
        code, lines = install_global_skill(
            harness,
            portable=args.portable,
            dry_run=args.dry_run,
            overwrite=args.force_config,
            capture_hooks=not getattr(args, "no_capture_hooks", False),
            full_tools=getattr(args, "full_tools", False),
            disable_native_memory=getattr(args, "disable_native_memory", False),
        )
        print("\n".join(lines))
        return code
    if args.generic_rules:
        print(render_rules(None))
        return 0
    code, lines = setup_harness(
        harness,
        args.root or ".",
        portable=args.portable,
        dry_run=args.dry_run,
        git_hooks=not args.no_git_hooks,
        overwrite=args.force_config,
        rules_path=args.rules_path,
        capture_hooks=not getattr(args, "no_capture_hooks", False),
        full_tools=getattr(args, "full_tools", False),
    )
    print("\n".join(lines))
    return code


def register_harness_commands(sub) -> None:
    s = sub.add_parser(
        "setup",
        help="wire this project into a harness (Claude Code / Cursor / Codex / Gemini CLI / Windsurf / Antigravity / VS Code / OpenCode / Zed / Cline)",
    )
    s.add_argument(
        "harness",
        choices=[
            "claude-code",
            "antigravity",
            "cursor",
            "codex",
            "gemini-cli",
            "windsurf",
            "vscode",
            "copilot",
            "opencode",
            "zed",
            "cline",
            "roo",
        ],
    )
    s.add_argument("--root", default=None, help="project root (default: cwd)")
    s.add_argument("--global", dest="global_skill", action="store_true", help="install the cross-project global MemoryMesh SKILL.md for this harness")
    s.add_argument(
        "--portable",
        action="store_true",
        help="write bare 'python' instead of this interpreter",
    )
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--no-git-hooks", action="store_true")
    s.add_argument(
        "--force-config",
        action="store_true",
        help="replace differing existing entries",
    )
    s.add_argument("--rules-path", default=None)
    s.add_argument(
        "--generic-rules",
        action="store_true",
        help="print a path-agnostic rules text (for global/user-level rules)",
    )
    s.add_argument(
        "--full-tools",
        action="store_true",
        help="expose all 26 MCP tools instead of the default 13-tool core profile",
    )
    s.add_argument(
        "--no-capture-hooks",
        action="store_true",
        help="skip wiring Claude Code PreCompact and Stop auto-capture hooks",
    )
    s.add_argument(
        "--disable-native-memory",
        action="store_true",
        help="for Codex global setup, set memories.disable_on_external_context = true in config.toml",
    )
    s.set_defaults(func=cmd_setup)

    c = sub.add_parser(
        "context", help="preview what an agent would receive from get_context"
    )
    add_scope_arguments(c)
    c.add_argument("--query", default=None)
    c.add_argument("--budget", type=int, default=1500)
    c.add_argument("--json", action="store_true")
    c.add_argument(
        "--probe",
        action="store_true",
        help="print real engine/registry signatures and shapes",
    )
    c.set_defaults(func=cmd_context)
