"""Multi-page Markdown repo wiki exporter (`memorymesh export-wiki`)."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

from memorymesh.context.summary import _CODEBASE_PREDICATES, _STACK_PREDICATES, _in_project_scope
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.retrieval import is_fact_expired
from memorymesh.workspace import find_workspace, resolve_runtime_db_path

_INVARIANT_PREDICATES = frozenset(
    {
        "invariant",
        "constraint",
        "convention",
        "deprecation",
        "deprecated",
        "rejected_approach",
        "rule",
        "policy",
    }
)
_DEP_PREDICATES = frozenset(
    {
        "dependency",
        "package_dependency",
        "depends_on",
        "manifest_dependency",
        "imports_module",
    }
)


def _clean_pred(predicate: Any) -> str:
    return re.sub(r"^unmapped:", "", str(predicate or "")).strip().lower()


def _one_line(text: Any) -> str:
    return " ".join(str(text if text is not None else "").split())


def _md_cell(text: Any) -> str:
    return _one_line(text).replace("|", "\\|")


def _is_invariant_fact(fact: dict[str, Any]) -> bool:
    pred = _clean_pred(fact.get("predicate"))
    if pred in _INVARIANT_PREDICATES:
        return True
    val_low = str(fact.get("value") or "").lower()
    return any(tok in val_low for tok in ("never use", "do not use", "don't use", "must not use", "deprecated"))


def _is_dependency_fact(fact: dict[str, Any]) -> bool:
    return _clean_pred(fact.get("predicate")) in _DEP_PREDICATES


def _load_graph_dependency_data(
    mm: MemoryMesh,
    *,
    project_id: str | None,
    db_path: Path | None,
) -> tuple[list[tuple[str, int]], list[dict[str, str]]]:
    """Query top imported CodeGraph files and cross-repo edges if the tables exist."""
    top_imported: list[tuple[str, int]] = []
    cross_repo: list[dict[str, str]] = []

    conn: sqlite3.Connection | None = None
    owns_conn = False
    try:
        if db_path is not None and str(db_path) != ":memory:" and Path(db_path).exists():
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            owns_conn = True
        elif getattr(getattr(mm, "store", None), "conn", None) is not None:
            conn = mm.store.conn

        if conn is None:
            return top_imported, cross_repo

        try:
            if project_id:
                rows = conn.execute(
                    """
                    SELECT dst, COUNT(*) AS cnt
                    FROM ws_code_edges
                    WHERE kind = 'imports' AND project_id = ?
                    GROUP BY dst
                    ORDER BY cnt DESC, dst ASC
                    LIMIT 20
                    """,
                    (project_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT dst, COUNT(*) AS cnt
                    FROM ws_code_edges
                    WHERE kind = 'imports'
                    GROUP BY dst
                    ORDER BY cnt DESC, dst ASC
                    LIMIT 20
                    """
                ).fetchall()
            top_imported = [(str(r["dst"]), int(r["cnt"])) for r in rows]
        except sqlite3.OperationalError:
            pass

        try:
            if project_id:
                xrows = conn.execute(
                    """
                    SELECT src_project, src_node, dst_project, dst_node, kind, reason
                    FROM ws_cross_repo_edges
                    WHERE src_project = ? OR dst_project = ?
                    ORDER BY src_project ASC, dst_project ASC, src_node ASC
                    LIMIT 50
                    """,
                    (project_id, project_id),
                ).fetchall()
            else:
                xrows = conn.execute(
                    """
                    SELECT src_project, src_node, dst_project, dst_node, kind, reason
                    FROM ws_cross_repo_edges
                    ORDER BY src_project ASC, dst_project ASC, src_node ASC
                    LIMIT 50
                    """
                ).fetchall()
            cross_repo = [
                {
                    "src_project": str(r["src_project"]),
                    "src_node": str(r["src_node"]),
                    "dst_project": str(r["dst_project"]),
                    "dst_node": str(r["dst_node"]),
                    "kind": str(r["kind"]),
                    "reason": str(r["reason"]),
                }
                for r in xrows
            ]
        except sqlite3.OperationalError:
            pass
    finally:
        if owns_conn and conn is not None:
            conn.close()

    return top_imported, cross_repo


