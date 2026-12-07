"""Compare event_id sets between two MemoryMesh SQLite databases."""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path


def _event_ids(db_path: Path) -> set[str]:
    conn = sqlite3.connect(str(db_path))
    try:
        rows = conn.execute("SELECT event_id FROM events").fetchall()
        return {str(r[0]) for r in rows}
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) != 2:
        print("usage: compare_events.py <db_a> <db_b>", file=sys.stderr)
        return 2
    ids_a = _event_ids(Path(args[0]))
    ids_b = _event_ids(Path(args[1]))
    only_a = len(ids_a - ids_b)
    only_b = len(ids_b - ids_a)
    print(f"shared: {len(ids_a & ids_b)}  only-A: {only_a}  only-B: {only_b}")
    return 0 if (only_a == 0 and only_b == 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
