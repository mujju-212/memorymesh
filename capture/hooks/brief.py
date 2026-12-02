"""Session-start briefing hook CLI (PRD §9.3)."""

from __future__ import annotations

import argparse

from memorymesh.core.engine import MemoryMesh


def main() -> None:
    parser = argparse.ArgumentParser(description="Print MemoryMesh session briefing.")
    parser.add_argument("--db", default="memorymesh.db", help="Path to SQLite event DB")
    parser.add_argument("--subjects", nargs="+", default=["Server A", "db-1", "api-gateway"])
    parser.add_argument("--env", default=None, help="Optional env context filter")
    parser.add_argument("--max-tokens", type=int, default=800)
    args = parser.parse_args()

    mm = MemoryMesh(db_path=args.db)
    ctx = {"env": args.env} if args.env else None
    print(mm.brief(subjects=args.subjects, context=ctx, max_tokens=args.max_tokens))
    mm.close()


if __name__ == "__main__":
    main()
