"""Usage: python scripts/compare_events.py a.db b.db (dedup check for two-machine sync)."""
from __future__ import annotations

import sqlite3
import sys


def load(path: str):
    c = sqlite3.connect(path)
    try:
        cols = [r[1] for r in c.execute("PRAGMA table_info(events)")]
        key = next(
            (k for k in ("event_id", "content_hash", "hash", "sha256", "id") if k in cols),
            None,
        )
        n = c.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        ids = {r[0] for r in c.execute(f"SELECT {key} FROM events")} if key else set()
        return n, key, ids
    finally:
        c.close()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("Usage: python scripts/compare_events.py a.db b.db", file=sys.stderr)
        return 2
    (na, ka, ia), (nb, kb, ib) = load(args[0]), load(args[1])
    print(f"A: {na} events (key={ka})   B: {nb} events (key={kb})")
    print(f"overlap: {len(ia & ib)}  only-A: {len(ia - ib)}  only-B: {len(ib - ia)}")
    if "id" in (ka, kb):
        print("WARNING: only an autoincrement 'id' column found; overlap is meaningless")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
