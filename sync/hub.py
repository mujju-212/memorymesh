"""FastAPI hub service for MemoryMesh set-union event sync (PRD §12)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import (
    ClaimPayload,
    EpisodePayload,
    EventKind,
    ResolutionPayload,
    RetractionPayload,
    SourceClass,
    TombstonePayload,
    VerdictPayload,
    iso_utc,
)
from memorymesh.core.hashing import compute_event_id

# Pydantic payload schema per event kind (PRD §4). Push validation rejects
# events whose payload does not satisfy the schema for its kind.
PAYLOAD_MODELS: dict[EventKind, type[BaseModel]] = {
    EventKind.EPISODE: EpisodePayload,
    EventKind.CLAIM: ClaimPayload,
    EventKind.RESOLUTION: ResolutionPayload,
    EventKind.RETRACTION: RetractionPayload,
    EventKind.TOMBSTONE: TombstonePayload,
    EventKind.VERDICT: VerdictPayload,
}

REDACTED = "[REDACTED BY TOMBSTONE]"


def redact_tombstoned(serialized: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Redact tombstoned content at the wire/serialization layer only.

    Never mutates stored events: returns copies with EPISODE.raw_text and
    CLAIM.quote replaced for episodes covered by a TOMBSTONE event.
    """
    tombed: set[str] = set()
    for ev in serialized:
        if ev.get("kind") == EventKind.TOMBSTONE.value:
            ep = (ev.get("payload") or {}).get("episode_id")
            if ep:
                tombed.add(str(ep))
    if not tombed:
        return serialized
    out: list[dict[str, Any]] = []
    for ev in serialized:
        payload = dict(ev.get("payload") or {})
        kind = ev.get("kind")
        ep_id = payload.get("episode_id")
        if kind == EventKind.EPISODE.value and (
            ev.get("event_id") in tombed or (ep_id is not None and str(ep_id) in tombed)
        ):
            payload["raw_text"] = REDACTED
        elif kind == EventKind.CLAIM.value and ep_id is not None and str(ep_id) in tombed:
            payload["quote"] = REDACTED
        out.append({**ev, "payload": payload})
    return out


class PushRequest(BaseModel):
    agent_id: str
    events: list[dict[str, Any]]


def create_hub_app(
    db_path: str = ":memory:",
    config_dir: str | None = None,
    agent_tokens: dict[str, str] | None = None,
) -> tuple[FastAPI, MemoryMesh]:
    """Create a FastAPI hub app wrapping a MemoryMesh node."""
    mm = MemoryMesh(db_path=db_path, config_dir=config_dir)
    app = FastAPI(title="MemoryMesh Hub", version="0.1.0")
    tokens = agent_tokens or {}

    def _authenticate(authorization: str | None, x_agent_id: str | None) -> str:
        if tokens:
            if not authorization or not authorization.startswith("Bearer "):
                raise HTTPException(status_code=401, detail="Missing Bearer token")
            tok = authorization.removeprefix("Bearer ").strip()
            for ag_id, expected_tok in tokens.items():
                if tok == expected_tok:
                    return ag_id
            raise HTTPException(status_code=401, detail="Invalid token")
        return x_agent_id or "anonymous"

    @app.get("/v1/policy")
    def get_policy() -> dict[str, Any]:
        return {
            "policy_version": mm.cfg.policy_version,
            "bundle": mm.cfg.raw_bundle,
        }

    @app.post("/v1/push")
    def push_events(
        req: PushRequest,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        authed_agent = _authenticate(authorization, x_agent_id or req.agent_id)
        if authed_agent != req.agent_id and tokens:
            raise HTTPException(status_code=403, detail="Token agent mismatch")

        accepted: list[str] = []
        duplicates: list[str] = []
        rejected: list[dict[str, str]] = []
        received_at = iso_utc(datetime.now(timezone.utc))

        for raw_ev in req.events:
            try:
                kind = EventKind(raw_ev["kind"])
                payload = dict(raw_ev["payload"])
                ev_id = str(raw_ev["event_id"])
                ev_agent = str(raw_ev.get("agent_id", authed_agent))
                rec_at = raw_ev.get("recorded_at", received_at)
            except (KeyError, ValueError) as exc:
                rejected.append({"event_id": str(raw_ev.get("event_id", "")), "reason": f"malformed:{exc}"})
                continue

            # Verify content hash
            expected_id = compute_event_id(kind, payload)
            if ev_id != expected_id:
                rejected.append({"event_id": ev_id, "reason": "hash_mismatch"})
                continue

            # Validate payload against the Pydantic schema for its kind so a
            # well-hashed but schema-invalid event can never brick replay.
            model = PAYLOAD_MODELS.get(kind)
            if model is not None:
                try:
                    model.model_validate(payload)
                except Exception as exc:
                    rejected.append({"event_id": ev_id, "reason": f"invalid_payload:{exc}"})
                    continue

            # Authenticate writer & check permissions. With tokens configured,
            # both the envelope agent and the payload's embedded agent_id must
            # match the authenticated agent (replay trusts payload.agent_id).
            if tokens:
                if ev_agent != authed_agent or str(payload.get("agent_id", ev_agent)) != authed_agent:
                    rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                    continue

            # VERDICT mutates derived trust state; requires a resolving admin.
            if kind == EventKind.VERDICT and not mm.trust_engine.can_resolve(authed_agent):
                rejected.append({"event_id": ev_id, "reason": "admin_required"})
                continue

            if kind in {EventKind.EPISODE, EventKind.CLAIM}:
                sc_raw = payload.get("source_class")
                if sc_raw:
                    try:
                        sc = SourceClass(sc_raw)
                    except ValueError:
                        rejected.append({"event_id": ev_id, "reason": "invalid_source_class"})
                        continue
                    if not mm.trust_engine.is_source_class_allowed(ev_agent, sc):
                        rejected.append({"event_id": ev_id, "reason": "source_class_not_allowed"})
                        continue
            elif kind in {EventKind.RESOLUTION, EventKind.RETRACTION, EventKind.TOMBSTONE}:
                if not mm.trust_engine.can_resolve(ev_agent):
                    rejected.append({"event_id": ev_id, "reason": "admin_required"})
                    continue

            _, is_dup = mm.store.append_event(
                kind=kind,
                payload=payload,
                agent_id=ev_agent,
                recorded_at=rec_at,
                origin=f"sync:{authed_agent}",
            )
            if is_dup:
                duplicates.append(ev_id)
            else:
                accepted.append(ev_id)

        if accepted:
            mm.replay()

        return {
            "accepted_ids": accepted,
            "duplicate_ids": duplicates,
            "rejected": rejected,
            "received_at": received_at,
            "policy_version": mm.cfg.policy_version,
        }

    @app.get("/v1/pull")
    def pull_events(
        since: int = 0,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _authenticate(authorization, x_agent_id)
        events = mm.store.get_events(since_seq=since)
        serialized = redact_tombstoned(
            [
                {
                    "event_id": ev.event_id,
                    "kind": ev.kind.value,
                    "payload": ev.payload,
                    "agent_id": ev.agent_id,
                    "recorded_at": iso_utc(ev.recorded_at),
                    "seq": ev.seq,
                    "origin": ev.origin,
                }
                for ev in events
            ]
        )
        latest_seq = max((ev.seq or 0) for ev in events) if events else since
        return {
            "events": serialized,
            "latest_seq": latest_seq,
            "policy_version": mm.cfg.policy_version,
            "policy_bundle": mm.cfg.raw_bundle,
        }

    return app, mm
