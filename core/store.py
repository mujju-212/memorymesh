"""SQLite event-sourced store and rebuildable derived tables (PRD §4.2, §4.3, §5.2)."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

from memorymesh.core.events import EventEnvelope, EventKind, ensure_utc, iso_utc
from memorymesh.core.hashing import canonical_json, compute_event_id, sha256_hex, sha256_text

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

CREATE UNIQUE INDEX IF NOT EXISTS idx_events_seq ON events(seq);
CREATE INDEX IF NOT EXISTS idx_events_kind_seq ON events(kind, seq);

CREATE TRIGGER IF NOT EXISTS events_no_delete
BEFORE DELETE ON events
BEGIN
  SELECT RAISE(ABORT, 'events table is immutable: DELETE is forbidden');
END;

CREATE TRIGGER IF NOT EXISTS events_immutable
BEFORE UPDATE OF event_id, kind, payload, agent_id, seq, origin ON events
BEGIN
  SELECT RAISE(ABORT, 'events table is immutable: only recorded_at may be updated');
END;

CREATE TABLE IF NOT EXISTS blobs (
  sha256 TEXT PRIMARY KEY,
  content TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS partition_meta (
  partition_key TEXT PRIMARY KEY,
  config_hash TEXT NOT NULL
);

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
CREATE INDEX IF NOT EXISTS idx_facts_episode ON facts(episode_id);
CREATE INDEX IF NOT EXISTS idx_facts_status_recorded ON facts(status, recorded_at);

CREATE TABLE IF NOT EXISTS fact_evidence (
  fact_id TEXT NOT NULL,
  claim_id TEXT NOT NULL,
  relation TEXT NOT NULL,
  independent INTEGER NOT NULL,
  trust REAL NOT NULL,
  PRIMARY KEY (fact_id, claim_id, relation)
);

CREATE INDEX IF NOT EXISTS idx_fact_evidence_claim ON fact_evidence(claim_id);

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

CREATE INDEX IF NOT EXISTS idx_review_queue_claim ON review_queue(claim_id);

CREATE TABLE IF NOT EXISTS recall_log (
  agent_id TEXT NOT NULL,
  fact_id TEXT NOT NULL,
  at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_recall_agent_fact ON recall_log(agent_id, fact_id);

CREATE TABLE IF NOT EXISTS claim_partitions (
  claim_id TEXT PRIMARY KEY,
  partition_key TEXT NOT NULL,
  dep_partitions JSON NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_schema (
  kind TEXT NOT NULL,
  name TEXT NOT NULL,
  spec JSON NOT NULL,
  PRIMARY KEY (kind, name)
);

CREATE TABLE IF NOT EXISTS code_index_manifest (
  rel_path TEXT PRIMARY KEY,
  file_sha256 TEXT NOT NULL,
  mtime_ns INTEGER NOT NULL,
  size_bytes INTEGER NOT NULL,
  file_type TEXT NOT NULL,
  last_commit TEXT,
  last_indexed_at TEXT NOT NULL,
  last_valid_from TEXT NOT NULL,
  last_episode_id TEXT NOT NULL,
  emitted_claims_json TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'active'
);

CREATE INDEX IF NOT EXISTS idx_code_manifest_status ON code_index_manifest(status);
CREATE INDEX IF NOT EXISTS idx_claim_partitions_pk ON claim_partitions(partition_key);
CREATE INDEX IF NOT EXISTS idx_edges_type ON edges(type);
CREATE INDEX IF NOT EXISTS idx_claim_partitions_deps ON claim_partitions(dep_partitions) WHERE dep_partitions != '[]';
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
        self.conn.execute("PRAGMA synchronous=NORMAL;")
        # Keep autocheckpoint=0 so GDPR forget_episode / scrub_wal_and_vacuum control
        # truncation explicitly; append_event() triggers periodic PASSIVE checkpoints.
        self.conn.execute("PRAGMA wal_autocheckpoint=0;")
        self.conn.execute("PRAGMA temp_store=MEMORY;")
        self.conn.execute("PRAGMA cache_size=-16384;")
        self.conn.execute("PRAGMA busy_timeout = 5000;")
        self.conn.execute("PRAGMA foreign_keys = ON;")
        self.conn.executescript(_SCHEMA_SQL)
        try:
            self.conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS claim_fts USING fts5(claim_id UNINDEXED, text);")
            self._has_fts5 = True
        except sqlite3.OperationalError:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS claim_fts_fallback (claim_id TEXT PRIMARY KEY, text TEXT NOT NULL);"
            )
            self._has_fts5 = False
        self.conn.commit()
        # Re-entrant lock serializes all operations across threads sharing this
        # connection (check_same_thread=False).
        self._write_lock = threading.RLock()
        self._writes_since_checkpoint: int = 0
        self._wal_checkpoint_interval: int = 200

    def _fts_table(self) -> str:
        return "claim_fts" if self._has_fts5 else "claim_fts_fallback"

    def close(self) -> None:
        with self._write_lock:
            try:
                if self.db_path != ":memory:":
                    self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except sqlite3.Error:
                pass
            self.conn.close()

    def next_seq(self) -> int:
        with self._write_lock:
            row = self.conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 AS nxt FROM events").fetchone()
            return int(row["nxt"])

    def _put_blobs_locked(self, blobs: dict[str, str]) -> None:
        for sha, content in blobs.items():
            self.conn.execute(
                "INSERT OR IGNORE INTO blobs(sha256, content) VALUES (?, ?)",
                (sha, content),
            )

    def put_blobs(self, blobs: dict[str, str]) -> None:
        if not blobs:
            return
        for sha, content in blobs.items():
            if sha256_text(content) != sha:
                raise ValueError(f"Blob hash mismatch for {sha}")
        with self._write_lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self._put_blobs_locked(blobs)
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def get_blobs_by_hashes(self, hashes: list[str]) -> dict[str, str]:
        unique = list(dict.fromkeys(h for h in hashes if h))
        if not unique:
            return {}
        out: dict[str, str] = {}
        with self._write_lock:
            for i in range(0, len(unique), 500):
                chunk = unique[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                rows = self.conn.execute(
                    f"SELECT sha256, content FROM blobs WHERE sha256 IN ({ph})",
                    chunk,
                ).fetchall()
                for r in rows:
                    out[str(r["sha256"])] = str(r["content"])
        return out

    def get_blob(self, sha256: str) -> str | None:
        with self._write_lock:
            row = self.conn.execute("SELECT content FROM blobs WHERE sha256 = ?", (sha256,)).fetchone()
            return str(row["content"]) if row is not None else None

    def _is_episode_tombstoned_locked(self, episode_id: str) -> bool:
        rows = self.conn.execute(
            "SELECT payload FROM events WHERE kind = ?",
            (EventKind.TOMBSTONE.value,),
        ).fetchall()
        for r in rows:
            p = json.loads(r["payload"])
            if p.get("episode_id") == episode_id:
                return True
        return False

    def delete_blobs_for_episode(self, episode_id: str) -> None:
        """Reference-safe deletion of blobs belonging to a tombstoned episode and its claims."""
        with self._write_lock:
            owns_tx = not self.conn.in_transaction
            if owns_tx:
                self.conn.execute("BEGIN IMMEDIATE")
            try:
                tombstoned_eps: set[str] = {episode_id}
                for r in self.conn.execute(
                    "SELECT payload FROM events WHERE kind = ?",
                    (EventKind.TOMBSTONE.value,),
                ).fetchall():
                    ep = json.loads(r["payload"]).get("episode_id")
                    if ep:
                        tombstoned_eps.add(str(ep))

                candidate_hashes: set[str] = set()
                referenced_hashes: set[str] = set()

                for r in self.conn.execute(
                    "SELECT event_id, payload FROM events WHERE kind = ?",
                    (EventKind.EPISODE.value,),
                ).fetchall():
                    p = json.loads(r["payload"])
                    h = p.get("content_sha256")
                    if not h:
                        continue
                    ep_id = r["event_id"]
                    if ep_id == episode_id:
                        candidate_hashes.add(h)
                    if ep_id not in tombstoned_eps:
                        referenced_hashes.add(h)

                for r in self.conn.execute(
                    "SELECT payload FROM events WHERE kind = ?",
                    (EventKind.CLAIM.value,),
                ).fetchall():
                    p = json.loads(r["payload"])
                    ep_id = p.get("episode_id")
                    for h_key in ("quote_sha256", "value_sha256", "context_sha256"):
                        h = p.get(h_key)
                        if not h:
                            continue
                        if ep_id == episode_id:
                            candidate_hashes.add(h)
                        if ep_id not in tombstoned_eps:
                            referenced_hashes.add(h)

                for h in candidate_hashes - referenced_hashes:
                    self.conn.execute("DELETE FROM blobs WHERE sha256 = ?", (h,))
                if owns_tx:
                    self.conn.commit()
            except Exception:
                if owns_tx and self.conn.in_transaction:
                    self.conn.rollback()
                raise

    def scrub_wal_and_vacuum(self) -> bool:
        """Physically scrub deleted PII bytes from SQLite WAL & freelist pages on file DBs."""
        if str(self.db_path) == ":memory:":
            return True
        with self._write_lock:
            if self.conn.in_transaction:
                self.conn.commit()
            try:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self.conn.execute("VACUUM")
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                return True
            except Exception as exc:
                logger.warning("scrub_wal_and_vacuum failed for %s: %s", self.db_path, exc)
                return False

    def append_event(
        self,
        kind: EventKind | str,
        payload: dict[str, Any],
        agent_id: str,
        recorded_at: datetime | str | None = None,
        origin: str = "local",
        seq: int | None = None,
        blobs: dict[str, str] | None = None,
        preserve_event_id: str | None = None,
    ) -> tuple[EventEnvelope, bool]:
        """Append an event deterministically. Duplicate event_ids deduplicate keeping min(recorded_at)."""
        kind_enum = EventKind(kind)
        rec_dt = ensure_utc(recorded_at) if recorded_at is not None else datetime.now(timezone.utc)
        rec_iso = iso_utc(rec_dt)

        blobs_to_write: dict[str, str] = {}
        if blobs:
            for k, v in blobs.items():
                if sha256_text(v) != k:
                    raise ValueError(f"Blob hash mismatch for {k}")
                blobs_to_write[k] = v

        # Extract inline raw_text / quote into blobs and strip PII from events.payload (TRD D4)
        clean_payload = dict(payload)
        if kind_enum == EventKind.EPISODE and "raw_text" in clean_payload:
            raw_text = clean_payload.pop("raw_text")
            if raw_text is not None:
                c_sha = sha256_text(str(raw_text))
                if clean_payload.get("content_sha256") and clean_payload["content_sha256"] != c_sha:
                    raise ValueError("content_sha256 does not match raw_text")
                clean_payload["content_sha256"] = c_sha
                blobs_to_write[c_sha] = str(raw_text)
        elif kind_enum == EventKind.CLAIM:
            if "quote" in clean_payload:
                quote = clean_payload.pop("quote")
                if quote is not None:
                    q_sha = sha256_text(str(quote))
                    if clean_payload.get("quote_sha256") and clean_payload["quote_sha256"] != q_sha:
                        raise ValueError("quote_sha256 does not match quote")
                    clean_payload["quote_sha256"] = q_sha
                    blobs_to_write[q_sha] = str(quote)
            if "value" in clean_payload:
                val = clean_payload.pop("value")
                if val is not None:
                    v_sha = sha256_text(str(val))
                    if clean_payload.get("value_sha256") and clean_payload["value_sha256"] != v_sha:
                        raise ValueError("value_sha256 does not match value")
                    clean_payload["value_sha256"] = v_sha
                    blobs_to_write[v_sha] = str(val)
            if "context" in clean_payload:
                ctx = clean_payload.get("context")
                if isinstance(ctx, dict) and ctx:
                    clean_payload.pop("context", None)
                    ctx_json = canonical_json(ctx)
                    ctx_sha = sha256_text(ctx_json)
                    if clean_payload.get("context_sha256") and clean_payload["context_sha256"] != ctx_sha:
                        raise ValueError("context_sha256 does not match context")
                    clean_payload["context_sha256"] = ctx_sha
                    blobs_to_write[ctx_sha] = ctx_json
                elif clean_payload.get("context_sha256"):
                    clean_payload.pop("context", None)

        event_id = preserve_event_id if preserve_event_id is not None else compute_event_id(kind_enum, clean_payload)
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
            # Atomic check-and-insert/update: the lock serializes threads sharing this
            # connection; BEGIN IMMEDIATE takes the SQLite write lock up front so
            # duplicate min-dedup UPDATE and next_seq() + INSERT commit atomically.
            owns_tx = not self.conn.in_transaction
            if owns_tx:
                self.conn.execute("BEGIN IMMEDIATE")
            try:
                target_ep_id: str | None = None
                if kind_enum == EventKind.EPISODE:
                    target_ep_id = event_id
                elif kind_enum == EventKind.CLAIM:
                    target_ep_id = clean_payload.get("episode_id")
                is_tombstoned = bool(target_ep_id and self._is_episode_tombstoned_locked(str(target_ep_id)))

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
                        final_rec = rec_dt
                    else:
                        final_rec = existing_rec
                    if blobs_to_write and not is_tombstoned:
                        self._put_blobs_locked(blobs_to_write)
                    if owns_tx:
                        self.conn.commit()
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

                assigned_seq = seq if seq is not None else self.next_seq()
                payload_json = json.dumps(clean_payload, sort_keys=True, ensure_ascii=False, default=str)
                self.conn.execute(
                    """
                    INSERT INTO events(event_id, kind, payload, agent_id, recorded_at, seq, origin)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (event_id, kind_enum.value, payload_json, agent_id, rec_iso, assigned_seq, origin),
                )
                if blobs_to_write and not is_tombstoned:
                    self._put_blobs_locked(blobs_to_write)
                if owns_tx:
                    self.conn.commit()
                self._writes_since_checkpoint += 1
                if (
                    self.db_path != ":memory:"
                    and self._writes_since_checkpoint >= self._wal_checkpoint_interval
                    and not self.conn.in_transaction
                ):
                    self._writes_since_checkpoint = 0
                    try:
                        self.conn.execute("PRAGMA wal_checkpoint(PASSIVE);")
                    except sqlite3.Error:
                        pass
            except Exception:
                if owns_tx and self.conn.in_transaction:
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
        redact_tombstoned: bool = False,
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
        with self._write_lock:
            rows = self.conn.execute(
                f"SELECT event_id, kind, payload, agent_id, recorded_at, seq, origin FROM events {where} ORDER BY seq ASC, event_id ASC",
                params,
            ).fetchall()
        tombstoned_eps: set[str] = set()
        if redact_tombstoned:
            with self._write_lock:
                t_rows = self.conn.execute(
                    "SELECT payload FROM events WHERE kind = ?",
                    (EventKind.TOMBSTONE.value,),
                ).fetchall()
            for tr in t_rows:
                ep = json.loads(tr["payload"]).get("episode_id")
                if ep:
                    tombstoned_eps.add(str(ep))
        out: list[EventEnvelope] = []
        for r in rows:
            kind_enum = EventKind(r["kind"])
            payload = json.loads(r["payload"])
            if redact_tombstoned and tombstoned_eps:
                if kind_enum == EventKind.EPISODE and r["event_id"] in tombstoned_eps:
                    payload["raw_text"] = "[REDACTED BY TOMBSTONE]"
                elif kind_enum == EventKind.CLAIM and payload.get("episode_id") in tombstoned_eps:
                    payload["quote"] = "[REDACTED BY TOMBSTONE]"
                    payload["value"] = "[REDACTED BY TOMBSTONE]"
                    if payload.get("context"):
                        payload["context"] = {}
            out.append(
                EventEnvelope(
                    event_id=r["event_id"],
                    kind=kind_enum,
                    payload=payload,
                    agent_id=r["agent_id"],
                    recorded_at=ensure_utc(r["recorded_at"]),
                    seq=int(r["seq"]),
                    origin=r["origin"],
                )
            )
        return out

    def get_event(self, event_id: str) -> EventEnvelope | None:
        with self._write_lock:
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

    def get_events_by_ids(self, event_ids: list[str]) -> dict[str, EventEnvelope]:
        """Fetch a specific set of events by event_id without scanning the full log."""
        unique_ids = list(dict.fromkeys(eid for eid in event_ids if eid))
        if not unique_ids:
            return {}
        out: dict[str, EventEnvelope] = {}
        with self._write_lock:
            for i in range(0, len(unique_ids), 500):
                chunk = unique_ids[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                rows = self.conn.execute(
                    f"SELECT event_id, kind, payload, agent_id, recorded_at, seq, origin FROM events WHERE event_id IN ({ph})",
                    chunk,
                ).fetchall()
                for r in rows:
                    out[r["event_id"]] = EventEnvelope(
                        event_id=r["event_id"],
                        kind=EventKind(r["kind"]),
                        payload=json.loads(r["payload"]),
                        agent_id=r["agent_id"],
                        recorded_at=ensure_utc(r["recorded_at"]),
                        seq=int(r["seq"]),
                        origin=r["origin"],
                    )
        return out

    def list_raw_events_by_kind(self, kind: EventKind | str) -> list[dict[str, Any]]:
        """Return raw event rows with parsed JSON payloads (no Pydantic validation)."""
        kind_val = kind.value if isinstance(kind, EventKind) else str(kind)
        with self._write_lock:
            rows = self.conn.execute(
                "SELECT event_id, kind, payload, agent_id, recorded_at, seq, origin FROM events WHERE kind = ? ORDER BY seq ASC, event_id ASC",
                (kind_val,),
            ).fetchall()
        return [
            {
                "event_id": r["event_id"],
                "kind": r["kind"],
                "payload": json.loads(r["payload"]),
                "agent_id": r["agent_id"],
                "recorded_at": r["recorded_at"],
                "seq": int(r["seq"]),
                "origin": r["origin"],
            }
            for r in rows
        ]

    def get_config_hash(self) -> str | None:
        with self._write_lock:
            row = self.conn.execute(
                "SELECT config_hash FROM partition_meta WHERE partition_key = '__global__'"
            ).fetchone()
            return str(row["config_hash"]) if row is not None else None

    def _set_config_hash_locked(self, config_hash: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO partition_meta(partition_key, config_hash) VALUES ('__global__', ?)",
            (config_hash,),
        )

    def get_indexed_claim_seq(self) -> int:
        with self._write_lock:
            row = self.conn.execute(
                "SELECT config_hash FROM partition_meta WHERE partition_key = '__claim_seq__'"
            ).fetchone()
            return int(row["config_hash"]) if row is not None else 0

    def _set_indexed_claim_seq_locked(self, max_seq: int) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO partition_meta(partition_key, config_hash) VALUES ('__claim_seq__', ?)",
            (str(int(max_seq)),),
        )

    def _upsert_fts_locked(self, rows: list[tuple[str, str]]) -> None:
        if not rows:
            return
        tbl = self._fts_table()
        cids = [cid for cid, _ in rows]
        for i in range(0, len(cids), 500):
            chunk = cids[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            self.conn.execute(f"DELETE FROM {tbl} WHERE claim_id IN ({ph})", chunk)
        self.conn.executemany(f"INSERT INTO {tbl}(claim_id, text) VALUES (?, ?)", rows)

    def _upsert_fts_diff_locked(self, rows: list[tuple[str, str]], existing_cids: set[str]) -> None:
        if not rows:
            return
        tbl = self._fts_table()
        to_insert = [(cid, txt) for cid, txt in rows if cid not in existing_cids]
        if to_insert:
            self.conn.executemany(f"INSERT INTO {tbl}(claim_id, text) VALUES (?, ?)", to_insert)

    def delete_fts_for_episode(self, episode_id: str) -> None:
        with self._write_lock:
            owns_tx = not self.conn.in_transaction
            if owns_tx:
                self.conn.execute("BEGIN IMMEDIATE")
            try:
                claim_ids: list[str] = []
                for r in self.conn.execute(
                    "SELECT event_id, payload FROM events WHERE kind = ?",
                    (EventKind.CLAIM.value,),
                ).fetchall():
                    p = json.loads(r["payload"])
                    if p.get("episode_id") == episode_id:
                        claim_ids.append(r["event_id"])
                if claim_ids:
                    tbl = self._fts_table()
                    for i in range(0, len(claim_ids), 500):
                        chunk = claim_ids[i : i + 500]
                        ph = ",".join("?" for _ in chunk)
                        self.conn.execute(f"DELETE FROM {tbl} WHERE claim_id IN ({ph})", chunk)
                if owns_tx:
                    self.conn.commit()
            except Exception:
                if owns_tx and self.conn.in_transaction:
                    self.conn.rollback()
                raise

    def search_fts(
        self,
        query: str,
        limit: int = 50,
        scope_where: tuple[str, Any] | None = None,
        statuses: tuple[str, ...] | list[str] | None = None,
    ) -> list[str]:
        if not query or not query.strip():
            return []
        words = re.findall(r"[a-z0-9_]+(?:[.-][a-z0-9_]+)*", query.lower())
        if not words:
            return []
        has_scope = bool(scope_where and scope_where[0] and scope_where[0] != "1=1")
        has_statuses = bool(statuses)
        status_vals = tuple(str(s) for s in statuses) if statuses else ()
        with self._write_lock:
            if self._has_fts5:
                fts_query = " OR ".join('"' + w.replace('"', '""') + '"' for w in words)
                if has_scope or has_statuses:
                    clauses = ["claim_fts MATCH ?"]
                    q_params: list[Any] = [fts_query]
                    if has_scope:
                        assert scope_where is not None
                        frag, s_params = scope_where
                        clauses.append(f"({frag})")
                        q_params.extend(s_params)
                    if has_statuses:
                        ph = ",".join("?" for _ in status_vals)
                        clauses.append(f"f.status IN ({ph})")
                        q_params.extend(status_vals)
                    q_params.append(int(limit))
                    rows = self.conn.execute(
                        f"SELECT claim_fts.claim_id FROM claim_fts "
                        f"JOIN facts AS f ON f.fact_id = claim_fts.claim_id "
                        f"WHERE {' AND '.join(clauses)} ORDER BY claim_fts.rank LIMIT ?",
                        q_params,
                    ).fetchall()
                else:
                    rows = self.conn.execute(
                        "SELECT claim_id FROM claim_fts WHERE claim_fts MATCH ? ORDER BY rank LIMIT ?",
                        (fts_query, int(limit)),
                    ).fetchall()
                return [str(r["claim_id"]) for r in rows]
            if has_scope or has_statuses:
                where = " OR ".join("LOWER(fts.text) LIKE ?" for _ in words)
                clauses = [f"({where})"]
                params: list[Any] = [f"%{t}%" for t in words]
                if has_scope:
                    assert scope_where is not None
                    frag, s_params = scope_where
                    clauses.append(f"({frag})")
                    params.extend(s_params)
                if has_statuses:
                    ph = ",".join("?" for _ in status_vals)
                    clauses.append(f"f.status IN ({ph})")
                    params.extend(status_vals)
                params.append(int(limit))
                rows = self.conn.execute(
                    f"SELECT fts.claim_id FROM claim_fts_fallback AS fts "
                    f"JOIN facts AS f ON f.fact_id = fts.claim_id "
                    f"WHERE {' AND '.join(clauses)} LIMIT ?",
                    params,
                ).fetchall()
            else:
                where = " OR ".join("LOWER(text) LIKE ?" for _ in words)
                params = [f"%{t}%" for t in words] + [int(limit)]
                rows = self.conn.execute(
                    f"SELECT claim_id FROM claim_fts_fallback WHERE {where} LIMIT ?",
                    params,
                ).fetchall()
            return [str(r["claim_id"]) for r in rows]

    def _clear_derived_tables(self) -> None:
        """Delete all derived rows without committing (caller owns the transaction)."""
        with self._write_lock:
            for tbl in ("facts", "fact_evidence", "edges", "decisions", "review_queue", "partition_meta", "claim_partitions", self._fts_table()):
                self.conn.execute(f"DELETE FROM {tbl}")

    def clear_derived_tables(self) -> None:
        """Delete all derived rows while preserving immutable events and recall_log."""
        with self._write_lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self._clear_derived_tables()
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def _clear_partition_locked(
        self,
        entity_id: str,
        predicate: str,
        extra_claim_ids: set[str] | None = None,
        clear_fts: bool = True,
    ) -> None:
        """Clear derived rows for a specific (entity_id, predicate) partition without committing."""
        fact_rows = self.conn.execute(
            "SELECT fact_id FROM facts WHERE entity_id = ? AND predicate = ?",
            (entity_id, predicate),
        ).fetchall()
        fact_ids = [r["fact_id"] for r in fact_rows]
        all_claim_ids: set[str] = set(fact_ids)
        if extra_claim_ids:
            all_claim_ids.update(extra_claim_ids)

        if fact_ids:
            for i in range(0, len(fact_ids), 500):
                chunk = fact_ids[i : i + 500]
                ph_f = ",".join("?" for _ in chunk)
                ev_rows = self.conn.execute(
                    f"SELECT claim_id FROM fact_evidence WHERE fact_id IN ({ph_f})",
                    chunk,
                ).fetchall()
                for er in ev_rows:
                    all_claim_ids.add(er["claim_id"])
                self.conn.execute(f"DELETE FROM fact_evidence WHERE fact_id IN ({ph_f})", chunk)
                # Restrict edge deletion to edges touching this partition's facts so
                # DEPENDS_ON edges between facts in *other* partitions survive; touching
                # DEPENDS_ON edges are deleted here to clear stale links and regenerated
                # by cascade.evaluate_dependencies across all affected partitions.
                self.conn.execute(f"DELETE FROM edges WHERE from_id IN ({ph_f})", chunk)
                self.conn.execute(f"DELETE FROM edges WHERE to_id IN ({ph_f})", chunk)

        if all_claim_ids:
            # Only purge rows whose claim_id actually belongs to this partition
            # (claim_partitions is keyed by claim_id); a blanket delete here would
            # wipe decisions/review items for claims in unrelated partitions.
            if extra_claim_ids:
                own_cids = sorted(extra_claim_ids | {r[0] for r in self.conn.execute(
                    f"SELECT claim_id FROM claim_partitions WHERE partition_key = ?",
                    (f"{entity_id}\x00{predicate}",),
                ).fetchall()})
            else:
                own_cids = sorted(all_claim_ids)
            if own_cids:
                has_rq = bool(self.conn.execute("SELECT 1 FROM review_queue LIMIT 1").fetchone())
                tbl = self._fts_table()
                for i in range(0, len(own_cids), 500):
                    chunk = own_cids[i : i + 500]
                    ph_c = ",".join("?" for _ in chunk)
                    self.conn.execute(f"DELETE FROM fact_evidence WHERE claim_id IN ({ph_c})", chunk)
                    self.conn.execute(f"DELETE FROM decisions WHERE claim_id IN ({ph_c})", chunk)
                    if has_rq:
                        self.conn.execute(f"DELETE FROM review_queue WHERE claim_id IN ({ph_c})", chunk)
                    if clear_fts:
                        self.conn.execute(f"DELETE FROM {tbl} WHERE claim_id IN ({ph_c})", chunk)

        self.conn.execute(
            "DELETE FROM facts WHERE entity_id = ? AND predicate = ?",
            (entity_id, predicate),
        )

    def clear_partition(self, entity_id: str, predicate: str) -> None:
        """Clear derived rows belonging to a specific (entity_id, predicate) partition."""
        with self._write_lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self._clear_partition_locked(entity_id, predicate)
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def log_recall(self, agent_id: str, fact_ids: list[str], at: datetime | str) -> None:
        if not fact_ids:
            return
        at_iso = iso_utc(at)
        with self._write_lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.executemany(
                    "INSERT INTO recall_log(agent_id, fact_id, at) VALUES (?, ?, ?)",
                    [(agent_id, fid, at_iso) for fid in fact_ids],
                )
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def was_recently_recalled(
        self,
        agent_id: str,
        fact_id: str,
        claim_recorded_at: datetime,
        window_hours: float,
    ) -> bool:
        cutoff = iso_utc(claim_recorded_at - timedelta(hours=window_hours))
        at_iso = iso_utc(claim_recorded_at)
        with self._write_lock:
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
        with self._write_lock:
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
        with self._write_lock:
            r = self.conn.execute("SELECT * FROM facts WHERE fact_id = ?", (fact_id,)).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["context"] = json.loads(d["context"])
        return d

    def list_evidence(self, fact_id: str | None = None) -> list[dict[str, Any]]:
        with self._write_lock:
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

    def list_evidence_for_facts(self, fact_ids: list[str]) -> list[dict[str, Any]]:
        unique_ids = list(dict.fromkeys(fid for fid in fact_ids if fid))
        if not unique_ids:
            return []
        out: list[dict[str, Any]] = []
        with self._write_lock:
            for i in range(0, len(unique_ids), 500):
                chunk = unique_ids[i : i + 500]
                ph = ",".join("?" for _ in chunk)
                rows = self.conn.execute(
                    f"SELECT * FROM fact_evidence WHERE fact_id IN ({ph}) ORDER BY fact_id ASC, claim_id ASC, relation ASC",
                    chunk,
                ).fetchall()
                out.extend(dict(r) for r in rows)
        return out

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
        with self._write_lock:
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
        with self._write_lock:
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
        with self._write_lock:
            rows = self.conn.execute("SELECT * FROM review_queue ORDER BY item_id ASC").fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d["detail"])
            out.append(d)
        return out

    def count_rejected_by_agent(self, agent_id: str) -> int:
        """Count REJECTED facts authored by agent_id in a single indexed SQL query."""
        with self._write_lock:
            row = self.conn.execute(
                "SELECT COUNT(*) FROM facts f JOIN events e ON f.episode_id = e.event_id "
                "WHERE f.status = 'REJECTED' AND e.agent_id = ?",
                (agent_id,),
            ).fetchone()
        return int(row[0]) if row else 0

    def save_runtime_schema(self, kind: str, name: str, spec: dict[str, Any]) -> None:
        """Persist a runtime-promoted predicate or entity alias for this database."""
        with self._write_lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO runtime_schema(kind, name, spec) VALUES (?, ?, ?)",
                (kind, name, json.dumps(spec, sort_keys=True)),
            )
            if not self.conn.in_transaction:
                self.conn.commit()

    def save_runtime_schema_batch(self, items: list[tuple[str, str, dict[str, Any]]]) -> None:
        """Persist multiple runtime_schema entries in a single transaction."""
        if not items:
            return
        with self._write_lock:
            owns_tx = not self.conn.in_transaction
            if owns_tx:
                self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.executemany(
                    "INSERT OR REPLACE INTO runtime_schema(kind, name, spec) VALUES (?, ?, ?)",
                    [(kind, name, json.dumps(spec, sort_keys=True)) for kind, name, spec in items],
                )
                if owns_tx:
                    self.conn.commit()
            except Exception:
                if owns_tx and self.conn.in_transaction:
                    self.conn.rollback()
                raise

    def list_runtime_schema(self) -> list[tuple[str, str, dict[str, Any]]]:
        with self._write_lock:
            rows = self.conn.execute("SELECT kind, name, spec FROM runtime_schema ORDER BY kind, name").fetchall()
        return [(str(r["kind"]), str(r["name"]), json.loads(r["spec"])) for r in rows]

    def get_code_manifest(self, rel_path: str) -> dict[str, Any] | None:
        """Return manifest record for an indexed codebase file, if present."""
        with self._write_lock:
            r = self.conn.execute(
                "SELECT * FROM code_index_manifest WHERE rel_path = ?",
                (rel_path,),
            ).fetchone()
        if r is None:
            return None
        d = dict(r)
        d["emitted_claims"] = json.loads(d.pop("emitted_claims_json"))
        return d

    def list_code_manifest(self, include_deleted: bool = False) -> list[dict[str, Any]]:
        """List all tracked files in the incremental codebase index manifest."""
        where = "" if include_deleted else "WHERE status = 'active'"
        with self._write_lock:
            rows = self.conn.execute(
                f"SELECT * FROM code_index_manifest {where} ORDER BY rel_path ASC"
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["emitted_claims"] = json.loads(d.pop("emitted_claims_json"))
            out.append(d)
        return out

    def upsert_code_manifest(
        self,
        rel_path: str,
        *,
        file_sha256: str,
        mtime_ns: int,
        size_bytes: int,
        file_type: str,
        last_indexed_at: str,
        last_valid_from: str,
        last_episode_id: str,
        emitted_claims: list[dict[str, Any]],
        last_commit: str | None = None,
        status: str = "active",
    ) -> None:
        """Insert or update incremental tracking metadata for an indexed source file."""
        payload_json = json.dumps(emitted_claims, sort_keys=True)
        with self._write_lock:
            owns_tx = not self.conn.in_transaction
            if owns_tx:
                self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    """
                    INSERT OR REPLACE INTO code_index_manifest(
                        rel_path, file_sha256, mtime_ns, size_bytes, file_type,
                        last_commit, last_indexed_at, last_valid_from,
                        last_episode_id, emitted_claims_json, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rel_path,
                        file_sha256,
                        int(mtime_ns),
                        int(size_bytes),
                        file_type,
                        last_commit,
                        last_indexed_at,
                        last_valid_from,
                        last_episode_id,
                        payload_json,
                        status,
                    ),
                )
                if owns_tx:
                    self.conn.commit()
            except Exception:
                if owns_tx and self.conn.in_transaction:
                    self.conn.rollback()
                raise

    def mark_code_manifest_deleted(
        self,
        rel_path: str,
        *,
        last_indexed_at: str,
        last_valid_from: str,
        last_episode_id: str,
        emitted_claims: list[dict[str, Any]] | None = None,
    ) -> None:
        """Mark a previously indexed file deleted in code_index_manifest."""
        with self._write_lock:
            owns_tx = not self.conn.in_transaction
            if owns_tx:
                self.conn.execute("BEGIN IMMEDIATE")
            try:
                if emitted_claims is not None:
                    self.conn.execute(
                        """
                        UPDATE code_index_manifest
                        SET status = 'deleted',
                            last_indexed_at = ?,
                            last_valid_from = ?,
                            last_episode_id = ?,
                            emitted_claims_json = ?
                        WHERE rel_path = ?
                        """,
                        (
                            last_indexed_at,
                            last_valid_from,
                            last_episode_id,
                            json.dumps(emitted_claims, sort_keys=True),
                            rel_path,
                        ),
                    )
                else:
                    self.conn.execute(
                        """
                        UPDATE code_index_manifest
                        SET status = 'deleted',
                            last_indexed_at = ?,
                            last_valid_from = ?,
                            last_episode_id = ?
                        WHERE rel_path = ?
                        """,
                        (last_indexed_at, last_valid_from, last_episode_id, rel_path),
                    )
                if owns_tx:
                    self.conn.commit()
            except Exception:
                if owns_tx and self.conn.in_transaction:
                    self.conn.rollback()
                raise

    def clear_code_manifest(self) -> None:
        """Clear incremental codebase manifest metadata."""
        with self._write_lock:
            owns_tx = not self.conn.in_transaction
            if owns_tx:
                self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute("DELETE FROM code_index_manifest")
                if owns_tx:
                    self.conn.commit()
            except Exception:
                if owns_tx and self.conn.in_transaction:
                    self.conn.rollback()
                raise

    def derived_state_hash(self) -> str:
        """Canonical hash of all derived tables for determinism and replay-equivalence checks."""
        with self._write_lock:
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
