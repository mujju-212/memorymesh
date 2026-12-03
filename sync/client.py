"""Replica sync client pushing local events and pulling hub events (PRD §12)."""

from __future__ import annotations

from typing import Any

import httpx

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, iso_utc
from memorymesh.sync.hub import redact_tombstoned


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
              last_pulled_seq INTEGER NOT NULL DEFAULT 0
            )
            """
        )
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

    def push(self) -> dict[str, Any]:
        pushed_rows = self.mm.store.conn.execute(
            "SELECT event_id FROM pushed_events WHERE hub_url = ?",
            (self.hub_url,),
        ).fetchall()
        already_pushed = {r["event_id"] for r in pushed_rows}

        to_send = []
        for ev in self.mm.store.get_events():
            if ev.event_id in already_pushed:
                continue
            to_send.append(
                {
                    "event_id": ev.event_id,
                    "kind": ev.kind.value,
                    "payload": ev.payload,
                    "agent_id": ev.agent_id,
                    "recorded_at": iso_utc(ev.recorded_at),
                }
            )

        if not to_send:
            return {"accepted_ids": [], "duplicate_ids": [], "rejected": []}

        resp = self.client.post(
            f"{self.hub_url}/v1/push",
            json={"agent_id": self.agent_id, "events": to_send},
            headers=self._headers(),
        )
        resp.raise_for_status()
        data = resp.json()

        mark_ids = set(data.get("accepted_ids", [])) | set(data.get("duplicate_ids", []))
        if mark_ids:
            self.mm.store.conn.executemany(
                "INSERT OR IGNORE INTO pushed_events(hub_url, event_id) VALUES (?, ?)",
                [(self.hub_url, eid) for eid in mark_ids],
            )
            self.mm.store.conn.commit()
        return data

    def pull(self) -> dict[str, Any]:
        since = self._last_pulled_seq()
        resp = self.client.get(
            f"{self.hub_url}/v1/pull",
            params={"since": since},
            headers=self._headers(),
        )
        resp.raise_for_status()
        data = resp.json()

        policy_mismatch = data.get("policy_version") != self.mm.cfg.policy_version
        if policy_mismatch:
            # Do not ingest events under a different policy: never append or
            # replay, and leave the sync cursor untouched.
            return {
                "pulled_total": 0,
                "new_events": 0,
                "latest_seq": since,
                "policy_mismatch": True,
                "policy_version": data.get("policy_version"),
            }

        new_count = 0
        for raw_ev in redact_tombstoned(data.get("events", [])):
            _, is_dup = self.mm.store.append_event(
                kind=EventKind(raw_ev["kind"]),
                payload=raw_ev["payload"],
                agent_id=raw_ev["agent_id"],
                recorded_at=raw_ev["recorded_at"],
                origin=f"hub:{self.hub_url}",
            )
            self.mm.store.conn.execute(
                "INSERT OR IGNORE INTO pushed_events(hub_url, event_id) VALUES (?, ?)",
                (self.hub_url, raw_ev["event_id"]),
            )
            if not is_dup:
                new_count += 1

        self.mm.store.conn.commit()
        if new_count > 0:
            self.mm.replay()

        latest = int(data.get("latest_seq", since))
        if latest > since:
            self._set_last_pulled_seq(latest)

        return {
            "pulled_total": len(data.get("events", [])),
            "new_events": new_count,
            "latest_seq": latest,
            "policy_mismatch": policy_mismatch,
        }

    def sync(self) -> dict[str, Any]:
        push_res = self.push()
        pull_res = self.pull()
        return {"push": push_res, "pull": pull_res}
