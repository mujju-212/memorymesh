"""Proactive alert & webhook dispatcher for disputes, cascades, and quarantines."""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any, Callable

import httpx

logger = logging.getLogger(__name__)


class AlertDispatcher:
    """Dispatches deduplicated alerts when conflicts, cascades, or quarantines occur.

    Supports both in-process Python callbacks (for testing / custom integrations)
    and optional HTTP webhooks (Slack-compatible JSON payload via ``MEMORYMESH_WEBHOOK_URL``).
    Failures are isolated so a broken webhook never blocks memory writes.
    """

    def __init__(
        self,
        webhook_url: str | None = None,
        callbacks: list[Callable[[dict[str, Any]], None]] | None = None,
        timeout: float = 3.0,
    ) -> None:
        self.webhook_url = webhook_url if webhook_url is not None else os.environ.get("MEMORYMESH_WEBHOOK_URL")
        self.callbacks: list[Callable[[dict[str, Any]], None]] = list(callbacks or [])
        self.timeout = timeout
        self._seen_keys: set[str] = set()
        self.history: list[dict[str, Any]] = []

    def emit(self, event_type: str, dedup_key: str, payload: dict[str, Any]) -> bool:
        """Emit an alert if not already emitted for ``dedup_key``. Returns True if sent."""
        key = f"{event_type}:{dedup_key}"
        if key in self._seen_keys:
            return False
        self._seen_keys.add(key)

        alert = {
            "event": event_type,
            "dedup_key": dedup_key,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "payload": payload,
            # Slack/Discord-compatible summary line
            "text": self._format_text(event_type, payload),
        }
        self.history.append(alert)

        for cb in self.callbacks:
            try:
                cb(alert)
            except Exception as exc:  # pragma: no cover - defensive isolation
                logger.warning("Alert callback failed for %s: %s", key, exc)

        if self.webhook_url:
            try:
                httpx.post(self.webhook_url, json=alert, timeout=self.timeout)
            except Exception as exc:  # pragma: no cover - defensive isolation
                logger.warning("Alert webhook POST failed for %s: %s", key, exc)

        return True

    @staticmethod
    def _format_text(event_type: str, payload: dict[str, Any]) -> str:
        entity = payload.get("entity_id") or payload.get("entity") or "unknown"
        pred = payload.get("predicate") or "unknown"
        val = payload.get("value") or ""
        if event_type == "DISPUTE_OPENED":
            return f"[MemoryMesh DISPUTE] {entity}.{pred} has conflicting claims (latest={val!r})."
        if event_type == "CASCADE_INVALIDATED":
            reason = payload.get("status_reason") or payload.get("reason") or "premise changed"
            return f"[MemoryMesh CASCADE] {entity}.{pred}={val!r} invalidated ({reason})."
        if event_type == "SOURCE_QUARANTINED":
            reason = payload.get("status_reason") or "untrusted source"
            return f"[MemoryMesh QUARANTINED] Blocked {entity}.{pred}={val!r} ({reason})."
        return f"[MemoryMesh {event_type}] {entity}.{pred}={val!r}"
