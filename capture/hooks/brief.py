"""Session-start briefing hook CLI (PRD §9.3)."""

from __future__ import annotations

import argparse
import os

from typing import Any

from memorymesh.core.engine import MemoryMesh


def run_brief(
    db: str,
    subjects: list[str] | None = None,
    env: str | None = None,
    max_tokens: int = 800,
    agent_id: str | None = None,
    refresh_codebase: str | None = None,
    scope_ctx: Any = None,
) -> str:
    """Print-ready session briefing (PRD §9.3). Returns the briefing text."""
    if agent_id is None:
        agent_id = os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@laptop")
    mm = MemoryMesh(db_path=db)
    try:
        if refresh_codebase or os.environ.get("MEMORYMESH_AUTO_INDEX") == "1":
            repo_root = refresh_codebase or os.environ.get("MEMORYMESH_CODEBASE_ROOT", ".")
            if mm.store.list_code_manifest(include_deleted=False):
                mm.update_codebase(repo_root)
        ctx = {"env": env} if env else None
        eff_subjects = subjects
        if not eff_subjects:
            seen: list[str] = []
            for f in mm.store.list_facts():
                if f.get('status') != 'ACTIVE':
                    continue
                eid = f.get('entity_id')
                if eid and eid not in seen:
                    seen.append(eid)
                if len(seen) >= 12:
                    break
            eff_subjects = seen
        return mm.brief(subjects=eff_subjects, context=ctx, max_tokens=max_tokens, agent_id=agent_id, scope_ctx=scope_ctx)
    finally:
        mm.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Print MemoryMesh session briefing.")
    parser.add_argument("--db", default="memorymesh.db", help="Path to SQLite event DB")
    parser.add_argument("--subjects", nargs="+", default=None, help="Optional subject filter (defaults to active subjects in DB)")
    parser.add_argument("--env", default=None, help="Optional env context filter")
    parser.add_argument("--max-tokens", type=int, default=800)
    parser.add_argument("--agent-id", default=None, help="Agent ID for recall_log (default: $MEMORYMESH_AGENT_ID or claude-code@laptop)")
    parser.add_argument("--refresh-codebase", default=None, help="Optional repo path to incrementally refresh before rendering brief")
    args = parser.parse_args()

    print(
        run_brief(
            db=args.db,
            subjects=args.subjects,
            env=args.env,
            max_tokens=args.max_tokens,
            agent_id=args.agent_id,
            refresh_codebase=args.refresh_codebase,
        )
    )


if __name__ == "__main__":
    main()
