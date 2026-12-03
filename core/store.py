"""SQLite event-sourced store and rebuildable derived tables (PRD §4.2, §4.3, §5.2)."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from memorymesh.core.events import EventEnvelope, EventKind, ensure_utc, iso_utc
from memorymesh.core.hashing import compute_event_id, sha256_hex

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS events (
  event_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  payload JSON NOT NULL,
  agent_id TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  seq INTEGER NOT NULL,
  origin TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_seq ON events(seq);
CREATE INDEX IF NOT EXISTS idx_events_kind ON events(kind);

CREATE TABLE IF NOT EXISTS facts (
  fact_id TEXT PRIMARY KEY,
  entity_id TEXT NOT NULL,
  predicate TEXT NOT NULL,
  value TEXT NOT NULL,
  value_norm TEXT NOT NULL,
  polarity INTEGER NOT NULL,
  context JSON NOT NULL,
  scope_specificity INTEGER NOT NULL,
  valid_from TEXT NOT NULL,
  valid_to TEXT,
  valid_from_inferred INTEGER NOT NULL,
  recorded_at TEXT NOT NULL,
  expired_at TEXT,
  status TEXT NOT NULL,
  status_reason TEXT,
  episode_id TEXT NOT NULL,
  trust REAL NOT NULL,
  extraction_score REAL NOT NULL,
  confidence REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_facts_key ON facts(entity_id, predicate);
CREATE INDEX IF NOT EXISTS idx_facts_status ON facts(status);

CREATE TABLE IF NOT EXISTS fact_evidence (
  fact_id TEXT NOT NULL,
  claim_id TEXT NOT NULL,
  relation TEXT NOT NULL,
  independent INTEGER NOT NULL,
  trust REAL NOT NULL,
  PRIMARY KEY (fact_id, claim_id, relation)
);

CREATE TABLE IF NOT EXISTS edges (
  from_id TEXT NOT NULL,
  to_id TEXT NOT NULL,
  type TEXT NOT NULL,
  meta JSON NOT NULL,
  PRIMARY KEY (from_id, to_id, type)
);

CREATE INDEX IF NOT EXISTS idx_edges_from ON edges(from_id);
CREATE INDEX IF NOT EXISTS idx_edges_to ON edges(to_id);

CREATE TABLE IF NOT EXISTS decisions (
  decision_id TEXT PRIMARY KEY,
  claim_id TEXT NOT NULL,
  candidate_ids JSON NOT NULL,
  outcome TEXT NOT NULL,
  rule_id TEXT NOT NULL,
  trust_delta REAL,
  temporal_relation TEXT,
  scope_relation TEXT,
  affected_ids JSON NOT NULL,
  rationale TEXT NOT NULL,
  policy_version TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_decisions_claim ON decisions(claim_id);

CREATE TABLE IF NOT EXISTS review_queue (
  item_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  claim_id TEXT NOT NULL,
  detail JSON NOT NULL
);

CREATE TABLE IF NOT EXISTS recall_log (
  agent_id TEXT NOT NULL,
  fact_id TEXT NOT NULL,
  at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_recall_agent_fact ON recall_log(agent_id, fact_id);
"""


