"""Deterministic canonical JSON serialization and SHA-256 content hashing (PRD §4.3)."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel

from memorymesh.core.events import EventKind, iso_utc


def _to_canonical_obj(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return _to_canonical_obj(value.model_dump(mode="python"))
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return iso_utc(value)
    if isinstance(value, dict):
        return {str(k): _to_canonical_obj(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_to_canonical_obj(item) for item in value]
    if isinstance(value, float):
        return round(value, 10)
    return value


def canonical_json(data: Any) -> str:
    """Produce stable JSON string with sorted keys and UTC timestamps."""
    return json.dumps(_to_canonical_obj(data), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_text(text: str) -> str:
    """Return 64-char hex SHA-256 of UTF-8 text."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_hex(data: Any) -> str:
    """Return 64-char hex SHA-256 of canonical representation."""
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def compute_event_id(kind: EventKind | str, payload: dict[str, Any]) -> str:
    """Content-addressed event ID excluding recorded_at, seq, and self-id fields (PRD §4.3)."""
    kind_val = kind.value if isinstance(kind, EventKind) else str(kind)
    semantic = dict(payload)
    # Strip non-semantic / local transport / self-id keys so duplicate submissions deduplicate
    for strip_key in (
        "recorded_at",
        "seq",
        "origin",
        "episode_id" if kind_val == "EPISODE" else "",
        "claim_id" if kind_val == "CLAIM" else "",
        "resolution_id" if kind_val == "RESOLUTION" else "",
        "retraction_id" if kind_val == "RETRACTION" else "",
        "tombstone_id" if kind_val == "TOMBSTONE" else "",
        "verdict_id" if kind_val == "VERDICT" else "",
    ):
        if strip_key:
            semantic.pop(strip_key, None)

    # Normalize inline text vs blob hash so event_id is identical either way (TRD D4)
    if kind_val == "EPISODE" and "raw_text" in semantic:
        raw_text = semantic.pop("raw_text")
        if raw_text is not None and not semantic.get("content_sha256"):
            semantic["content_sha256"] = sha256_text(str(raw_text))
    elif kind_val == "CLAIM":
        if "quote" in semantic:
            quote = semantic.pop("quote")
            if quote is not None and not semantic.get("quote_sha256"):
                semantic["quote_sha256"] = sha256_text(str(quote))
        if "value" in semantic:
            val = semantic.pop("value")
            if val is not None and not semantic.get("value_sha256"):
                semantic["value_sha256"] = sha256_text(str(val))
        if "context" in semantic:
            ctx = semantic.get("context")
            if isinstance(ctx, dict) and ctx:
                semantic.pop("context", None)
                if not semantic.get("context_sha256"):
                    semantic["context_sha256"] = sha256_text(canonical_json(ctx))
            elif semantic.get("context_sha256"):
                semantic.pop("context", None)

    return sha256_hex({"kind": kind_val, "payload": semantic})


def compute_policy_version(config_bundle: dict[str, Any]) -> str:
    """Hash policy configuration files for version tracking."""
    return sha256_hex(config_bundle)[:16]
