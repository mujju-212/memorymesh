"""Session-start briefing hook CLI (PRD §9.3)."""

from __future__ import annotations

import argparse
import os

from memorymesh.core.engine import MemoryMesh


def run_brief(
    db: str,
    subjects: list[str],
    env: str | None,
    max_tokens: int,
    agent_id: str | None = None,
) -> str:
    """Print-ready session briefing (PRD §9.3). Returns the briefing text."""
    if agent_id is None:
        agent_id = os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@laptop")
    mm = MemoryMesh(db_path=db)
    try:
        ctx = {"env": env} if env else None
        return mm.brief(subjects=subjects, context=ctx, max_tokens=max_tokens, agent_id=agent_id)
    finally:
        mm.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Print MemoryMesh session briefing.")
    parser.add_argument("--db", default="memorymesh.db", help="Path to SQLite event DB")
    parser.add_argument("--subjects", nargs="+", default=["Server A", "db-1", "api-gateway"])
    parser.add_argument("--env", default=None, help="Optional env context filter")
    parser.add_argument("--max-tokens", type=int, default=800)
    parser.add_argument("--agent-id", default=None, help="Agent ID for recall_log (default: $MEMORYMESH_AGENT_ID or claude-code@laptop)")
    args = parser.parse_args()

    print(run_brief(db=args.db, subjects=args.subjects, env=args.env, max_tokens=args.max_tokens, agent_id=args.agent_id))


if __name__ == "__main__":
    main()
