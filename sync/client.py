"""Replica sync client pushing local events and pulling hub events (PRD §12)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

import httpx

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, iso_utc
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.sync.hub import REDACTED, redact_tombstoned


class SyncClient:
    """Set-union push/pull client against a MemoryMesh hub."""

    def __init__(
        self,
        mm: MemoryMesh,
        hub_url: str,
        agent_id: str,
        token: str | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.mm = mm
        self.hub_url = hub_url.rstrip("/")
        self.agent_id = agent_id
        self.token = token
        self._owns_client = client is None
        self.client = client or httpx.Client(base_url=self.hub_url, timeout=15.0)
        self._ensure_sync_tables()

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def _ensure_sync_tables(self) -> None:
        self.mm.store.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sync_state (
              hub_url TEXT PRIMARY KEY,
              last_pulled_seq INTEGER NOT NULL DEFAULT 0,
              last_pulled_cursor TEXT
            )
            """
        )
        try:
            self.mm.store.conn.execute(
                "ALTER TABLE sync_state ADD COLUMN last_pulled_cursor TEXT"
            )
        except sqlite3.OperationalError:
            pass
        self.mm.store.conn.execute(
            """
            CREATE TABLE IF NOT EXISTS pushed_events (
              hub_url TEXT NOT NULL,
              event_id TEXT NOT NULL,
              PRIMARY KEY (hub_url, event_id)
            )
            """
        )
        self.mm.store.conn.commit()

    def _headers(self) -> dict[str, str]:
        hdrs = {"X-Agent-Id": self.agent_id}
        if self.token:
            hdrs["Authorization"] = f"Bearer {self.token}"
        return hdrs

    def _last_pulled_seq(self) -> int:
        row = self.mm.store.conn.execute(
            "SELECT last_pulled_seq FROM sync_state WHERE hub_url = ?",
            (self.hub_url,),
        ).fetchone()
        return int(row["last_pulled_seq"]) if row else 0

    def _set_last_pulled_seq(self, seq: int) -> None:
        self.mm.store.conn.execute(
            """
            INSERT INTO sync_state(hub_url, last_pulled_seq) VALUES (?, ?)
            ON CONFLICT(hub_url) DO UPDATE SET last_pulled_seq = excluded.last_pulled_seq
            """,
            (self.hub_url, seq),
        )
        self.mm.store.conn.commit()

    def _last_pulled_cursor(self) -> str | None:
        row = self.mm.store.conn.execute(
            "SELECT last_pulled_cursor FROM sync_state WHERE hub_url = ?",
            (self.hub_url,),
        ).fetchone()
        val = row["last_pulled_cursor"] if row else None
        return str(val).strip() if isinstance(val, str) and val.strip() else None

    def _set_last_pulled_cursor(self, cursor: str) -> None:
        self.mm.store.conn.execute(
            """
            INSERT INTO sync_state(hub_url, last_pulled_seq, last_pulled_cursor) VALUES (?, 0, ?)
            ON CONFLICT(hub_url) DO UPDATE SET last_pulled_cursor = excluded.last_pulled_cursor
            """,
            (self.hub_url, cursor),
        )
        self.mm.store.conn.commit()

    def push(self) -> dict[str, Any]:
        pushed_rows = self.mm.store.conn.execute(
            "SELECT event_id FROM pushed_events WHERE hub_url = ?",
            (self.hub_url,),
        ).fetchall()
        already_pushed = {r["event_id"] for r in pushed_rows}

        all_events = self.mm.store.get_events()
        tombstoned_episodes = {
            str(ev.payload["episode_id"])
            for ev in all_events
            if ev.kind == EventKind.TOMBSTONE and ev.payload.get("episode_id")
        }

        to_send = []
        for ev in all_events:
            if ev.event_id in already_pushed:
                continue
            ev_blobs: dict[str, str] = {}
            if ev.kind == EventKind.EPISODE and ev.event_id not in tombstoned_episodes:
                c_sha = ev.payload.get("content_sha256")
                if c_sha:
                    content = self.mm.store.get_blob(c_sha)
                    if content is not None:
                        ev_blobs[c_sha] = content
            elif ev.kind == EventKind.CLAIM and str(ev.payload.get("episode_id", "")) not in tombstoned_episodes:
                for h_key in ("quote_sha256", "value_sha256", "context_sha256"):
                    h = ev.payload.get(h_key)
                    if h:
                        content = self.mm.store.get_blob(h)
                        if content is not None:
                            ev_blobs[h] = content

            item: dict[str, Any] = {
                "event_id": ev.event_id,
                "kind": ev.kind.value,
                "payload": ev.payload,
                "agent_id": ev.agent_id,
                "recorded_at": iso_utc(ev.recorded_at),
            }
            if ev_blobs:
                item["blobs"] = ev_blobs
            to_send.append(item)

        if not to_send:
            return {"accepted_ids": [], "duplicate_ids": [], "rejected": [], "chunks_sent": 0}

        max_events = 100
        max_bytes = 1_500_000
        chunks: list[list[dict[str, Any]]] = []
        current_chunk: list[dict[str, Any]] = []
        current_bytes = 0
        for item in to_send:
            item_bytes = len(json.dumps(item).encode("utf-8"))
            if current_chunk and (len(current_chunk) >= max_events or current_bytes + item_bytes > max_bytes):
                chunks.append(current_chunk)
                current_chunk = []
                current_bytes = 0
            current_chunk.append(item)
            current_bytes += item_bytes
            if item_bytes > max_bytes and len(current_chunk) == 1:
                chunks.append(current_chunk)
                current_chunk = []
                current_bytes = 0
        if current_chunk:
            chunks.append(current_chunk)

        accepted_ids: list[str] = []
        duplicate_ids: list[str] = []
        rejected: list[dict[str, Any]] = []
        chunks_sent = 0

        for chunk in chunks:
            resp = self.client.post(
                f"{self.hub_url}/v1/push",
                json={"agent_id": self.agent_id, "events": chunk},
                headers=self._headers(),
            )
            resp.raise_for_status()
            data = resp.json()
            chunks_sent += 1

            chunk_accepted = list(data.get("accepted_ids", []))
            chunk_duplicate = list(data.get("duplicate_ids", []))
            chunk_rejected = list(data.get("rejected", []))
            accepted_ids.extend(chunk_accepted)
            duplicate_ids.extend(chunk_duplicate)
            rejected.extend(chunk_rejected)

            mark_ids = set(chunk_accepted) | set(chunk_duplicate)
            if mark_ids:
                with self.mm.store._write_lock:
                    self.mm.store.conn.executemany(
                        "INSERT OR IGNORE INTO pushed_events(hub_url, event_id) VALUES (?, ?)",
                        [(self.hub_url, eid) for eid in mark_ids],
                    )
                    self.mm.store.conn.commit()

        result: dict[str, Any] = {
            "accepted_ids": accepted_ids,
            "duplicate_ids": duplicate_ids,
            "rejected": rejected,
            "chunks_sent": chunks_sent,
        }
        sent_kinds = {item["event_id"]: item["kind"] for item in to_send}
        admin_kinds = {
            EventKind.TOMBSTONE.value,
            EventKind.RESOLUTION.value,
            EventKind.RETRACTION.value,
            EventKind.VERDICT.value,
        }
        blocked_admin = [
            r for r in rejected
            if sent_kinds.get(r.get("event_id")) in admin_kinds
            and r.get("reason") in {"agent_spoof", "admin_required"}
        ]
        if blocked_admin:
            result["admin_sync_hint"] = (
                f"{len(blocked_admin)} local admin event(s) require an authorized admin token "
                "(e.g. admin@local) or solo bearer token to push to this Hub."
            )
        return result

    def pull(self, *, max_pages: int = 50) -> dict[str, Any]:
        since = self._last_pulled_seq()
        cursor = self._last_pulled_cursor()
        total_pulled = 0
        total_new = 0
        any_tombstones = False
        latest = since
        policy_mismatch = False
        mismatched_policy_version: Any = None
        pages = 0

        for _ in range(max(1, max_pages)):
            pages += 1
            prev_cursor = cursor
            params: dict[str, Any] = {"since": cursor} if cursor else {"since": since}
            resp = self.client.get(
                f"{self.hub_url}/v1/pull",
                params=params,
                headers=self._headers(),
            )
            resp.raise_for_status()
            data = resp.json()

            if data.get("policy_version") != self.mm.cfg.policy_version:
                # Do not ingest events under a different policy: never append or
                # replay, and leave the sync cursor untouched for this page.
                policy_mismatch = True
                mismatched_policy_version = data.get("policy_version")
                break

            pulled_events = redact_tombstoned(data.get("events", []))
            pulled_blobs = data.get("blobs") or {}

            tombstoned_episodes: set[str] = {
                str(ev.payload["episode_id"])
                for ev in self.mm.store.get_events(kinds=[EventKind.TOMBSTONE])
                if ev.payload.get("episode_id")
            }
            pulled_tombstones: set[str] = set()
            for raw_ev in pulled_events:
                if raw_ev.get("kind") == EventKind.TOMBSTONE.value:
                    ep_id = (raw_ev.get("payload") or {}).get("episode_id")
                    if ep_id:
                        ep_str = str(ep_id)
                        tombstoned_episodes.add(ep_str)
                        pulled_tombstones.add(ep_str)

            tombstoned_hashes: set[str] = set()
            live_hashes: set[str] = set()
            for raw_ev in pulled_events:
                kind_str = raw_ev.get("kind")
                payload = raw_ev.get("payload") or {}
                if kind_str == EventKind.EPISODE.value:
                    h = payload.get("content_sha256")
                    if h:
                        if raw_ev.get("event_id") in tombstoned_episodes:
                            tombstoned_hashes.add(h)
                        else:
                            live_hashes.add(h)
                elif kind_str == EventKind.CLAIM.value:
                    for h_key in ("quote_sha256", "value_sha256", "context_sha256"):
                        h = payload.get(h_key)
                        if h:
                            if str(payload.get("episode_id", "")) in tombstoned_episodes:
                                tombstoned_hashes.add(h)
                            else:
                                live_hashes.add(h)
            for ev in self.mm.store.get_events(kinds=[EventKind.EPISODE, EventKind.CLAIM]):
                if ev.kind == EventKind.EPISODE:
                    h = ev.payload.get("content_sha256")
                    if h and ev.event_id not in tombstoned_episodes:
                        live_hashes.add(h)
                elif ev.kind == EventKind.CLAIM:
                    for h_key in ("quote_sha256", "value_sha256", "context_sha256"):
                        h = ev.payload.get(h_key)
                        if h and str(ev.payload.get("episode_id", "")) not in tombstoned_episodes:
                            live_hashes.add(h)

            skip_hashes = tombstoned_hashes - live_hashes
            safe_blobs = (
                {k: v for k, v in pulled_blobs.items() if k not in skip_hashes}
                if isinstance(pulled_blobs, dict)
                else {}
            )
            # Verify all pulled blob digests and event_id hashes before mutating local state.
            for b_sha, b_content in safe_blobs.items():
                if not isinstance(b_sha, str) or not isinstance(b_content, str) or sha256_text(b_content) != b_sha:
                    raise ValueError(f"Pulled blob hash mismatch for {b_sha!r}")

            validated_events: list[tuple[EventKind, dict[str, Any], dict[str, Any]]] = []
            for raw_ev in pulled_events:
                kind_enum = EventKind(raw_ev["kind"])
                raw_payload = raw_ev["payload"]
                if not isinstance(raw_payload, dict):
                    raise ValueError(f"Pulled event {raw_ev.get('event_id')!r} has non-dict payload")
                payload = dict(raw_payload)
                inline_blobs = payload.pop("_blobs", None)
                if isinstance(inline_blobs, dict):
                    ev_ep_ref = (
                        str(raw_ev.get("event_id") or "")
                        if kind_enum == EventKind.EPISODE
                        else str(payload.get("episode_id") or "")
                    )
                    if ev_ep_ref not in tombstoned_episodes:
                        for b_sha, b_content in inline_blobs.items():
                            if b_sha in skip_hashes or b_sha in safe_blobs:
                                continue
                            if not isinstance(b_sha, str) or not isinstance(b_content, str) or sha256_text(b_content) != b_sha:
                                raise ValueError(f"Pulled blob hash mismatch for {b_sha!r}")
                            safe_blobs[b_sha] = b_content
                is_redacted_tombstone = (
                    (
                        kind_enum == EventKind.EPISODE
                        and raw_ev.get("event_id") in tombstoned_episodes
                        and payload.get("raw_text") == REDACTED
                    )
                    or (
                        kind_enum == EventKind.CLAIM
                        and str(payload.get("episode_id", "")) in tombstoned_episodes
                        and payload.get("quote") == REDACTED
                    )
                )
                if not is_redacted_tombstone:
                    expected_id = compute_event_id(kind_enum, payload)
                    if raw_ev["event_id"] != expected_id:
                        raise ValueError(
                            f"Pulled event hash mismatch: expected {expected_id}, got {raw_ev['event_id']}"
                        )
                validated_events.append((kind_enum, payload, raw_ev))

            page_latest = int(data.get("latest_seq", since))
            new_count = 0
            with self.mm.store._write_lock:
                self.mm.store.conn.execute("BEGIN IMMEDIATE")
                try:
                    if safe_blobs:
                        self.mm.store._put_blobs_locked(safe_blobs)

                    for kind_enum, payload, raw_ev in validated_events:
                        ev_blobs: dict[str, str] = {}
                        if kind_enum == EventKind.EPISODE and raw_ev["event_id"] not in tombstoned_episodes:
                            c_sha = payload.get("content_sha256")
                            if c_sha and c_sha in safe_blobs:
                                ev_blobs[c_sha] = safe_blobs[c_sha]
                        elif kind_enum == EventKind.CLAIM and str(payload.get("episode_id", "")) not in tombstoned_episodes:
                            for h_key in ("quote_sha256", "value_sha256", "context_sha256"):
                                h = payload.get(h_key)
                                if h and h in safe_blobs:
                                    ev_blobs[h] = safe_blobs[h]

                        _, is_dup = self.mm.store.append_event(
                            kind=kind_enum,
                            payload=payload,
                            agent_id=raw_ev["agent_id"],
                            recorded_at=raw_ev["recorded_at"],
                            origin=f"hub:{self.hub_url}",
                            blobs=ev_blobs or None,
                            preserve_event_id=raw_ev["event_id"],
                        )
                        self.mm.store.conn.execute(
                            "INSERT OR IGNORE INTO pushed_events(hub_url, event_id) VALUES (?, ?)",
                            (self.hub_url, raw_ev["event_id"]),
                        )
                        if not is_dup:
                            new_count += 1

                    for ep_id in pulled_tombstones:
                        self.mm.store.delete_blobs_for_episode(ep_id)
                        self.mm.store.delete_fts_for_episode(ep_id)

                    if page_latest > since:
                        self.mm.store.conn.execute(
                            """
                            INSERT INTO sync_state(hub_url, last_pulled_seq) VALUES (?, ?)
                            ON CONFLICT(hub_url) DO UPDATE SET last_pulled_seq = excluded.last_pulled_seq
                            """,
                            (self.hub_url, page_latest),
                        )
                        since = page_latest
                    self.mm.store.conn.commit()
                except Exception:
                    if self.mm.store.conn.in_transaction:
                        self.mm.store.conn.rollback()
                    raise

            latest = max(latest, page_latest)
            total_pulled += len(pulled_events)
            total_new += new_count
            if pulled_tombstones:
                any_tombstones = True

            raw_next = data.get("next_cursor")
            next_cursor = raw_next.strip() if isinstance(raw_next, str) and raw_next.strip() else None
            if next_cursor:
                self._set_last_pulled_cursor(next_cursor)
                if data.get("has_more") is False or not pulled_events or next_cursor == prev_cursor:
                    break
                cursor = next_cursor
            else:
                break

        if total_new > 0:
            self.mm.replay()
        if any_tombstones:
            self.mm.store.scrub_wal_and_vacuum()

        if policy_mismatch:
            return {
                "pulled_total": total_pulled,
                "new_events": total_new,
                "latest_seq": latest,
                "policy_mismatch": True,
                "policy_version": mismatched_policy_version,
            }

        return {
            "pulled_total": total_pulled,
            "new_events": total_new,
            "latest_seq": latest,
            "policy_mismatch": False,
            "pages": pages,
        }

    def sync(self) -> dict[str, Any]:
        push_res = self.push()
        pull_res = self.pull()
        return {"push": push_res, "pull": pull_res}