def _format_meta(fact: dict[str, Any], *, agent_id: str | None = None) -> str:
    vf = str(fact.get("valid_from") or "")
    date_part = vf[:10] if len(vf) >= 10 else "unknown"
    ctx = fact.get("context") if isinstance(fact.get("context"), dict) else {}
    bits = [f"since {date_part}"]
    eff_agent = agent_id or fact.get("agent_id")
    if eff_agent:
        bits.append(f"agent={eff_agent}")
    for k, v in sorted(ctx.items()):
        if v is not None and str(v) != "":
            bits.append(f"{k}={v}")
    return ", ".join(bits)


def export_wiki(
    mm: MemoryMesh,
    out_dir: Path | str,
    *,
    project_id: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Export 5 interlinked Markdown wiki pages summarizing active MemoryMesh state."""
    target_dir = Path(out_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    generated_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    scope_label = project_id or "workspace"

    raw_facts = list(mm.store.list_facts()) if getattr(mm, "store", None) is not None else []
    scoped_facts = [
        f
        for f in raw_facts
        if isinstance(f, dict)
        and _in_project_scope(str(f.get("entity_id") or ""), project_id)
        and not is_fact_expired(f, now=now)
    ]

    fids = [str(f["fact_id"]) for f in scoped_facts if f.get("fact_id")]
    ev_map: dict[str, Any] = {}
    if fids and getattr(mm, "store", None) is not None and hasattr(mm.store, "get_events_by_ids"):
        try:
            ev_map = mm.store.get_events_by_ids(fids)
        except Exception:
            ev_map = {}

    def _resolve_agent(fact: dict[str, Any]) -> str:
        direct = fact.get("agent_id")
        if direct:
            return str(direct)
        fid = str(fact.get("fact_id") or "")
        ev = ev_map.get(fid)
        if ev is not None and getattr(ev, "agent_id", None):
            return str(ev.agent_id)
        return ""

    quote_fn = getattr(mm, "_batch_quote_resolver", None)
    resolve_quote = quote_fn(scoped_facts) if callable(quote_fn) else (lambda f: str(f.get("quote") or ""))

    active_facts: list[dict[str, Any]] = []
    architecture_facts: list[dict[str, Any]] = []
    invariant_facts: list[dict[str, Any]] = []
    dependency_facts: list[dict[str, Any]] = []
    disputes_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for f in scoped_facts:
        status = str(f.get("status") or "").upper()
        pred = _clean_pred(f.get("predicate"))
        if status == "DISPUTED":
            disputes_by_key[(str(f.get("entity_id") or ""), str(f.get("predicate") or ""))].append(f)
            continue
        if status != "ACTIVE":
            continue
        active_facts.append(f)
        if _is_dependency_fact(f):
            dependency_facts.append(f)
        if _is_invariant_fact(f):
            invariant_facts.append(f)
        elif pred not in _CODEBASE_PREDICATES:
            architecture_facts.append(f)

    # Fallback: if a stack fact is not an invariant or pure codebase symbol, it is included in architecture.md.
    architecture_facts.sort(key=lambda f: (str(f.get("entity_id") or ""), str(f.get("predicate") or "")))
    invariant_facts.sort(key=lambda f: (str(f.get("entity_id") or ""), str(f.get("predicate") or "")))
    dependency_facts.sort(key=lambda f: (str(f.get("entity_id") or ""), str(f.get("value") or "")))

    top_imported, cross_repo = _load_graph_dependency_data(mm, project_id=project_id, db_path=db_path)

    header_note = f"<!-- AUTO-GENERATED BY MEMORYMESH WIKI EXPORT ({generated_at}) -->"

    # 1. README.md
    readme_lines = [
        "# MemoryMesh Repository Wiki",
        header_note,
        "",
        f"Scope: `{scope_label}` · Generated: `{generated_at}`",
        "",
        "## Stats",
        f"- **Active facts:** {len(active_facts)}",
        f"- **Architecture & stack entries:** {len(architecture_facts)}",
        f"- **Active invariants & constraints:** {len(invariant_facts)}",
        f"- **Open disputes:** {len(disputes_by_key)}",
        f"- **Dependency entries:** {len(dependency_facts)}",
        f"- **Cross-repo links:** {len(cross_repo)}",
        "",
        "## Pages",
        "- [Architecture](architecture.md) — active architectural decisions, stack, services, endpoints, and manifests",
        "- [Invariants](invariants.md) — active invariants, constraints, conventions, and deprecations with verbatim quotes",
        "- [Disputes](disputes.md) — open `DISPUTED` claims with competing values and CLI resolution hints",
        "- [Dependencies](dependencies.md) — manifest dependencies, top imported CodeGraph files, and cross-repo dependents",
        "",
        "## Quick Summary",
    ]
    if architecture_facts:
        for f in architecture_facts[:8]:
            readme_lines.append(
                f"- **{f.get('entity_id')}.{f.get('predicate')}** = `{_one_line(f.get('value'))}`"
            )
    else:
        readme_lines.append("_No active architectural facts recorded yet._")
    if disputes_by_key:
        readme_lines.append(
            f"\n> **Attention:** {len(disputes_by_key)} open dispute(s) require resolution. See [Disputes](disputes.md)."
        )
    readme_lines.append("")

    # 2. architecture.md
    arch_lines = [
        "# Architecture & Stack",
        header_note,
        "",
        "[← Back to Wiki Index](README.md) · [Invariants](invariants.md) · [Disputes](disputes.md) · [Dependencies](dependencies.md)",
        "",
    ]
    if architecture_facts:
        stack_items = [f for f in architecture_facts if _clean_pred(f.get("predicate")) in _STACK_PREDICATES]
        decision_items = [f for f in architecture_facts if _clean_pred(f.get("predicate")) not in _STACK_PREDICATES]
        if decision_items:
            arch_lines.append("## Active Architectural Decisions & Services")
            for f in decision_items:
                arch_lines.append(
                    f"- **{f.get('entity_id')}.{f.get('predicate')}** = {_one_line(f.get('value'))} *({_format_meta(f, agent_id=_resolve_agent(f))})*"
                )
            arch_lines.append("")
        if stack_items:
            arch_lines.append("## Stack, Endpoints & Manifests")
            for f in stack_items:
                arch_lines.append(
                    f"- **{f.get('entity_id')}.{f.get('predicate')}** = {_one_line(f.get('value'))} *({_format_meta(f, agent_id=_resolve_agent(f))})*"
                )
            arch_lines.append("")
    else:
        arch_lines.append("_No active architectural decisions or stack facts recorded yet._\n")

    # 3. invariants.md
    inv_lines = [
        "# Invariants, Constraints & Deprecations",
        header_note,
        "",
        "[← Back to Wiki Index](README.md) · [Architecture](architecture.md) · [Disputes](disputes.md) · [Dependencies](dependencies.md)",
        "",
    ]
    if invariant_facts:
        for f in invariant_facts:
            quote = _one_line(resolve_quote(f))
            inv_lines.append(
                f"### {f.get('entity_id')} · `{f.get('predicate')}`"
            )
            inv_lines.append(f"- **Rule:** {_one_line(f.get('value'))}")
            inv_lines.append(f"- **Provenance:** {_format_meta(f, agent_id=_resolve_agent(f))}")
            if quote:
                inv_lines.append(f"> {quote}")
            inv_lines.append("")
    else:
        inv_lines.append("_No active invariants, constraints, or deprecations recorded yet._\n")

    # 4. disputes.md
    disp_lines = [
        "# Open Disputes",
        header_note,
        "",
        "[← Back to Wiki Index](README.md) · [Architecture](architecture.md) · [Invariants](invariants.md) · [Dependencies](dependencies.md)",
        "",
    ]
    if disputes_by_key:
        for (entity, pred), flist in sorted(disputes_by_key.items()):
            disp_lines.append(f"## `{entity}.{pred}`")
            claim_ids: list[str] = []
            for f in flist:
                cid = str(f.get("fact_id") or "")
                if cid:
                    claim_ids.append(cid)
                agent = _resolve_agent(f) or "unknown"
                quote = _one_line(resolve_quote(f))
                disp_lines.append(f"- **Value:** `{_one_line(f.get('value'))}` *(agent={agent}, claim_id=`{cid}`)*")
                if quote:
                    disp_lines.append(f"  > {quote}")
            if len(claim_ids) >= 2:
                winner = claim_ids[0]
                losers = " ".join(claim_ids[1:])
                disp_lines.append(
                    f"\nResolve: `memorymesh resolve --winner {winner} --losers {losers} --reason \"Verified truth\"`"
                )
            elif len(claim_ids) == 1:
                disp_lines.append(
                    f"\nResolve: single active disputed claim `{claim_ids[0]}` — inspect competing history or run `memorymesh resolve --winner {claim_ids[0]} --reason \"Verified truth\"`"
                )
            disp_lines.append("")
    else:
        disp_lines.append("_No open disputes._\n")

    # 5. dependencies.md
    dep_lines = [
        "# Dependencies & Cross-Repo Links",
        header_note,
        "",
        "[← Back to Wiki Index](README.md) · [Architecture](architecture.md) · [Invariants](invariants.md) · [Disputes](disputes.md)",
        "",
        "## Manifest & Declared Dependencies",
    ]
    if dependency_facts:
        for f in dependency_facts:
            dep_lines.append(
                f"- **{f.get('entity_id')}.{f.get('predicate')}** = `{_one_line(f.get('value'))}` *({_format_meta(f, agent_id=_resolve_agent(f))})*"
            )
    else:
        dep_lines.append("_No manifest dependencies recorded yet._")
    dep_lines.append("")

    dep_lines.append("## Top Imported CodeGraph Files")
    if top_imported:
        dep_lines.append("| Target Node | Importers |")
        dep_lines.append("|---|---:|")
        for dst, cnt in top_imported:
            dep_lines.append(f"| `{_md_cell(dst)}` | {cnt} |")
    else:
        dep_lines.append("_No CodeGraph import edges indexed yet._")
    dep_lines.append("")

    dep_lines.append("## Cross-Repo Dependents")
    if cross_repo:
        dep_lines.append("| Source | Target | Kind | Reason |")
        dep_lines.append("|---|---|---|---|")
        for edge in cross_repo:
            dep_lines.append(
                f"| `{_md_cell(edge['src_project'])}:{_md_cell(edge['src_node'])}` | "
                f"`{_md_cell(edge['dst_project'])}:{_md_cell(edge['dst_node'])}` | "
                f"`{_md_cell(edge['kind'])}` | {_md_cell(edge['reason'])} |"
            )
    else:
        dep_lines.append("_No cross-repo dependency edges recorded yet._")
    dep_lines.append("")

    pages = {
        "README.md": "\n".join(readme_lines),
        "architecture.md": "\n".join(arch_lines),
        "invariants.md": "\n".join(inv_lines),
        "disputes.md": "\n".join(disp_lines),
        "dependencies.md": "\n".join(dep_lines),
    }

    files_written: list[str] = []
    for name, content in pages.items():
        path = target_dir / name
        path.write_text(content, encoding="utf-8")
        files_written.append(str(path))

    return {
        "out_dir": str(target_dir),
        "files_written": files_written,
        "fact_count": len(active_facts),
        "dispute_count": len(disputes_by_key),
    }


def cmd_export_wiki(args: argparse.Namespace) -> int:
    db_str = resolve_runtime_db_path(getattr(args, "db", None), find_workspace())
    out_dir = Path(getattr(args, "out", None) or ".memorymesh/wiki")
    mm = MemoryMesh(db_path=db_str)
    try:
        result = export_wiki(
            mm,
            out_dir,
            project_id=getattr(args, "project", None),
            db_path=Path(db_str) if db_str != ":memory:" else None,
        )
    finally:
        mm.close()

    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))
    else:
        print(
            f"Exported {len(result['files_written'])} wiki pages to {result['out_dir']} "
            f"(facts={result['fact_count']}, disputes={result['dispute_count']})"
        )
    return 0


def register_export_wiki_command(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "export-wiki",
        help="Export a 5-page interlinked Markdown repository wiki from MemoryMesh",
    )
    p.add_argument("--out", default=".memorymesh/wiki", help="Output directory (default: .memorymesh/wiki)")
    p.add_argument("--project", default=None, help="Optional project ID filter")
    p.add_argument("--db", default=None, help="SQLite DB path (default: workspace DB)")
    p.add_argument("--json", action="store_true", help="Output JSON summary")
    p.set_defaults(func=cmd_export_wiki)