class MemoryStore:
    """SQLite persistence backing the immutable event log and derived state."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        # isolation_level=None (autocommit): implicit transactions would make the
        # explicit BEGIN IMMEDIATE in append_event/replay fail with "cannot start a
        # transaction within a transaction". All multi-statement writes use explicit
        # BEGIN IMMEDIATE ... COMMIT instead.
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA busy_timeout = 5000;")
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self.conn.executescript(_SCHEMA_SQL)
        self.conn.commit()
        # Serializes check-and-insert sequences across threads sharing this
        # connection (check_same_thread=False).
        self._write_lock = threading.Lock()

    def close(self) -> None:
        self.conn.close()

    def next_seq(self) -> int:
        row = self.conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS nxt FROM events").fetchone()
        return int(row["nxt"])

    def append_event(
        self,
        kind: EventKind | str,
        payload: dict[str, Any],
        agent_id: str,
        recorded_at: datetime | str | None = None,
        origin: str = "local",
        seq: int | None = None,
    ) -> tuple[EventEnvelope, bool]:
        """Append an event deterministically. Duplicate event_ids deduplicate keeping min(recorded_at)."""
        kind_enum = EventKind(kind)
        rec_dt = ensure_utc(recorded_at) if recorded_at is not None else datetime.now(timezone.utc)
        rec_iso = iso_utc(rec_dt)

        # Normalize payload ID field to content hash
        clean_payload = dict(payload)
        event_id = compute_event_id(kind_enum, clean_payload)
        id_field = {
            EventKind.EPISODE: "episode_id",
            EventKind.CLAIM: "claim_id",
            EventKind.RESOLUTION: "resolution_id",
            EventKind.RETRACTION: "retraction_id",
            EventKind.TOMBSTONE: "tombstone_id",
            EventKind.VERDICT: "verdict_id",
        }[kind_enum]
        clean_payload[id_field] = event_id
        if kind_enum == EventKind.CLAIM and "recorded_at" not in clean_payload:
            clean_payload["recorded_at"] = rec_iso

        with self._write_lock:
            existing = self.conn.execute(
                "SELECT event_id, kind, payload, agent_id, recorded_at, seq, origin FROM events WHERE event_id = ?",
                (event_id,),
            ).fetchone()
            if existing is not None:
                existing_rec = ensure_utc(existing["recorded_at"])
                if rec_dt < existing_rec:
                    self.conn.execute(
                        "UPDATE events SET recorded_at = ? WHERE event_id = ?",
                        (rec_iso, event_id),
                    )
                    self.conn.commit()
                    final_rec = rec_dt
                else:
                    final_rec = existing_rec
                return (
                    EventEnvelope(
                        event_id=event_id,
                        kind=EventKind(existing["kind"]),
                        payload=json.loads(existing["payload"]),
                        agent_id=existing["agent_id"],
                        recorded_at=final_rec,
                        seq=int(existing["seq"]),
                        origin=existing["origin"],
                    ),
                    True,
                )

            # Atomic check-and-insert: the lock serializes threads sharing this
            # connection; BEGIN IMMEDIATE takes the SQLite write lock up front so
            # next_seq() + INSERT commit as one unit even across processes.
            try:
                self.conn.execute("BEGIN IMMEDIATE")
                assigned_seq = seq if seq is not None else self.next_seq()
                payload_json = json.dumps(clean_payload, sort_keys=True, ensure_ascii=False, default=str)
                self.conn.execute(
                    """
                    INSERT INTO events(event_id, kind, payload, agent_id, recorded_at, seq, origin)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (event_id, kind_enum.value, payload_json, agent_id, rec_iso, assigned_seq, origin),
                )
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise
        return (
            EventEnvelope(
                event_id=event_id,
                kind=kind_enum,
                payload=clean_payload,
                agent_id=agent_id,
                recorded_at=rec_dt,
                seq=assigned_seq,
                origin=origin,
            ),
            False,
        )

    def get_events(
        self,
        known_at: datetime | str | None = None,
        since_seq: int | None = None,
        kinds: list[EventKind] | None = None,
    ) -> list[EventEnvelope]:
        clauses: list[str] = []
        params: list[Any] = []
        if known_at is not None:
            clauses.append("recorded_at <= ?")
            params.append(iso_utc(known_at))
        if since_seq is not None:
            clauses.append("seq > ?")
            params.append(int(since_seq))
        if kinds:
            placeholders = ",".join("?" for _ in kinds)
            clauses.append(f"kind IN ({placeholders})")
            params.extend(k.value for k in kinds)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT event_id, kind, payload, agent_id, recorded_at, seq, origin FROM events {where} ORDER BY seq ASC, event_id ASC",
            params,
        ).fetchall()
        return [
            EventEnvelope(
                event_id=r["event_id"],
                kind=EventKind(r["kind"]),
                payload=json.loads(r["payload"]),
                agent_id=r["agent_id"],
                recorded_at=ensure_utc(r["recorded_at"]),
                seq=int(r["seq"]),
                origin=r["origin"],
            )
            for r in rows
        ]

    def get_event(self, event_id: str) -> EventEnvelope | None:
        r = self.conn.execute(
            "SELECT event_id, kind, payload, agent_id, recorded_at, seq, origin FROM events WHERE event_id = ?",
            (event_id,),
        ).fetchone()
        if r is None:
            return None
        return EventEnvelope(
            event_id=r["event_id"],
            kind=EventKind(r["kind"]),
            payload=json.loads(r["payload"]),
            agent_id=r["agent_id"],
            recorded_at=ensure_utc(r["recorded_at"]),
            seq=int(r["seq"]),
            origin=r["origin"],
        )

    def _clear_derived_tables(self) -> None:
        """Delete all derived rows without committing (caller owns the transaction)."""
        for tbl in ("facts", "fact_evidence", "edges", "decisions", "review_queue"):
            self.conn.execute(f"DELETE FROM {tbl}")

    def clear_derived_tables(self) -> None:
        """Delete all derived rows while preserving immutable events and recall_log."""
        self._clear_derived_tables()
        self.conn.commit()

    def clear_partition(self, entity_id: str, predicate: str) -> None:
        """Clear derived rows belonging to a specific (entity_id, predicate) partition."""
        fact_rows = self.conn.execute(
            "SELECT fact_id FROM facts WHERE entity_id = ? AND predicate = ?",
            (entity_id, predicate),
        ).fetchall()
        fact_ids = [r["fact_id"] for r in fact_rows]
        if fact_ids:
            ph = ",".join("?" for _ in fact_ids)
            self.conn.execute(f"DELETE FROM fact_evidence WHERE fact_id IN ({ph})", fact_ids)
            self.conn.execute(
                f"DELETE FROM edges WHERE (from_id IN ({ph}) OR to_id IN ({ph})) AND type != 'DEPENDS_ON'",
                fact_ids + fact_ids,
            )
            self.conn.execute(f"DELETE FROM decisions WHERE claim_id IN ({ph})", fact_ids)
        self.conn.execute(
            "DELETE FROM facts WHERE entity_id = ? AND predicate = ?",
            (entity_id, predicate),
        )
        self.conn.commit()

    def log_recall(self, agent_id: str, fact_ids: list[str], at: datetime | str) -> None:
        if not fact_ids:
            return
        at_iso = iso_utc(at)
        self.conn.executemany(
            "INSERT INTO recall_log(agent_id, fact_id, at) VALUES (?, ?, ?)",
            [(agent_id, fid, at_iso) for fid in fact_ids],
        )
        self.conn.commit()

    def was_recently_recalled(
        self,
        agent_id: str,
        fact_id: str,
        claim_recorded_at: datetime,
        window_hours: float,
    ) -> bool:
        cutoff = iso_utc(claim_recorded_at - timedelta(hours=window_hours))
        at_iso = iso_utc(claim_recorded_at)
        row = self.conn.execute(
            """
            SELECT 1 FROM recall_log
            WHERE agent_id = ? AND fact_id = ? AND at >= ? AND at <= ?
            LIMIT 1
            """,
            (agent_id, fact_id, cutoff, at_iso),
        ).fetchone()
        return row is not None

    def list_facts(
        self,
        entity_id: str | None = None,
        predicate: str | None = None,
        statuses: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if entity_id is not None:
            clauses.append("entity_id = ?")
            params.append(entity_id)
        if predicate is not None:
            clauses.append("predicate = ?")
            params.append(predicate)
        if statuses:
            ph = ",".join("?" for _ in statuses)
            clauses.append(f"status IN ({ph})")
            params.extend(statuses)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM facts {where} ORDER BY valid_from ASC, fact_id ASC",
            params,
        ).fetchall()
        result: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["context"] = json.loads(d["context"])
            result.append(d)
        return result

    def get_fact(self, fact_id: str) -> dict[str, Any] | None:
        r = self.conn.execute("SELECT * FROM facts WHERE fact_id = ?", (fact_id,)).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["context"] = json.loads(d["context"])
        return d

    def list_evidence(self, fact_id: str | None = None) -> list[dict[str, Any]]:
        if fact_id:
            rows = self.conn.execute(
                "SELECT * FROM fact_evidence WHERE fact_id = ? ORDER BY claim_id ASC, relation ASC",
                (fact_id,),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM fact_evidence ORDER BY fact_id ASC, claim_id ASC, relation ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def list_edges(self, node_id: str | None = None, edge_type: str | None = None) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if node_id is not None:
            clauses.append("(from_id = ? OR to_id = ?)")
            params.extend([node_id, node_id])
        if edge_type is not None:
            clauses.append("type = ?")
            params.append(edge_type)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(
            f"SELECT * FROM edges {where} ORDER BY from_id ASC, to_id ASC, type ASC",
            params,
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["meta"] = json.loads(d["meta"])
            out.append(d)
        return out

    def list_decisions(self, claim_id: str | None = None) -> list[dict[str, Any]]:
        if claim_id:
            rows = self.conn.execute(
                "SELECT * FROM decisions WHERE claim_id = ? ORDER BY decision_id ASC",
                (claim_id,),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM decisions ORDER BY decision_id ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["candidate_ids"] = json.loads(d["candidate_ids"])
            d["affected_ids"] = json.loads(d["affected_ids"])
            out.append(d)
        return out

    def list_review_queue(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM review_queue ORDER BY item_id ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"])
            out.append(d)
        return out

    def derived_state_hash(self) -> str:
        """Canonical hash of all derived tables for determinism and replay-equivalence checks."""
        snapshot = {
            "facts": [
                {k: v for k, v in f.items() if k != "recorded_at"}
                for f in self.list_facts()
            ],
            "fact_evidence": self.list_evidence(),
            "edges": self.list_edges(),
            "decisions": self.list_decisions(),
            "review_queue": self.list_review_queue(),
        }
        return sha256_hex(snapshot)
