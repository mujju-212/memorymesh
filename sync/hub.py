"""FastAPI hub service for MemoryMesh set-union event sync (PRD §12)."""

from __future__ import annotations

from datetime import datetime, timezone
import hmac
import os
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.middleware.gzip import GZipMiddleware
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
    ensure_utc,
    iso_utc,
)
from memorymesh.core.hashing import canonical_json, compute_event_id, sha256_text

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
    """Redact tombstoned inline content at the wire/serialization layer only.

    Never mutates stored events: for legacy inline payloads, returns copies with
    EPISODE.raw_text and CLAIM.quote replaced for episodes covered by a TOMBSTONE
    event. TRD D4 hash-only payloads (content_sha256/quote_sha256) are left
    untouched so events carry zero PII.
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
            if "raw_text" in payload:
                payload["raw_text"] = REDACTED
        elif kind == EventKind.CLAIM.value and ep_id is not None and str(ep_id) in tombed:
            if "quote" in payload:
                payload["quote"] = REDACTED
            if "value" in payload:
                payload["value"] = REDACTED
            if "context" in payload:
                payload["context"] = {}
        out.append({**ev, "payload": payload})
    return out


class PushRequest(BaseModel):
    agent_id: str
    events: list[dict[str, Any]]


def create_hub_app(
    db_path: str = ":memory:",
    config_dir: str | None = None,
    agent_tokens: dict[str, str] | None = None,
    insecure_dev: bool = False,
    solo_token: str | None = None,
    include_web_ui: bool = True,
) -> tuple[FastAPI, MemoryMesh]:
    """Create a FastAPI hub app wrapping a MemoryMesh node."""
    tokens = agent_tokens or {}
    solo = solo_token if solo_token is not None else (None if tokens else (os.environ.get("MEMORYMESH_HUB_TOKEN") or None))
    allow_insecure = insecure_dev or os.environ.get("MEMORYMESH_HUB_INSECURE") == "1"
    if not tokens and not solo and not allow_insecure:
        raise RuntimeError(
            "no hub tokens configured; pass agent_tokens / --token, set "
            "MEMORYMESH_HUB_TOKEN, set MEMORYMESH_HUB_INSECURE=1, or pass --insecure-dev"
        )
    mm = MemoryMesh(db_path=db_path, config_dir=config_dir)
    app = FastAPI(title="MemoryMesh Hub", version="0.1.0")
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    def _authenticate(authorization: str | None, x_agent_id: str | None) -> str:
        if tokens:
            if not authorization or not authorization.startswith("Bearer "):
                raise HTTPException(status_code=401, detail="Missing Bearer token")
            tok = authorization.removeprefix("Bearer ").strip()
            for ag_id, expected_tok in tokens.items():
                if hmac.compare_digest(tok, expected_tok):
                    return ag_id
            raise HTTPException(status_code=401, detail="Invalid token")
        if solo:
            if not authorization or not authorization.startswith("Bearer "):
                raise HTTPException(status_code=401, detail="Missing Bearer token")
            tok = authorization.removeprefix("Bearer ").strip()
            if not hmac.compare_digest(tok, solo):
                raise HTTPException(status_code=401, detail="Invalid token")
            return x_agent_id or "solo"
        return x_agent_id or "anonymous"

    @app.get("/v1/policy")
    def get_policy(
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        if tokens or solo:
            _authenticate(authorization, x_agent_id)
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

        # Stage and validate all events before mutating the store so malformed
        # payloads, bad timestamps, or invalid blob hashes never enter `events`.
        staged: list[tuple[str, EventKind, dict[str, Any], str, str, dict[str, str] | None]] = []
        batch_episodes: dict[str, dict[str, Any]] = {}

        for raw_ev in req.events:
            if not isinstance(raw_ev, dict):
                rejected.append({"event_id": "", "reason": "malformed:event_not_dict"})
                continue

            ev_id = str(raw_ev.get("event_id", ""))
            try:
                kind = EventKind(raw_ev["kind"])
            except (KeyError, ValueError, TypeError) as exc:
                rejected.append({"event_id": ev_id, "reason": f"malformed:{exc}"})
                continue

            raw_payload = raw_ev.get("payload")
            if not isinstance(raw_payload, dict):
                rejected.append({"event_id": ev_id, "reason": "malformed:payload_not_dict"})
                continue
            payload = dict(raw_payload)

            if "event_id" not in raw_ev or not isinstance(raw_ev["event_id"], str) or not ev_id:
                rejected.append({"event_id": ev_id, "reason": "malformed:missing_event_id"})
                continue

            if "agent_id" in raw_ev:
                raw_ev_agent = raw_ev["agent_id"]
                if not isinstance(raw_ev_agent, str) or not raw_ev_agent:
                    rejected.append({"event_id": ev_id, "reason": "malformed:invalid_agent_id"})
                    continue
                ev_agent = raw_ev_agent
            else:
                ev_agent = authed_agent

            if "recorded_at" in raw_ev:
                rec_at_raw = raw_ev["recorded_at"]
                if rec_at_raw is None or not isinstance(rec_at_raw, (str, datetime)):
                    rejected.append({"event_id": ev_id, "reason": "malformed:invalid_recorded_at"})
                    continue
                try:
                    ensure_utc(rec_at_raw)
                except (ValueError, TypeError, OverflowError) as exc:
                    rejected.append({"event_id": ev_id, "reason": f"malformed:invalid_recorded_at:{exc}"})
                    continue
                rec_at = rec_at_raw if isinstance(rec_at_raw, str) else iso_utc(rec_at_raw)
            else:
                rec_at = received_at

            # Validate optional blobs dict and inline text/hash consistency (TRD D4)
            raw_blobs = raw_ev.get("blobs")
            ev_blobs: dict[str, str] | None = None
            if raw_blobs is not None:
                if not isinstance(raw_blobs, dict):
                    rejected.append({"event_id": ev_id, "reason": "malformed:invalid_blobs"})
                    continue
                ev_blobs = {}
                blob_err = False
                for b_sha, b_content in raw_blobs.items():
                    if not isinstance(b_sha, str) or not isinstance(b_content, str):
                        rejected.append({"event_id": ev_id, "reason": "malformed:invalid_blobs"})
                        blob_err = True
                        break
                    if sha256_text(b_content) != b_sha:
                        rejected.append({"event_id": ev_id, "reason": "blob_hash_mismatch"})
                        blob_err = True
                        break
                    ev_blobs[b_sha] = b_content
                if blob_err:
                    continue

            if kind == EventKind.EPISODE and "raw_text" in payload and payload["raw_text"] is not None:
                c_sha = sha256_text(str(payload["raw_text"]))
                if payload.get("content_sha256") and payload["content_sha256"] != c_sha:
                    rejected.append({"event_id": ev_id, "reason": "blob_hash_mismatch"})
                    continue
            elif kind == EventKind.CLAIM:
                if "quote" in payload and payload["quote"] is not None:
                    q_sha = sha256_text(str(payload["quote"]))
                    if payload.get("quote_sha256") and payload["quote_sha256"] != q_sha:
                        rejected.append({"event_id": ev_id, "reason": "blob_hash_mismatch"})
                        continue
                if "value" in payload and payload["value"] is not None:
                    v_sha = sha256_text(str(payload["value"]))
                    if payload.get("value_sha256") and payload["value_sha256"] != v_sha:
                        rejected.append({"event_id": ev_id, "reason": "blob_hash_mismatch"})
                        continue
                ctx_val = payload.get("context")
                if isinstance(ctx_val, dict) and ctx_val:
                    ctx_sha = sha256_text(canonical_json(ctx_val))
                    if payload.get("context_sha256") and payload["context_sha256"] != ctx_sha:
                        rejected.append({"event_id": ev_id, "reason": "blob_hash_mismatch"})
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

            # Enforce envelope agent == authenticated agent unless running in single-owner solo bearer mode
            # (where one user syncs local agents such as scanner@memorymesh, claude-code@laptop, and admin@local).
            if not solo and ev_agent != authed_agent:
                rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                continue

            eff_agent = ev_agent if solo else authed_agent

            # Kind-specific identity & trust-ceiling enforcement
            if kind == EventKind.EPISODE:
                if str(payload.get("agent_id", "")) != eff_agent:
                    rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                    continue
                try:
                    sc = SourceClass(payload["source_class"])
                except (KeyError, ValueError, TypeError):
                    rejected.append({"event_id": ev_id, "reason": "invalid_source_class"})
                    continue
                if not mm.trust_engine.is_source_class_allowed(eff_agent, sc):
                    rejected.append({"event_id": ev_id, "reason": "source_class_not_allowed"})
                    continue
                batch_episodes[ev_id] = payload

            elif kind == EventKind.CLAIM:
                ep_id = str(payload.get("episode_id", ""))
                ep_payload: dict[str, Any] | None = batch_episodes.get(ep_id)
                if ep_payload is None and ep_id:
                    ep_ev = mm.store.get_event(ep_id)
                    if ep_ev is not None and ep_ev.kind == EventKind.EPISODE:
                        ep_payload = ep_ev.payload

                claim_agent = payload.get("agent_id")
                if claim_agent is not None:
                    if str(claim_agent) != eff_agent:
                        rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                        continue
                else:
                    if ep_payload is None:
                        rejected.append({"event_id": ev_id, "reason": "missing_episode"})
                        continue
                    if str(ep_payload.get("agent_id", "")) != eff_agent:
                        rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                        continue

                sc_raw = payload.get("source_class")
                if sc_raw is None:
                    if ep_payload is None:
                        rejected.append({"event_id": ev_id, "reason": "missing_episode"})
                        continue
                    sc_raw = ep_payload.get("source_class")
                try:
                    sc = SourceClass(sc_raw)
                except (ValueError, TypeError):
                    rejected.append({"event_id": ev_id, "reason": "invalid_source_class"})
                    continue
                if not mm.trust_engine.is_source_class_allowed(eff_agent, sc):
                    rejected.append({"event_id": ev_id, "reason": "source_class_not_allowed"})
                    continue

            elif kind == EventKind.RESOLUTION:
                if str(payload.get("resolver", "")) != eff_agent:
                    rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                    continue
                if not mm.trust_engine.can_resolve(eff_agent):
                    rejected.append({"event_id": ev_id, "reason": "admin_required"})
                    continue

            elif kind == EventKind.RETRACTION:
                if str(payload.get("retracted_by", "")) != eff_agent:
                    rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                    continue
                if not mm.trust_engine.can_resolve(eff_agent):
                    rejected.append({"event_id": ev_id, "reason": "admin_required"})
                    continue

            elif kind == EventKind.TOMBSTONE:
                if str(payload.get("redacted_by", "")) != eff_agent:
                    rejected.append({"event_id": ev_id, "reason": "agent_spoof"})
                    continue
                if not mm.trust_engine.can_resolve(eff_agent):
                    rejected.append({"event_id": ev_id, "reason": "admin_required"})
                    continue

            elif kind == EventKind.VERDICT:
                if not mm.trust_engine.can_resolve(eff_agent):
                    rejected.append({"event_id": ev_id, "reason": "admin_required"})
                    continue

            staged.append((ev_id, kind, payload, ev_agent, rec_at, ev_blobs))

        tombstoned_in_batch: list[str] = []
        if staged:
            with mm.store._write_lock:
                mm.store.conn.execute("BEGIN IMMEDIATE")
                try:
                    for ev_id, kind, payload, ev_agent, rec_at, ev_blobs in staged:
                        _, is_dup = mm.store.append_event(
                            kind=kind,
                            payload=payload,
                            agent_id=ev_agent,
                            recorded_at=rec_at,
                            origin=f"sync:{authed_agent}",
                            blobs=ev_blobs,
                            preserve_event_id=ev_id,
                        )
                        if kind == EventKind.TOMBSTONE and payload.get("episode_id"):
                            tombstoned_in_batch.append(str(payload["episode_id"]))
                        if is_dup:
                            duplicates.append(ev_id)
                        else:
                            accepted.append(ev_id)

                    for ep_id in tombstoned_in_batch:
                        mm.store.delete_blobs_for_episode(ep_id)
                        mm.store.delete_fts_for_episode(ep_id)

                    replayed_ok = False
                    if accepted:
                        orig_sync_vectors = getattr(mm, "sync_vectors", None)
                        if orig_sync_vectors is not None:
                            mm.sync_vectors = lambda *a, **kw: {}  # type: ignore[method-assign]
                        try:
                            mm.replay()
                            replayed_ok = True
                        finally:
                            if orig_sync_vectors is not None:
                                mm.sync_vectors = orig_sync_vectors  # type: ignore[method-assign]
                    mm.store.conn.commit()
                except Exception as exc:
                    if mm.store.conn.in_transaction:
                        mm.store.conn.rollback()
                    raise HTTPException(status_code=500, detail="Replay failed") from exc
            if replayed_ok and getattr(mm, "_db_path_str", ":memory:") != ":memory:":
                try:
                    mm.sync_vectors()
                except Exception:
                    pass
            if tombstoned_in_batch:
                mm.store.scrub_wal_and_vacuum()

        if accepted:
            mm._emit_alerts_for_current_state()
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
        project: str | None = None,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _authenticate(authorization, x_agent_id)
        tombstoned_episodes = {
            str(ev.payload["episode_id"])
            for ev in mm.store.get_events(kinds=[EventKind.TOMBSTONE])
            if ev.payload.get("episode_id")
        }
        all_events = mm.store.get_events(since_seq=since)
        latest_seq = max((ev.seq or 0) for ev in all_events) if all_events else since
        if project and project.strip():
            p_low = project.strip().lower()
            prefix = f"project:{p_low}"

            def _matches_project(ev: Any) -> bool:
                pl = ev.payload or {}
                for key in ("project_id", "project"):
                    val = pl.get(key)
                    if val and str(val).strip().lower() == p_low:
                        return True
                ctx = pl.get("context")
                if isinstance(ctx, dict):
                    cval = ctx.get("project")
                    if cval and str(cval).strip().lower() == p_low:
                        return True
                for key in ("subject", "entity_id"):
                    val = pl.get(key)
                    if val:
                        sval = str(val).strip().lower()
                        if sval == prefix or sval.startswith(prefix + "/"):
                            return True
                return False

            matched = [ev for ev in all_events if _matches_project(ev)]
            ep_ids = {
                str(ev.payload["episode_id"])
                for ev in matched
                if ev.kind == EventKind.CLAIM and ev.payload.get("episode_id")
            }
            ep_ids.update(ev.event_id for ev in matched if ev.kind == EventKind.EPISODE)
            claim_ids = {ev.event_id for ev in matched if ev.kind == EventKind.CLAIM}
            events = [
                ev
                for ev in all_events
                if _matches_project(ev)
                or (ev.kind == EventKind.EPISODE and ev.event_id in ep_ids)
                or (ev.kind == EventKind.TOMBSTONE and str(ev.payload.get("episode_id") or "") in ep_ids)
                or (
                    ev.kind in (EventKind.RESOLUTION, EventKind.RETRACTION, EventKind.VERDICT)
                    and str(ev.payload.get("claim_id") or "") in claim_ids
                )
            ]
        else:
            events = all_events
        blobs: dict[str, str] = {}
        for ev in events:
            if ev.kind == EventKind.EPISODE:
                if ev.event_id in tombstoned_episodes:
                    continue
                c_sha = ev.payload.get("content_sha256")
                if c_sha and c_sha not in blobs:
                    content = mm.store.get_blob(c_sha)
                    if content is not None:
                        blobs[c_sha] = content
            elif ev.kind == EventKind.CLAIM:
                ep_id = str(ev.payload.get("episode_id", ""))
                if ep_id in tombstoned_episodes:
                    continue
                for h_key in ("quote_sha256", "value_sha256", "context_sha256"):
                    h = ev.payload.get(h_key)
                    if h and h not in blobs:
                        content = mm.store.get_blob(h)
                        if content is not None:
                            blobs[h] = content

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
        return {
            "events": serialized,
            "blobs": blobs,
            "latest_seq": latest_seq,
            "policy_version": mm.cfg.policy_version,
            "policy_bundle": mm.cfg.raw_bundle,
        }

    if include_web_ui:
        from memorymesh.web_api import mount_web_ui

        auth_guard = _authenticate if (tokens or solo) else None
        mount_web_ui(app, mm, db_path, auth_guard=auth_guard)

    return app, mm
