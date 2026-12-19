"""Zero-SDK Supabase PostgREST + Auth adapter for MemoryMesh Cloud Sync (uses httpx)."""
from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import HTTPException


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_sync_token() -> tuple[str, str, str]:
    """Return (raw_token, prefix, sha256_hash)."""
    raw = "mm_tok_" + secrets.token_urlsafe(32)
    return raw, raw[:14], hash_token(raw)


class SupabaseCloudStore:
    """Thin httpx client for Supabase Auth + PostgREST (mm_tokens & mm_events)."""

    def __init__(
        self,
        url: str | None = None,
        service_role_key: str | None = None,
        anon_key: str | None = None,
        timeout: float = 15.0,
    ) -> None:
        self.url = (url or os.environ.get("SUPABASE_URL") or "").rstrip("/")
        self.service_role_key = service_role_key or os.environ.get("SUPABASE_SERVICE_ROLE_KEY") or ""
        self.anon_key = anon_key or os.environ.get("SUPABASE_ANON_KEY") or ""
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.url and self.service_role_key)

    def _admin_headers(self) -> dict[str, str]:
        return {
            "apikey": self.service_role_key,
            "Authorization": f"Bearer {self.service_role_key}",
            "Content-Type": "application/json",
            "Prefer": "return=representation",
        }

    def verify_jwt(self, jwt_token: str) -> dict[str, Any] | None:
        """Verify a Supabase user access JWT and return {'id', 'email'} or None."""
        if not self.configured or not jwt_token:
            return None
        try:
            r = httpx.get(
                f"{self.url}/auth/v1/user",
                headers={"apikey": self.anon_key or self.service_role_key, "Authorization": f"Bearer {jwt_token}"},
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=503, detail=f"Auth backend unavailable: {exc}") from exc
        if r.status_code != 200:
            return None
        data = r.json()
        return {"id": data.get("id"), "email": data.get("email")} if data.get("id") else None

    def resolve_sync_token(self, raw_token: str) -> dict[str, Any] | None:
        """Resolve an mm_tok_... personal sync token to {'user_id', 'label', 'id'}."""
        if not self.configured or not raw_token.startswith("mm_tok_"):
            return None
        th = hash_token(raw_token)
        try:
            r = httpx.get(
                f"{self.url}/rest/v1/mm_tokens",
                headers=self._admin_headers(),
                params={"token_hash": f"eq.{th}", "revoked_at": "is.null", "select": "id,user_id,label"},
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=503, detail=f"Auth backend unavailable: {exc}") from exc
        if r.status_code != 200:
            return None
        rows = r.json()
        if not rows:
            return None
        row = rows[0]
        # Update last_used_at asynchronously / best-effort
        try:
            httpx.patch(
                f"{self.url}/rest/v1/mm_tokens",
                headers=self._admin_headers(),
                params={"id": f"eq.{row['id']}"},
                json={"last_used_at": datetime.now(timezone.utc).isoformat()},
                timeout=5.0,
            )
        except Exception:
            pass
        return row

    def create_token(self, user_id: str, label: str = "Laptop") -> dict[str, Any]:
        raw, prefix, th = generate_sync_token()
        r = httpx.post(
            f"{self.url}/rest/v1/mm_tokens",
            headers=self._admin_headers(),
            json={"user_id": user_id, "label": label.strip() or "Laptop", "token_prefix": prefix, "token_hash": th},
            timeout=self.timeout,
        )
        r.raise_for_status()
        row = r.json()[0]
        return {
            "id": row["id"],
            "label": row["label"],
            "token_prefix": row["token_prefix"],
            "token": raw,
            "created_at": row["created_at"],
        }

    def list_tokens(self, user_id: str) -> list[dict[str, Any]]:
        r = httpx.get(
            f"{self.url}/rest/v1/mm_tokens",
            headers=self._admin_headers(),
            params={
                "user_id": f"eq.{user_id}",
                "revoked_at": "is.null",
                "select": "id,label,token_prefix,created_at,last_used_at",
                "order": "created_at.desc",
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json()

    def revoke_token(self, user_id: str, token_id: str) -> bool:
        r = httpx.patch(
            f"{self.url}/rest/v1/mm_tokens",
            headers=self._admin_headers(),
            params={"id": f"eq.{token_id}", "user_id": f"eq.{user_id}"},
            json={"revoked_at": datetime.now(timezone.utc).isoformat()},
            timeout=self.timeout,
        )
        if r.status_code == 200:
            try:
                return bool(r.json())
            except ValueError:
                return False
        return r.status_code == 204

    def fetch_events(self, user_id: str, since_iso: str | None = None, page_size: int = 1000) -> list[dict[str, Any]]:
        """Fetch all user events from Supabase PostgREST with offset pagination."""
        all_rows: list[dict[str, Any]] = []
        offset = 0
        limit = max(1, int(page_size))
        while True:
            params: dict[str, str] = {
                "user_id": f"eq.{user_id}",
                "select": "event_id,kind,payload,agent_id,recorded_at,origin",
                "order": "recorded_at.asc,event_id.asc",
                "limit": str(limit),
                "offset": str(offset),
            }
            if since_iso:
                params["recorded_at"] = f"gt.{since_iso}"
            r = httpx.get(
                f"{self.url}/rest/v1/mm_events",
                headers=self._admin_headers(),
                params=params,
                timeout=self.timeout,
            )
            r.raise_for_status()
            page = r.json()
            if not page:
                break
            all_rows.extend(page)
            if len(page) < limit:
                break
            offset += len(page)
        return all_rows

    def upsert_events(self, user_id: str, events: list[dict[str, Any]], batch_size: int = 500) -> int:
        """Upsert events into Supabase PostgREST in bounded batches, ignoring duplicates."""
        if not events:
            return 0
        total_inserted = 0
        step = max(1, int(batch_size))
        headers = {**self._admin_headers(), "Prefer": "resolution=ignore-duplicates,return=representation"}
        for i in range(0, len(events), step):
            chunk = events[i : i + step]
            rows = [
                {
                    "user_id": user_id,
                    "event_id": str(ev["event_id"]),
                    "kind": str(ev["kind"]),
                    "payload": ev["payload"],
                    "agent_id": str(ev.get("agent_id") or "sync"),
                    "recorded_at": str(ev["recorded_at"]),
                    "origin": str(ev.get("origin") or "cloud"),
                }
                for ev in chunk
            ]
            r = httpx.post(f"{self.url}/rest/v1/mm_events", headers=headers, json=rows, timeout=self.timeout)
            r.raise_for_status()
            total_inserted += len(r.json())
        return total_inserted

    def fetch_tombstoned_episodes(self, user_id: str) -> set[str]:
        """Return all tombstoned episode_ids currently stored for a user."""
        if not self.configured:
            return set()
        r = httpx.get(
            f"{self.url}/rest/v1/mm_events",
            headers=self._admin_headers(),
            params={
                "user_id": f"eq.{user_id}",
                "kind": "eq.TOMBSTONE",
                "select": "payload",
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        out: set[str] = set()
        for row in r.json():
            pl = row.get("payload")
            if isinstance(pl, dict) and pl.get("episode_id"):
                out.add(str(pl["episode_id"]))
        return out

    def scrub_tombstoned_blobs(self, user_id: str, episode_ids: set[str]) -> int:
        """Physically strip _blobs and inline PII from persisted mm_events rows for tombstoned episodes."""
        if not self.configured or not episode_ids:
            return 0
        rows = self.fetch_events(user_id)
        scrubbed = 0
        for ev in rows:
            kind_str = str(ev.get("kind") or "")
            pl = dict(ev["payload"] if isinstance(ev["payload"], dict) else {})
            ep_ref = str(ev.get("event_id") or "") if kind_str == "EPISODE" else str(pl.get("episode_id") or "")
            if ep_ref not in episode_ids:
                continue
            dirty = False
            if "_blobs" in pl:
                pl.pop("_blobs", None)
                dirty = True
            if kind_str == "EPISODE" and "raw_text" in pl and pl["raw_text"] != "[REDACTED BY TOMBSTONE]":
                pl["raw_text"] = "[REDACTED BY TOMBSTONE]"
                dirty = True
            elif kind_str == "CLAIM":
                if "quote" in pl and pl["quote"] != "[REDACTED BY TOMBSTONE]":
                    pl["quote"] = "[REDACTED BY TOMBSTONE]"
                    dirty = True
                if "value" in pl and pl["value"] != "[REDACTED BY TOMBSTONE]":
                    pl["value"] = "[REDACTED BY TOMBSTONE]"
                    dirty = True
                if "context" in pl and pl["context"]:
                    pl.pop("context", None)
                    dirty = True
            if not dirty:
                continue
            r = httpx.patch(
                f"{self.url}/rest/v1/mm_events",
                headers=self._admin_headers(),
                params={"user_id": f"eq.{user_id}", "event_id": f"eq.{ev['event_id']}"},
                json={"payload": pl},
                timeout=self.timeout,
            )
            r.raise_for_status()
            scrubbed += 1
        return scrubbed
