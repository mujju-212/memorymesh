"""CLI wiring for `memorymesh init`."""
from __future__ import annotations

import argparse
import functools
import json
import sys
from pathlib import Path
from typing import Any, Callable

from memorymesh.registry import RegistryError
from memorymesh.scan.emit import GatewayMismatch
from memorymesh.scan.enrich import format_enrichment_brief
from memorymesh.scan.init import InitOptions, InitReport, init_project
from memorymesh.scan.predicates import PREDICATES, catalogue_lines
from memorymesh.workspace import WorkspaceError


def _fail(message: str) -> int:
    print(f"error: {message}", file=sys.stderr)
    return 2


def _guard(fn: Callable[[argparse.Namespace], int]) -> Callable[[argparse.Namespace], int]:
    @functools.wraps(fn)
    def wrapper(args: argparse.Namespace) -> int:
        try:
            return fn(args)
        except (WorkspaceError, RegistryError, GatewayMismatch) as exc:
            return _fail(str(exc))

    return wrapper


def _report_to_dict(report: InitReport) -> dict[str, Any]:
    scan = report.scan
    findings: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    if scan is not None:
        for fs in scan.files:
            for f in fs.findings:
                findings.append(
                    {
                        "path": fs.relpath,
                        "scanner": fs.scanner_name,
                        "local": f.local,
                        "predicate": f.predicate,
                        "value": f.value,
                        "line": f.line,
                        "quote": f.quote,
                    }
                )
        for iss in scan.issues:
            issues.append(
                {
                    "path": iss.path,
                    "scanner": iss.scanner,
                    "message": iss.message,
                }
            )
    return {
        "project_id": report.project_id,
        "project_root": str(report.project_root),
        "workspace_id": report.workspace_id,
        "database": report.db_path,
        "dry_run": report.dry_run,
        "already_initialized": report.already_initialized,
        "commit": report.commit,
        "last_scan_at": report.last_scan_at,
        "files_scanned": len(scan.files) if scan else 0,
        "files_considered": scan.files_considered if scan else 0,
        "files_skipped": scan.files_skipped if scan else 0,
        "finding_count": scan.finding_count if scan else 0,
        "claims_written": report.claims_written,
        "duplicates": report.duplicates,
        "commits_replayed": report.commits_replayed,
        "historical_transitions": report.historical_transitions,
        "docs": list(report.docs),
        "findings": findings,
        "issues": issues,
        "codebase_summary": report.codebase_summary,
    }


@_guard
def cmd_init(args: argparse.Namespace) -> int:
    if getattr(args, "list_predicates", False):
        if getattr(args, "json", False):
            data = [
                {"name": name, "cardinality": card, "meaning": meaning}
                for name, (card, meaning) in sorted(PREDICATES.items())
            ]
            print(json.dumps(data, indent=2))
        else:
            for line in catalogue_lines():
                print(line)
        return 0

    opts = InitOptions(
        path=Path(getattr(args, "path", ".")),
        project_id=getattr(args, "id", None),
        name=getattr(args, "name", None),
        db_path=getattr(args, "db", None),
        force=bool(getattr(args, "force", False)),
        dry_run=bool(getattr(args, "dry_run", False)),
        max_files=getattr(args, "max_files", None),
        git_history=int(getattr(args, "git_history", 30)),
        include_codebase=bool(getattr(args, "include_codebase", False)),
    )
    report = init_project(opts)
    scan = report.scan
    brief_lines: list[str] | None = None
    if not report.already_initialized and (
        not getattr(args, "no_brief", False) or getattr(args, "brief_file", None)
    ):
        brief_lines = format_enrichment_brief(
            report.project_id,
            report.docs,
            finding_count=scan.finding_count if scan else 0,
        )
        if getattr(args, "brief_file", None) and not report.dry_run:
            bp = Path(args.brief_file)
            bp.parent.mkdir(parents=True, exist_ok=True)
            bp.write_text("\n".join(brief_lines) + "\n", encoding="utf-8")

    if getattr(args, "json", False):
        print(json.dumps(_report_to_dict(report), indent=2))
        return 0

    if report.already_initialized:
        print(
            f"project '{report.project_id}' already initialized "
            f"(last scan: {report.last_scan_at}); pass --force to rescan"
        )
        return 0
    mode = "[dry-run] " if report.dry_run else ""
    print(f"{mode}initialized project '{report.project_id}' at {report.project_root}")
    if report.db_path:
        print(f"database  : {report.db_path}")
    if scan is not None:
        print(
            f"scanned   : {len(scan.files)} file(s), {scan.finding_count} finding(s)"
            + (
                f", {report.claims_written} claim(s) stored ({report.duplicates} duplicate)"
                if not report.dry_run
                else ""
            )
        )
        if report.dry_run:
            for fs in scan.files:
                for f in fs.findings:
                    loc = f"{fs.relpath}:{f.line}" if f.line else fs.relpath
                    subj = f.local or "<project>"
                    print(f"  {loc:<36} {subj} {f.predicate}={f.value}")
        for iss in scan.issues:
            print(f"note: {iss.path} ({iss.scanner}): {iss.message}", file=sys.stderr)

    if not getattr(args, "no_brief", False) and brief_lines is not None:
        print()
        for line in brief_lines:
            print(line)
    return 0


def register_init_command(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "init",
        aliases=["scan"],
        help="Deterministically scan a project and populate MemoryMesh facts",
    )
    p.add_argument("path", nargs="?", default=".", help="Project root path (default: '.')")
    p.add_argument("--db", default=argparse.SUPPRESS, help="Database path (default: workspace DB)")
    p.add_argument("--id", default=None, help="Explicit project ID")
    p.add_argument("--name", default=None, help="Project display name")
    p.add_argument("--force", action="store_true", help="Rescan even if already scanned")
    p.add_argument("--dry-run", action="store_true", help="Scan and print findings without writing")
    p.add_argument("--no-brief", action="store_true", help="Omit the agent enrichment brief")
    p.add_argument(
        "--list-predicates",
        action="store_true",
        help="Show deterministic scanner predicates and exit",
    )
    p.add_argument("--max-files", type=int, default=None, help="Maximum matched files to scan")
    p.add_argument(
        "--git-history",
        type=int,
        default=30,
        help="Replay up to N recent manifest-changing git commits chronologically (0 to disable)",
    )
    p.add_argument(
        "--brief-file",
        default=None,
        help="Write the agent enrichment brief markdown to this path",
    )
    p.add_argument("--include-codebase", action="store_true", help="Also run AST symbol & markdown codebase indexing")
    p.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    p.set_defaults(func=cmd_init)
