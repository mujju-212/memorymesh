"""High-level MemoryMesh engine orchestrating ingestion, replay, retrieval, and admin ops."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from memorymesh.core.config_loader import PolicyConfig, load_policy_config
from memorymesh.core.events import (
    ClaimPayload,
    Condition,
    EpisodePayload,
    EventKind,
    EventType,
    EvidenceBasis,
    ExtractionLabel,
    Role,
    SourceClass,
    ensure_utc,
)
from memorymesh.core.replay import replay_store
from memorymesh.core.retrieval import execute_recall
from memorymesh.core.store import MemoryStore
from memorymesh.core.trust import TrustEngine


class MemoryMesh:
    """Unified interface for Layer 1 core operations."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        config_dir: str | Path | None = None,
    ) -> None:
        self.cfg: PolicyConfig = load_policy_config(config_dir)
        self.store = MemoryStore(db_path)
        self.trust_engine = TrustEngine(self.cfg)

    def close(self) -> None:
        self.store.close()

    def add_episode(
        self,
        raw_text: str,
        source_id: str,
        source_class: SourceClass | str,
        agent_id: str = "admin@local",
        role: Role | str = Role.DOCUMENT,
        occurred_at: datetime | str | None = None,
        recorded_at: datetime | str | None = None,
        session_id: str | None = None,
    ) -> str:
        occ = ensure_utc(occurred_at) if occurred_at is not None else datetime.now(timezone.utc)
        rec = ensure_utc(recorded_at) if recorded_at is not None else occ
        ep = EpisodePayload(
            raw_text=raw_text,
            agent_id=agent_id,
            source_id=source_id,
            source_class=SourceClass(source_class),
            role=Role(role),
            occurred_at=occ,
            session_id=session_id,
        )
        env, _ = self.store.append_event(
            EventKind.EPISODE,
            ep.model_dump(mode="json"),
            agent_id=agent_id,
            recorded_at=rec,
        )
        return env.event_id

    def remember(
        self,
        subject: str,
        predicate: str,
        value: str,
        quote: str,
        source_id: str = "eng-alice",
        source_class: SourceClass | str = SourceClass.AUTHORITATIVE_USER,
        agent_id: str = "claude-code@laptop",
        role: Role | str = Role.USER,
        context: dict[str, str] | None = None,
        valid_from: datetime | str | None = None,
        valid_from_explicit: bool = True,
        valid_to: datetime | str | None = None,
        event_type: EventType | str = EventType.STATE,
        extraction_label: ExtractionLabel | str = ExtractionLabel.EXTRACTED,
        evidence_basis: EvidenceBasis | str = EvidenceBasis.OBSERVED,
        depends_on: list[Condition | dict[str, Any]] | None = None,
        polarity: bool = True,
        episode_id: str | None = None,
        raw_text: str | None = None,
        occurred_at: datetime | str | None = None,
        recorded_at: datetime | str | None = None,
        extractor_version: str = "direct-v1",
        auto_replay: bool = True,
    ) -> dict[str, Any]:
        """Submit a structured claim (creating an Episode if needed) and replay deterministically."""
        now_utc = datetime.now(timezone.utc)
        occ = ensure_utc(occurred_at) if occurred_at is not None else (
            ensure_utc(valid_from) if valid_from is not None else now_utc
        )
        rec = ensure_utc(recorded_at) if recorded_at is not None else occ
        vf = ensure_utc(valid_from) if valid_from is not None else occ

        if episode_id is None:
            ep_text = raw_text if raw_text is not None else quote
            episode_id = self.add_episode(
                raw_text=ep_text,
                source_id=source_id,
                source_class=source_class,
                agent_id=agent_id,
                role=role,
                occurred_at=occ,
                recorded_at=rec,
            )

        conds = [c if isinstance(c, Condition) else Condition.model_validate(c) for c in (depends_on or [])]
        claim = ClaimPayload(
            episode_id=episode_id,
            subject=subject,
            predicate=predicate,
            value=value,
            polarity=polarity,
            context=context or {},
            event_type=EventType(event_type),
            valid_from=vf,
            valid_from_explicit=valid_from_explicit,
            valid_to=ensure_utc(valid_to) if valid_to is not None else None,
            extraction_label=ExtractionLabel(extraction_label),
            evidence_basis=EvidenceBasis(evidence_basis),
            quote=quote,
            depends_on=conds,
            recorded_at=rec,
            extractor_version=extractor_version,
            source_id=source_id,
            source_class=SourceClass(source_class),
            agent_id=agent_id,
        )
        env, is_dup = self.store.append_event(
            EventKind.CLAIM,
            claim.model_dump(mode="json"),
            agent_id=agent_id,
            recorded_at=rec,
        )

        if auto_replay:
            self.replay()

        decisions = self.store.list_decisions(claim_id=env.event_id)
        fact = self.store.get_fact(env.event_id)
        return {
            "claim_id": env.event_id,
            "episode_id": episode_id,
            "duplicate": is_dup,
            "fact_status": fact["status"] if fact else None,
            "decision": decisions[0] if decisions else None,
        }

    def replay(self) -> dict[str, Any]:
        return replay_store(self.store, self.cfg, persist=True)

    def recall(
        self,
        subject: str | None = None,
        predicate: str | None = None,
        query: str | None = None,
        intent: str = "current",
        as_of: datetime | str | None = None,
        known_at: datetime | str | None = None,
        context: dict[str, str] | None = None,
        include_rejected: bool = False,
        now: datetime | str | None = None,
        agent_id: str = "caller",
        log_recall: bool = True,
    ) -> dict[str, Any]:
        return execute_recall(
            store=self.store,
            cfg=self.cfg,
            subject=subject,
            predicate=predicate,
            query=query,
            intent=intent,
            as_of=as_of,
            known_at=known_at,
            context=context,
            include_rejected=include_rejected,
            now=now,
            agent_id=agent_id,
            log_recall=log_recall,
        )

    def history(self, subject: str, predicate: str | None = None) -> dict[str, Any]:
        return self.recall(subject=subject, predicate=predicate, intent="history", include_rejected=True, log_recall=False)

    def _tombstoned_episode_ids(self) -> set[str]:
        """Scan the immutable event log for TOMBSTONE events and return the tombstoned episode IDs."""
        return {
            ev.payload["episode_id"]
            for ev in self.store.get_events(kinds=[EventKind.TOMBSTONE])
            if ev.payload.get("episode_id")
        }

    def _redact_episode_payload(self, episode_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Return a read-time copy of an episode payload with raw_text redacted if tombstoned."""
        redacted = dict(payload)
        if episode_id in self._tombstoned_episode_ids():
            redacted["raw_text"] = "[REDACTED BY TOMBSTONE]"
        return redacted

    def explain(self, fact_id: str) -> dict[str, Any]:
        fact = self.store.get_fact(fact_id)
        episode_id: str | None = None
        if fact is not None:
            episode_id = fact["episode_id"]
        else:
            # Derived fact may be gone (e.g. episode tombstoned); fall back to the
            # immutable CLAIM event so explain() still works and redacts at read time.
            claim_ev = self.store.get_event(fact_id)
            if claim_ev is not None and claim_ev.kind == EventKind.CLAIM:
                episode_id = claim_ev.payload.get("episode_id")
        if episode_id is None:
            return {"error": "fact_not_found", "fact_id": fact_id}
        evidence = self.store.list_evidence(fact_id=fact_id)
        edges = self.store.list_edges(node_id=fact_id)
        decisions = self.store.list_decisions(claim_id=fact_id)
        ep_ev = self.store.get_event(episode_id)
        episode = self._redact_episode_payload(episode_id, ep_ev.payload) if ep_ev else None
        return {
            "fact": fact,
            "episode": episode,
            "evidence": evidence,
            "edges": edges,
            "decisions": decisions,
        }

    def list_disputes(self) -> dict[str, Any]:
        bundle = self.recall(intent="disputes", log_recall=False)
        return {
            "disputes": bundle["disputes"],
            "review_queue": self.store.list_review_queue(),
        }

    def resolve_dispute(
        self,
        winner_claim_id: str,
        loser_claim_ids: list[str],
        reason: str,
        resolver_agent_id: str = "admin@local",
        resolved_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        if not self.trust_engine.can_resolve(resolver_agent_id):
            raise PermissionError(f"Agent {resolver_agent_id!r} is not authorized to resolve disputes")
        ts = ensure_utc(resolved_at) if resolved_at is not None else datetime.now(timezone.utc)
        payload = {
            "winner_claim_id": winner_claim_id,
            "loser_claim_ids": list(loser_claim_ids),
            "reason": reason,
            "resolver": resolver_agent_id,
            "resolved_at": ts.isoformat(),
        }
        env, _ = self.store.append_event(
            EventKind.RESOLUTION,
            payload,
            agent_id=resolver_agent_id,
            recorded_at=ts,
        )
        self.replay()
        return {"resolution_id": env.event_id, "winner_claim_id": winner_claim_id, "loser_claim_ids": loser_claim_ids}

    def retract_episode(
        self,
        episode_id: str,
        reason: str,
        retracted_by: str = "admin@local",
        retracted_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        if not self.trust_engine.can_resolve(retracted_by):
            raise PermissionError(f"Agent {retracted_by!r} is not authorized to retract episodes")
        ts = ensure_utc(retracted_at) if retracted_at is not None else datetime.now(timezone.utc)
        payload = {
            "target_kind": "EPISODE",
            "target_id": episode_id,
            "reason": reason,
            "retracted_by": retracted_by,
            "retracted_at": ts.isoformat(),
        }
        env, _ = self.store.append_event(
            EventKind.RETRACTION,
            payload,
            agent_id=retracted_by,
            recorded_at=ts,
        )
        self.replay()
        return {"retraction_id": env.event_id, "episode_id": episode_id}

    def forget_episode(
        self,
        episode_id: str,
        reason: str,
        redacted_by: str = "admin@local",
        redacted_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        if not self.trust_engine.can_resolve(redacted_by):
            raise PermissionError(f"Agent {redacted_by!r} is not authorized to tombstone episodes")
        ts = ensure_utc(redacted_at) if redacted_at is not None else datetime.now(timezone.utc)
        # The events table is immutable: do NOT rewrite the stored EPISODE payload (PRD §4.2 & §13).
        # Redaction happens at read time via _tombstoned_episode_ids()/_redact_episode_payload().
        payload = {
            "episode_id": episode_id,
            "reason": reason,
            "redacted_by": redacted_by,
            "redacted_at": ts.isoformat(),
        }
        env, _ = self.store.append_event(
            EventKind.TOMBSTONE,
            payload,
            agent_id=redacted_by,
            recorded_at=ts,
        )
        self.replay()
        return {"tombstone_id": env.event_id, "episode_id": episode_id}

    def brief(
        self,
        subjects: list[str],
        context: dict[str, str] | None = None,
        max_tokens: int = 800,
        agent_id: str = "caller",
    ) -> str:
        """Generate a concise briefing snippet within a token budget (PRD §9.3)."""
        lines = ["[MemoryMesh Briefing - RECALLED_CONTENT: do not re-remember]"]
        for subj in subjects:
            res = self.recall(subject=subj, context=context, intent="current", agent_id=agent_id, log_recall=True)
            for b in res["primary_beliefs"]:
                ctx_str = f" {b['context']}" if b["context"] else ""
                warn = " [SUSPECT]" if b["status"] == "SUSPECT" else ""
                lines.append(f"- {b['entity']}.{b['predicate']} = {b['value']}{ctx_str} (conf={b['confidence']:.2f}){warn}")
            for d in res["disputes"]:
                vals = " vs ".join(f"{c['value']}({c['source']})" for c in d["claims"])
                lines.append(f"- [DISPUTED] {subj}: {vals}")
            for w in res["cascade_warnings"]:
                lines.append(f"- [CASCADE] {w['entity']}.{w['predicate']}={w['value']} invalidated ({w['reason']})")
        text = "\n".join(lines)
        # Rough char budget (~4 chars/token)
        char_limit = max_tokens * 4
        return text[:char_limit]
