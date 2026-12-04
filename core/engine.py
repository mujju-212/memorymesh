"""High-level MemoryMesh engine orchestrating ingestion, replay, retrieval, and admin ops."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from memorymesh.core.config_loader import PolicyConfig, load_policy_config
from memorymesh.core.entities import EntityResolver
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
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.core.replay import replay_incremental, replay_store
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
        self._entity_resolver = EntityResolver(self.cfg.aliases)
        self._predicate_registry = PredicateRegistry(self.cfg.predicates)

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
        enforce_source_class: bool = False,
    ) -> dict[str, Any]:
        """Submit a structured claim (creating an Episode if needed) and replay deterministically."""
        sc_enum = SourceClass(source_class)
        if enforce_source_class and not self.trust_engine.is_source_class_allowed(agent_id, sc_enum):
            raise PermissionError(
                f"Agent {agent_id!r} is not allowed to assert source_class {sc_enum.value!r}"
            )

        now_utc = datetime.now(timezone.utc)
        occ = ensure_utc(occurred_at) if occurred_at is not None else (
            ensure_utc(valid_from) if valid_from is not None else now_utc
        )
        rec = ensure_utc(recorded_at) if recorded_at is not None else occ
        vf = ensure_utc(valid_from) if valid_from is not None else occ

        with self.store._write_lock:
            self.store.conn.execute("BEGIN IMMEDIATE")
            try:
                if episode_id is None:
                    ep_text = raw_text if raw_text is not None else quote
                    episode_id = self.add_episode(
                        raw_text=ep_text,
                        source_id=source_id,
                        source_class=sc_enum,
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
                    source_class=sc_enum,
                    agent_id=agent_id,
                )
                env, is_dup = self.store.append_event(
                    EventKind.CLAIM,
                    claim.model_dump(mode="json"),
                    agent_id=agent_id,
                    recorded_at=rec,
                )

                if auto_replay:
                    ent_id = self._entity_resolver.resolve(subject).entity_id
                    pred_name = self._predicate_registry.resolve(predicate).name
                    replay_incremental(self.store, self.cfg, {(ent_id, pred_name)})

                decisions = self.store.list_decisions(claim_id=env.event_id)
                fact = self.store.get_fact(env.event_id)
                self.store.conn.commit()
            except Exception:
                if self.store.conn.in_transaction:
                    self.store.conn.rollback()
                raise
        return {
            "claim_id": env.event_id,
            "episode_id": episode_id,
            "duplicate": is_dup,
            "fact_status": fact["status"] if fact else None,
            "decision": decisions[0] if decisions else None,
        }

    def replay(self) -> dict[str, Any]:
        return replay_store(self.store, self.cfg, persist=True)

    def rebuild(self) -> dict[str, Any]:
        self.store.clear_derived_tables()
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
        context_mode: str = "applicable",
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
            context_mode=context_mode,
        )

    def history(
        self,
        subject: str,
        predicate: str | None = None,
        context: dict[str, str] | None = None,
        include_rejected: bool = True,
        context_mode: str = "applicable",
    ) -> dict[str, Any]:
        return self.recall(
            subject=subject,
            predicate=predicate,
            context=context,
            intent="history",
            include_rejected=include_rejected,
            log_recall=False,
            context_mode=context_mode,
        )

    def _tombstoned_episode_ids(self) -> set[str]:
        """Scan the immutable event log for TOMBSTONE events and return the tombstoned episode IDs."""
        return {
            ev.payload["episode_id"]
            for ev in self.store.get_events(kinds=[EventKind.TOMBSTONE])
            if ev.payload.get("episode_id")
        }

    def _redact_episode_payload(self, episode_id: str, payload: dict[str, Any], tombstoned: set[str] | None = None) -> dict[str, Any]:
        """Return a read-time copy of an episode payload with raw_text resolved from blobs or redacted."""
        redacted = dict(payload)
        tomb_set = tombstoned if tombstoned is not None else self._tombstoned_episode_ids()
        if episode_id in tomb_set:
            redacted["raw_text"] = "[REDACTED BY TOMBSTONE]"
        else:
            raw = redacted.get("raw_text")
            if raw is None and redacted.get("content_sha256"):
                raw = self.store.get_blob(redacted["content_sha256"])
            redacted["raw_text"] = raw if raw is not None else "[REDACTED BY TOMBSTONE]"
        return redacted

    def _redact_claim_payload(self, episode_id: str, payload: dict[str, Any], tombstoned: set[str] | None = None) -> dict[str, Any]:
        """Return a read-time copy of a claim payload with quote resolved from blobs or redacted."""
        redacted = dict(payload)
        tomb_set = tombstoned if tombstoned is not None else self._tombstoned_episode_ids()
        if episode_id in tomb_set:
            redacted["quote"] = "[REDACTED BY TOMBSTONE]"
        else:
            q = redacted.get("quote")
            if q is None and redacted.get("quote_sha256"):
                q = self.store.get_blob(redacted["quote_sha256"])
            redacted["quote"] = q if q is not None else "[REDACTED BY TOMBSTONE]"
        return redacted

    def explain(self, fact_id: str) -> dict[str, Any]:
        fact = self.store.get_fact(fact_id)
        claim_ev = self.store.get_event(fact_id)
        episode_id: str | None = None
        if fact is not None:
            episode_id = fact["episode_id"]
        elif claim_ev is not None and claim_ev.kind == EventKind.CLAIM:
            episode_id = claim_ev.payload.get("episode_id")
        if episode_id is None:
            return {"error": "fact_not_found", "fact_id": fact_id}

        tombstoned = self._tombstoned_episode_ids()
        is_tombstoned = episode_id in tombstoned
        evidence = self.store.list_evidence(fact_id=fact_id)
        edges = self.store.list_edges(node_id=fact_id)
        decisions = self.store.list_decisions(claim_id=fact_id)

        corroborated_fact: dict[str, Any] | None = None
        if fact is None and not is_tombstoned:
            for d in decisions:
                if d.get("outcome") in {"CORROBORATE", "CORROBORATE_ECHO"} and d.get("affected_ids"):
                    target_id = d["affected_ids"][0]
                    corroborated_fact = self.store.get_fact(target_id)
                    if not evidence:
                        evidence = self.store.list_evidence(fact_id=target_id)
                    if not edges:
                        edges = self.store.list_edges(node_id=target_id)
                    break

        ep_ev = self.store.get_event(episode_id)
        episode = self._redact_episode_payload(episode_id, ep_ev.payload, tombstoned) if ep_ev else None
        claim = (
            self._redact_claim_payload(episode_id, claim_ev.payload, tombstoned)
            if claim_ev is not None and claim_ev.kind == EventKind.CLAIM
            else None
        )
        out: dict[str, Any] = {
            "fact": fact,
            "claim": claim,
            "episode": episode,
            "evidence": evidence,
            "edges": edges,
            "decisions": decisions,
        }
        if corroborated_fact is not None:
            out["corroborated_fact"] = corroborated_fact
        return out

    def list_disputes(
        self,
        context: dict[str, str] | None = None,
        context_mode: str = "applicable",
    ) -> dict[str, Any]:
        bundle = self.recall(
            intent="disputes",
            context=context,
            context_mode=context_mode,
            log_recall=False,
        )
        return {
            "disputes": bundle["disputes"],
            "review_queue": self.store.list_review_queue(),
        }

    def _partitions_for_claim_ids(self, claim_ids: list[str]) -> set[tuple[str, str]]:
        ent_res = EntityResolver(self.cfg.aliases)
        pred_reg = PredicateRegistry(self.cfg.predicates)
        partitions: set[tuple[str, str]] = set()
        for cid in claim_ids:
            ev = self.store.get_event(cid)
            if ev is not None and ev.kind == EventKind.CLAIM:
                ent_id = ent_res.resolve(str(ev.payload.get("subject", ""))).entity_id
                pred_name = pred_reg.resolve(str(ev.payload.get("predicate", ""))).name
                partitions.add((ent_id, pred_name))
            else:
                fact = self.store.get_fact(cid)
                if fact is not None:
                    partitions.add((fact["entity_id"], fact["predicate"]))
        return partitions

    def _partitions_for_episode(self, episode_id: str) -> set[tuple[str, str]]:
        ent_res = EntityResolver(self.cfg.aliases)
        pred_reg = PredicateRegistry(self.cfg.predicates)
        partitions: set[tuple[str, str]] = set()
        for ev in self.store.get_events(kinds=[EventKind.CLAIM]):
            if ev.payload.get("episode_id") == episode_id:
                ent_id = ent_res.resolve(str(ev.payload.get("subject", ""))).entity_id
                pred_name = pred_reg.resolve(str(ev.payload.get("predicate", ""))).name
                partitions.add((ent_id, pred_name))
        return partitions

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
        with self.store._write_lock:
            env, _ = self.store.append_event(
                EventKind.RESOLUTION,
                payload,
                agent_id=resolver_agent_id,
                recorded_at=ts,
            )
            touched = self._partitions_for_claim_ids([winner_claim_id, *loser_claim_ids])
            if touched:
                replay_incremental(self.store, self.cfg, touched)
            else:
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
        with self.store._write_lock:
            env, _ = self.store.append_event(
                EventKind.RETRACTION,
                payload,
                agent_id=retracted_by,
                recorded_at=ts,
            )
            touched = self._partitions_for_episode(episode_id)
            replay_incremental(self.store, self.cfg, touched)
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
        # TRD D4: events table stays immutable (hashes only, no PII); delete blobs and FTS rows.
        payload = {
            "episode_id": episode_id,
            "reason": reason,
            "redacted_by": redacted_by,
            "redacted_at": ts.isoformat(),
        }
        with self.store._write_lock:
            env, _ = self.store.append_event(
                EventKind.TOMBSTONE,
                payload,
                agent_id=redacted_by,
                recorded_at=ts,
            )
            self.store.delete_blobs_for_episode(episode_id)
            self.store.delete_fts_for_episode(episode_id)
            touched = self._partitions_for_episode(episode_id)
            replay_incremental(self.store, self.cfg, touched)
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
                op = "=" if b.get("polarity", True) else "!="
                lines.append(f"- {b['entity']}.{b['predicate']} {op} {b['value']}{ctx_str} (conf={b['confidence']:.2f}){warn}")
            for d in res["disputes"]:
                vals = " vs ".join(
                    f"{'' if c.get('polarity', True) else '!= '}{c['value']}({c['source']}){'' if c.get('polarity', True) else ' [NEGATED]'}"
                    for c in d["claims"]
                )
                lines.append(f"- [DISPUTED] {subj}: {vals}")
            for w in res["cascade_warnings"]:
                w_op = "=" if w.get("polarity", True) else "!="
                lines.append(f"- [CASCADE] {w['entity']}.{w['predicate']}{w_op}{w['value']} invalidated ({w['reason']})")
        text = "\n".join(lines)
        # Rough char budget (~4 chars/token)
        char_limit = max_tokens * 4
        return text[:char_limit]
