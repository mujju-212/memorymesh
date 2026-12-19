"""Fail-safe automatic hub sync helpers for session and git lifecycle hooks."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import httpx

from memorymesh.cli_cloud import read_hub_token, read_hub_url
from memorymesh.core.engine import MemoryMesh
from memorymesh.sync.client import SyncClient

_DISABLED_VALUES = frozenset({"0", "false", "off", "no"})


def _is_auto_sync_disabled() -> bool:
    raw = os.environ.get("MEMORYMESH_AUTO_SYNC", "")
    return raw.strip().lower() in _DISABLED_VALUES


def resolve_hub_config(ws_mm_dir: Path | None = None) -> tuple[str | None, str | None]:
    """Resolve (hub_url, token) for automatic sync, respecting MEMORYMESH_AUTO_SYNC=0."""
    if _is_auto_sync_disabled():
        return None, None

    hub_url = os.environ.get("MEMORYMESH_HUB_URL", "").strip() or None
    if not hub_url and ws_mm_dir is not None:
        try:
            cand = read_hub_url(ws_mm_dir)
            hub_url = cand.strip() if isinstance(cand, str) and cand.strip() else None
        except Exception:
            hub_url = None

    if not hub_url:
        return None, None

    token = os.environ.get("MEMORYMESH_HUB_TOKEN", "").strip() or None
    if not token:
        try:
            cand_tok = read_hub_token()
            token = cand_tok.strip() if isinstance(cand_tok, str) and cand_tok.strip() else None
        except Exception:
            token = None
    return hub_url, token


def auto_sync(
    db_path: str | Path,
    *,
    direction: Literal["pull", "push", "both"] = "both",
    agent_id: str | None = None,
    ws_mm_dir: Path | None = None,
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Fail-safe hub sync for hooks. Never raises; returns status in {'disabled', 'ok', 'error'}."""
    hub_url, token = resolve_hub_config(ws_mm_dir=ws_mm_dir)
    if not hub_url:
        return {"status": "disabled", "direction": direction}

    if direction not in ("pull", "push", "both"):
        return {"status": "error", "direction": direction, "error": f"Invalid direction: {direction!r}"}

    eff_agent = agent_id or os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@local")
    mm: MemoryMesh | None = None
    http_client: httpx.Client | None = None
    try:
        mm = MemoryMesh(db_path=str(db_path))
        http_client = httpx.Client(timeout=timeout)
        client = SyncClient(
            mm,
            hub_url=hub_url,
            agent_id=eff_agent,
            token=token,
            client=http_client,
        )
        result: dict[str, Any] = {}
        if direction in ("pull", "both"):
            result["pull"] = client.pull()
        if direction in ("push", "both"):
            result["push"] = client.push()
        return {
            "status": "ok",
            "direction": direction,
            "hub_url": hub_url,
            "result": result,
        }
    except Exception as exc:
        return {
            "status": "error",
            "direction": direction,
            "hub_url": hub_url,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if http_client is not None:
            try:
                http_client.close()
            except Exception:
                pass
        if mm is not None:
            try:
                mm.close()
            except Exception:
                pass
