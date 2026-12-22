"""`memorymesh prune` — expire ACTIVE facts whose `valid_to` timestamp has passed."""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys
from typing import Any

from memorymesh.core.engine import MemoryMesh
from memorymesh.workspace import find_workspace, resolve_runtime_db_path


def _parse_valid_to(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _resolve_db(path: str | Path, db_override: str | None) -> str:
    if db_override:
        return str(Path(db_override).expanduser().resolve())
    target = Path(path or ".").expanduser().resolve()
    ws = find_workspace(target)
    return resolve_runtime_db_path(None, ws, os.environ)


def run_prune(
    path: str | Path = ".",
    *,
    db_path: str | None = None,
    dry_run: bool = False,
    reason: str = "Expired (ttl_days/expires_at or valid_to passed)",
    now: datetime | None = None,
    retracted_by: str = "admin@local",
) -> dict[str, Any]:
    """Identify and prune ACTIVE facts whose expires_at or valid_to <= now (UTC) without harming sibling facts."""
    cutoff = now.astimezone(timezone.utc) if now is not None else datetime.now(timezone.utc)
    resolved_db = _resolve_db(path, db_path)

    mm = MemoryMesh(db_path=resolved_db)
    try:
        all_facts = list(mm.store.list_facts())
        active_facts = [f for f in all_facts if str(f.get("status", "")).upper() == "ACTIVE"]

        active_by_ep: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
        expired_facts: list[dict[str, Any]] = []
        expired_by_ep: dict[str | None, list[dict[str, Any]]] = defaultdict(list)

        expired_expires_at: dict[str, str] = {}
        for fact in active_facts:
            ep_id = fact.get("episode_id")
            active_by_ep[ep_id].append(fact)
            ctx_dict = fact.get("context") if isinstance(fact.get("context"), dict) else {}
            raw_exp = ctx_dict.get("expires_at") or fact.get("valid_to")
            parsed = _parse_valid_to(raw_exp)
            if parsed is None and ctx_dict.get("ttl_days") is not None:
                try:
                    ttl_val = float(ctx_dict["ttl_days"])
                    base_dt = _parse_valid_to(fact.get("valid_from") or fact.get("recorded_at"))
                    if base_dt is not None:
                        parsed = base_dt + timedelta(days=ttl_val)
                except (TypeError, ValueError):
                    parsed = None
            if parsed is not None and parsed <= cutoff:
                expired_facts.append(fact)
                expired_by_ep[ep_id].append(fact)
                fid = fact.get("fact_id")
                if fid is not None:
                    expired_expires_at[str(fid)] = parsed.isoformat().replace("+00:00", "Z")

        pruned_count = 0
        skipped_mixed: list[dict[str, Any]] = []

        if not dry_run:
            for ep_id, ep_expired in expired_by_ep.items():
                ep_active = active_by_ep[ep_id]
                if ep_id is not None and len(ep_expired) == len(ep_active):
                    # Safe: every ACTIVE fact in this episode has expired.
                    mm.retract_episode(ep_id, reason=reason, retracted_by=retracted_by)
                    pruned_count += len(ep_expired)
                else:
                    # Mixed episode or missing episode_id: retract each expired fact individually.
                    for fact in ep_expired:
                        fid = fact.get("fact_id")
                        if not fid:
                            skipped_mixed.append(
                                {
                                    "fact_id": fid,
                                    "episode_id": ep_id,
                                    "entity_id": fact.get("entity_id"),
                                    "predicate": fact.get("predicate"),
                                    "valid_to": fact.get("valid_to"),
                                    "skip_reason": "missing_fact_id",
                                }
                            )
                            continue
                        mm.retract_claim(str(fid), reason=reason, retracted_by=retracted_by)
                        pruned_count += 1

        out: dict[str, Any] = {
            "dry_run": dry_run,
            "db_path": resolved_db,
            "checked": len(active_facts),
            "expired_count": len(expired_facts),
            "pruned_count": pruned_count,
            "expired": [
                {
                    "fact_id": f.get("fact_id"),
                    "episode_id": f.get("episode_id"),
                    "entity_id": f.get("entity_id"),
                    "predicate": f.get("predicate"),
                    "value": f.get("value"),
                    "expires_at": (
                        expired_expires_at.get(str(f.get("fact_id")))
                        or (f.get("context") or {}).get("expires_at")
                        or f.get("valid_to")
                    ),
                }
                for f in expired_facts
            ],
        }
        if skipped_mixed:
            out["skipped_mixed"] = skipped_mixed
        return out
    finally:
        mm.close()


def cmd_prune(args: argparse.Namespace) -> int:
    summary = run_prune(
        path=getattr(args, "path", "."),
        db_path=getattr(args, "db", None),
        dry_run=bool(getattr(args, "dry_run", False)),
        reason=getattr(args, "reason", "Expired (ttl_days/expires_at or valid_to passed)"),
        retracted_by=getattr(args, "agent_id", "admin@local"),
    )
    if getattr(args, "json", False):
        print(json.dumps(summary, indent=2))
    else:
        mode = "Dry run" if summary["dry_run"] else "Pruned"
        print(
            f"{mode}: checked={summary['checked']} "
            f"expired={summary['expired_count']} pruned={summary['pruned_count']}"
        )
        if summary.get("skipped_mixed"):
            print(
                f"Skipped {len(summary['skipped_mixed'])} fact(s) missing fact_id.",
                file=sys.stderr,
            )
    return 0


def register_prune_command(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "prune",
        help="Prune expired ACTIVE facts whose ttl_days/expires_at or valid_to timestamp has passed",
    )
    p.add_argument("path", nargs="?", default=".", help="Project root path (default: '.')")
    p.add_argument("--db", default=None, help="Explicit SQLite database path")
    p.add_argument("--dry-run", action="store_true", help="Report expired facts without retracting")
    p.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    p.add_argument(
        "--reason",
        default="Expired (ttl_days/expires_at or valid_to passed)",
        help="Retraction reason",
    )
    p.add_argument(
        "--agent-id",
        default="admin@local",
        help="Agent ID recorded as retracted_by (default: 'admin@local')",
    )
    p.set_defaults(func=cmd_prune)
