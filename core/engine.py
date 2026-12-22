"""High-level MemoryMesh engine orchestrating ingestion, replay, retrieval, and admin ops."""

from __future__ import annotations

import re

import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from memorymesh.capture.scrub import scrub_secrets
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
    iso_utc,
)
from memorymesh.core.alerts import AlertDispatcher
from memorymesh.core.context_retrieval import rewrite_query_with_history
from memorymesh.core.multihop import answer_multihop_question, traverse_memory_graph
from memorymesh.core.nl_query import parse_nl_query
from memorymesh.core.semantic_contradiction import detect_semantic_contradictions, verify_draft_against_memory
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.core.replay import replay_incremental, replay_store
from memorymesh.core.retrieval import execute_recall, is_fact_expired
from memorymesh.core.store import MemoryStore
from memorymesh.core.trust import TrustEngine

logger = logging.getLogger(__name__)


class MemoryMesh:
    """Unified interface for Layer 1 core operations."""

    def __init__(
        self,
        db_path: str | Path = ":memory:",
        config_dir: str | Path | None = None,
        alert_dispatcher: AlertDispatcher | None = None,
    ) -> None:
        self._config_dir = config_dir
        self.cfg: PolicyConfig = load_policy_config(config_dir)
        self.store = MemoryStore(db_path)
        for kind, name, spec in self.store.list_runtime_schema():
            if kind == "predicate":
                self.cfg.predicates.setdefault("predicates", {})[name] = spec
            elif kind == "entity":
                self.cfg.aliases.setdefault("entities", {})[name] = spec
        self.trust_engine = TrustEngine(self.cfg)
        self._entity_resolver = EntityResolver(self.cfg.aliases)
        self._predicate_registry = PredicateRegistry(self.cfg.predicates)
        self.alert_dispatcher = alert_dispatcher
        self._db_path_str = str(db_path)
        self._sessions: dict[str, list[dict[str, Any]]] = {}
        self._last_data_version: int = self._read_data_version()
        self._runtime_schema_sig: tuple[tuple[str, str, str], ...] = self._read_runtime_schema_sig()

    def _read_data_version(self) -> int:
        try:
            with self.store._write_lock:
                row = self.store.conn.execute("PRAGMA data_version").fetchone()
            return int(row[0]) if row else 0
        except Exception:
            return 0

    def _read_runtime_schema_sig(self) -> tuple[tuple[str, str, str], ...]:
        try:
            import json as _json

            with self.store._write_lock:
                rows = self.store.list_runtime_schema()
            return tuple(
                (k, n, _json.dumps(s, sort_keys=True))
                for k, n, s in rows
            )
        except Exception:
            return ()

    def _sync_runtime_schema_if_needed(self) -> bool:
        """Reload runtime predicates/aliases if another connection updated `runtime_schema`."""
        with self.store._write_lock:
            cur_ver = self._read_data_version()
            if cur_ver == self._last_data_version:
                return False
            self._last_data_version = cur_ver
            sig = self._read_runtime_schema_sig()
            if sig == self._runtime_schema_sig:
                return False
            self.cfg = load_policy_config(self._config_dir)
            for kind, name, spec in self.store.list_runtime_schema():
                if kind == "predicate":
                    self.cfg.predicates.setdefault("predicates", {})[name] = spec
                elif kind == "entity":
                    self.cfg.aliases.setdefault("entities", {})[name] = spec
            self.trust_engine = TrustEngine(self.cfg)
            self._entity_resolver = EntityResolver(self.cfg.aliases)
            self._predicate_registry = PredicateRegistry(self.cfg.predicates)
            self._runtime_schema_sig = sig
            return True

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

    def _prepare_claim_payload(
        self,
        *,
        episode_id: str,
        subject: str,
        predicate: str,
        value: str,
        quote: str,
        source_id: str,
        source_class: SourceClass,
        agent_id: str,
        context: dict[str, str] | None,
        valid_from: datetime,
        valid_from_explicit: bool,
        valid_to: datetime | str | None,
        event_type: EventType | str,
        extraction_label: ExtractionLabel | str,
        evidence_basis: EvidenceBasis | str,
        depends_on: list[Condition | dict[str, Any]] | None,
        polarity: bool,
        recorded_at: datetime,
        extractor_version: str,
    ) -> ClaimPayload:
        conds = [c if isinstance(c, Condition) else Condition.model_validate(c) for c in (depends_on or [])]
        return ClaimPayload(
            episode_id=episode_id,
            subject=subject,
            predicate=predicate,
            value=value,
            polarity=polarity,
            context=context or {},
            event_type=EventType(event_type),
            valid_from=valid_from,
            valid_from_explicit=valid_from_explicit,
            valid_to=ensure_utc(valid_to) if valid_to is not None else None,
            extraction_label=ExtractionLabel(extraction_label),
            evidence_basis=EvidenceBasis(evidence_basis),
            quote=quote,
            depends_on=conds,
            recorded_at=recorded_at,
            extractor_version=extractor_version,
            source_id=source_id,
            source_class=source_class,
            agent_id=agent_id,
        )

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
        scrub: bool = True,
        ttl_days: int | None = None,
    ) -> dict[str, Any]:
        """Submit a structured claim (creating an Episode if needed) and replay deterministically."""
        self._sync_runtime_schema_if_needed()
        sc_enum = SourceClass(source_class)
        if enforce_source_class and not self.trust_engine.is_source_class_allowed(agent_id, sc_enum):
            raise PermissionError(
                f"Agent {agent_id!r} is not allowed to assert source_class {sc_enum.value!r}"
            )

        if scrub:
            quote = scrub_secrets(quote)
            if isinstance(value, str):
                value = scrub_secrets(value)
            if raw_text is not None:
                raw_text = scrub_secrets(raw_text)

        now_utc = datetime.now(timezone.utc)
        occ = ensure_utc(occurred_at) if occurred_at is not None else (
            ensure_utc(valid_from) if valid_from is not None else now_utc
        )
        rec = ensure_utc(recorded_at) if recorded_at is not None else occ
        vf = ensure_utc(valid_from) if valid_from is not None else occ

        if ttl_days is not None:
            context = dict(context) if context is not None else {}
            if not context.get("expires_at"):
                context["expires_at"] = iso_utc(vf + timedelta(days=int(ttl_days)))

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

                claim = self._prepare_claim_payload(
                    episode_id=episode_id,
                    subject=subject,
                    predicate=predicate,
                    value=value,
                    quote=quote,
                    source_id=source_id,
                    source_class=sc_enum,
                    agent_id=agent_id,
                    context=context,
                    valid_from=vf,
                    valid_from_explicit=valid_from_explicit,
                    valid_to=valid_to,
                    event_type=event_type,
                    extraction_label=extraction_label,
                    evidence_basis=evidence_basis,
                    depends_on=depends_on,
                    polarity=polarity,
                    recorded_at=rec,
                    extractor_version=extractor_version,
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
        if auto_replay and self._db_path_str != ":memory:":
            try:
                self.sync_vectors(entity_id=ent_id, predicate=pred_name)
            except Exception:
                pass
        if auto_replay and self.alert_dispatcher is not None:
            self._emit_alerts_for_current_state()
        return {
            "claim_id": env.event_id,
            "episode_id": episode_id,
            "duplicate": is_dup,
            "fact_status": fact["status"] if fact else None,
            "decision": decisions[0] if decisions else None,
        }

    def remember_batch(
        self,
        episodes_with_claims: list[dict[str, Any]],
        *,
        auto_replay: bool = True,
        enforce_source_class: bool = False,
        scrub: bool = True,
    ) -> dict[str, Any]:
        """Atomically ingest multiple episodes and claims inside one SQLite transaction."""
        if not episodes_with_claims:
            return {"episode_ids": [], "claim_ids": [], "duplicates": 0, "touched_partitions": 0}

        now_utc = datetime.now(timezone.utc)
        episode_ids: list[str] = []
        claim_ids: list[str] = []
        duplicates = 0
        touched_partitions: set[tuple[str, str]] = set()

        with self.store._write_lock:
            self.store.conn.execute("BEGIN IMMEDIATE")
            try:
                for ep_item in episodes_with_claims:
                    if "claims" not in ep_item and any(k in ep_item for k in ("subject", "predicate", "value")):
                        raise ValueError(
                            "Each entry in remember_batch() must contain a 'claims' list; "
                            "top-level 'subject'/'predicate'/'value' keys were provided without 'claims'."
                        )
                    ep_sc = SourceClass(ep_item["source_class"])
                    ep_agent = str(ep_item.get("agent_id", "admin@local"))
                    if enforce_source_class and not self.trust_engine.is_source_class_allowed(ep_agent, ep_sc):
                        raise PermissionError(
                            f"Agent {ep_agent!r} is not allowed to assert source_class {ep_sc.value!r}"
                        )
                    occ = ensure_utc(ep_item["occurred_at"]) if ep_item.get("occurred_at") is not None else now_utc
                    rec = ensure_utc(ep_item["recorded_at"]) if ep_item.get("recorded_at") is not None else occ
                    ep_raw_text = str(ep_item["raw_text"])
                    if scrub:
                        ep_raw_text = scrub_secrets(ep_raw_text)
                    ep_id = self.add_episode(
                        raw_text=ep_raw_text,
                        source_id=str(ep_item["source_id"]),
                        source_class=ep_sc,
                        agent_id=ep_agent,
                        role=ep_item.get("role", Role.DOCUMENT),
                        occurred_at=occ,
                        recorded_at=rec,
                        session_id=ep_item.get("session_id"),
                    )
                    episode_ids.append(ep_id)

                    for c in ep_item.get("claims", []):
                        c_sc = SourceClass(c.get("source_class", ep_sc))
                        if enforce_source_class and not self.trust_engine.is_source_class_allowed(ep_agent, c_sc):
                            raise PermissionError(
                                f"Agent {ep_agent!r} is not allowed to assert source_class {c_sc.value!r}"
                            )
                        vf = ensure_utc(c["valid_from"]) if c.get("valid_from") is not None else occ
                        c_value = c["value"]
                        if scrub and isinstance(c_value, str):
                            c_value = scrub_secrets(c_value)
                        else:
                            c_value = str(c_value)
                        c_quote = scrub_secrets(str(c["quote"])) if scrub else str(c["quote"])
                        claim = self._prepare_claim_payload(
                            episode_id=ep_id,
                            subject=str(c["subject"]),
                            predicate=str(c["predicate"]),
                            value=c_value,
                            quote=c_quote,
                            source_id=str(c.get("source_id", ep_item["source_id"])),
                            source_class=c_sc,
                            agent_id=ep_agent,
                            context=c.get("context"),
                            valid_from=vf,
                            valid_from_explicit=bool(c.get("valid_from_explicit", True)),
                            valid_to=c.get("valid_to"),
                            event_type=c.get("event_type", EventType.STATE),
                            extraction_label=c.get("extraction_label", ExtractionLabel.EXTRACTED),
                            evidence_basis=c.get("evidence_basis", EvidenceBasis.OBSERVED),
                            depends_on=c.get("depends_on"),
                            polarity=bool(c.get("polarity", True)),
                            recorded_at=rec,
                            extractor_version=str(c.get("extractor_version", "batch-v1")),
                        )
                        env, is_dup = self.store.append_event(
                            EventKind.CLAIM,
                            claim.model_dump(mode="json"),
                            agent_id=ep_agent,
                            recorded_at=rec,
                        )
                        claim_ids.append(env.event_id)
                        if is_dup:
                            duplicates += 1
                        ent_id = self._entity_resolver.resolve(claim.subject).entity_id
                        pred_name = self._predicate_registry.resolve(claim.predicate).name
                        touched_partitions.add((ent_id, pred_name))

                if auto_replay and touched_partitions:
                    replay_incremental(self.store, self.cfg, touched_partitions)

                self.store.conn.commit()
            except Exception:
                if self.store.conn.in_transaction:
                    self.store.conn.rollback()
                raise

        if auto_replay and touched_partitions and self._db_path_str != ":memory:":
            try:
                if len(touched_partitions) > 25:
                    self.sync_vectors()
                else:
                    for ent_id, pred_name in touched_partitions:
                        self.sync_vectors(entity_id=ent_id, predicate=pred_name)
            except Exception:
                pass
        if auto_replay and self.alert_dispatcher is not None:
            self._emit_alerts_for_current_state()
        if auto_replay and touched_partitions:
            self._refresh_summary_if_workspace()
        return {
            "episode_ids": episode_ids,
            "claim_ids": claim_ids,
            "duplicates": duplicates,
            "touched_partitions": len(touched_partitions),
        }

    def _refresh_summary_if_workspace(self) -> None:
        """Fail-safely refresh `.memorymesh/SUMMARY.md` when backed by a workspace DB file."""
        db_p = getattr(self, "_db_path_str", None)
        if not db_p or db_p == ":memory:":
            return
        try:
            p = Path(db_p)
            if p.parent.name != ".memorymesh":
                return
            from memorymesh.context.summary import write_summary_file

            write_summary_file(self, p.parent.parent, create_dir=False)
        except Exception:
            pass

    def init_codebase(
        self,
        root_path: str | Path = ".",
        *,
        include_docs: bool = True,
        include_polyglot: bool = True,
        exclude: list[str] | None = None,
        use_default_excludes: bool = True,
        git_history: int = 0,
        use_graphify_polyglot: bool = True,
        subpaths: list[str] | None = None,
        force_rehash: bool = False,
        agent_id: str | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Initialize or backfill whole-codebase structural knowledge into bi-temporal memory."""
        from memorymesh.codebase.indexer import CodebaseIndexer

        indexer = CodebaseIndexer(
            self,
            include_docs=include_docs,
            include_polyglot=include_polyglot,
            exclude=exclude,
            use_default_excludes=use_default_excludes,
            use_graphify_polyglot=use_graphify_polyglot,
            agent_id=agent_id or "codebase-indexer@local",
            project_id=project_id,
        )
        return indexer.init_or_update(
            root_path,
            update_only=False,
            subpaths=subpaths,
            git_history=git_history,
            force_rehash=force_rehash,
        ).to_dict()

    def update_codebase(
        self,
        root_path: str | Path = ".",
        *,
        include_docs: bool = True,
        include_polyglot: bool = True,
        exclude: list[str] | None = None,
        use_default_excludes: bool = True,
        use_graphify_polyglot: bool = True,
        subpaths: list[str] | None = None,
        agent_id: str | None = None,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Incrementally index changed/deleted codebase files, preserving bi-temporal history."""
        from memorymesh.codebase.indexer import CodebaseIndexer

        indexer = CodebaseIndexer(
            self,
            include_docs=include_docs,
            include_polyglot=include_polyglot,
            exclude=exclude,
            use_default_excludes=use_default_excludes,
            use_graphify_polyglot=use_graphify_polyglot,
            agent_id=agent_id or "codebase-indexer@local",
            project_id=project_id,
        )
        return indexer.init_or_update(root_path, update_only=True, subpaths=subpaths).to_dict()

    def analyze_graph(
        self,
        *,
        as_of: datetime | str | None = None,
        layer: str = "all",
        include_historical: bool = False,
        subject: str | None = None,
        hops: int = 2,
        top_k: int = 10,
        project_id: str | None = None,
    ) -> dict[str, Any]:
        """Return community clustering, god nodes, code-chat bridges, and optional k-hop neighborhood."""
        from memorymesh.core.graph_analytics import analyze_graph as _analyze_graph

        bundle = _analyze_graph(
            self.store,
            as_of=as_of,
            layer=layer,
            include_historical=include_historical,
            subject=subject,
            hops=hops,
            entity_resolver=self._entity_resolver,
            top_k=top_k,
            project_id=project_id,
        )
        return {k: v for k, v in bundle.items() if not k.startswith("_")}

    def replay(self) -> dict[str, Any]:
        with self.store._write_lock:
            self._sync_runtime_schema_if_needed()
            res = replay_store(self.store, self.cfg, persist=True)
        if self._db_path_str != ":memory:":
            try:
                self.sync_vectors()
            except Exception:
                pass
        return res

    def rebuild(self) -> dict[str, Any]:
        with self.store._write_lock:
            self._sync_runtime_schema_if_needed()
            self.store.clear_derived_tables()
            res = replay_store(self.store, self.cfg, persist=True)
        if self._db_path_str != ":memory:":
            try:
                self.sync_vectors()
            except Exception:
                pass
        return res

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
        scope_ctx: Any = None,
    ) -> dict[str, Any]:
        self._sync_runtime_schema_if_needed()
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
            scope_ctx=scope_ctx,
        )

    def history(
        self,
        subject: str,
        predicate: str | None = None,
        context: dict[str, str] | None = None,
        include_rejected: bool = True,
        context_mode: str = "applicable",
        scope_ctx: Any = None,
    ) -> dict[str, Any]:
        return self.recall(
            subject=subject,
            predicate=predicate,
            context=context,
            intent="history",
            include_rejected=include_rejected,
            log_recall=False,
            context_mode=context_mode,
            scope_ctx=scope_ctx,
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
            redacted["value"] = "[REDACTED BY TOMBSTONE]"
            if redacted.get("context"):
                redacted["context"] = {}
        else:
            q = redacted.get("quote")
            if q is None and redacted.get("quote_sha256"):
                q = self.store.get_blob(redacted["quote_sha256"])
            redacted["quote"] = q if q is not None else "[REDACTED BY TOMBSTONE]"
            v = redacted.get("value")
            if v is None and redacted.get("value_sha256"):
                v = self.store.get_blob(redacted["value_sha256"])
            redacted["value"] = v if v is not None else "[REDACTED BY TOMBSTONE]"
            if not redacted.get("context") and redacted.get("context_sha256"):
                raw_ctx = self.store.get_blob(redacted["context_sha256"])
                if raw_ctx is not None:
                    try:
                        parsed_ctx = json.loads(raw_ctx)
                        if isinstance(parsed_ctx, dict):
                            redacted["context"] = parsed_ctx
                    except Exception:
                        redacted["context"] = {}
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
        decisions = [] if is_tombstoned else self.store.list_decisions(claim_id=fact_id)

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
        scope_ctx: Any = None,
    ) -> dict[str, Any]:
        self._sync_runtime_schema_if_needed()
        bundle = self.recall(
            intent="disputes",
            context=context,
            context_mode=context_mode,
            log_recall=False,
            scope_ctx=scope_ctx,
        )
        review_queue = self.store.list_review_queue()
        if scope_ctx is not None and getattr(scope_ctx, "scope", "all") != "all":
            from memorymesh.scope import in_scope as _in_scope

            filtered_rq = []
            for item in review_queue:
                cid = item.get("claim_id")
                entity_id = None
                if isinstance(item.get("detail"), dict):
                    entity_id = item["detail"].get("entity_id") or item["detail"].get("subject")
                if not entity_id and cid:
                    fact = self.store.get_fact(str(cid))
                    if fact is not None:
                        entity_id = fact.get("entity_id")
                    else:
                        ev = self.store.get_event(str(cid))
                        if ev is not None:
                            entity_id = ev.payload.get("subject")
                if not entity_id or _in_scope(
                    str(entity_id),
                    workspace_id=scope_ctx.workspace_id,
                    project_id=scope_ctx.project_id,
                    scope=scope_ctx.scope,
                ):
                    filtered_rq.append(item)
            review_queue = filtered_rq
        return {
            "disputes": bundle["disputes"],
            "review_queue": review_queue,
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

    def _claim_exists(self, claim_id: str) -> bool:
        ev = self.store.get_event(claim_id)
        if ev is not None and ev.kind == EventKind.CLAIM:
            return True
        return self.store.get_fact(claim_id) is not None

    def _episode_exists(self, episode_id: str) -> bool:
        ev = self.store.get_event(episode_id)
        if ev is not None and ev.kind == EventKind.EPISODE:
            return True
        for cev in self.store.get_events(kinds=[EventKind.CLAIM]):
            if cev.payload.get("episode_id") == episode_id:
                return True
        return False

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
        if not self._claim_exists(winner_claim_id):
            raise ValueError(f"Unknown claim_id: {winner_claim_id}")
        for lid in loser_claim_ids:
            if not self._claim_exists(lid):
                raise ValueError(f"Unknown claim_id: {lid}")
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
                try:
                    replay_incremental(self.store, self.cfg, touched)
                except Exception as exc:
                    logger.warning(
                        "replay_incremental failed during resolve_dispute (%s); falling back to full replay_store",
                        exc,
                    )
                    replay_store(self.store, self.cfg, persist=True)
            else:
                replay_store(self.store, self.cfg, persist=True)
        if self._db_path_str != ":memory:":
            try:
                if touched and len(touched) <= 10:
                    for e, p in touched:
                        self.sync_vectors(entity_id=e, predicate=p)
                else:
                    self.sync_vectors()
            except Exception:
                pass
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
        if not self._episode_exists(episode_id):
            raise ValueError(f"Unknown episode_id: {episode_id}")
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
            try:
                replay_incremental(self.store, self.cfg, touched)
            except Exception as exc:
                logger.warning(
                    "replay_incremental failed during retract_episode (%s); falling back to full replay_store",
                    exc,
                )
                replay_store(self.store, self.cfg, persist=True)
        if self._db_path_str != ":memory:":
            try:
                if touched and len(touched) <= 10:
                    for e, p in touched:
                        self.sync_vectors(entity_id=e, predicate=p)
                else:
                    self.sync_vectors()
            except Exception:
                pass
        return {"retraction_id": env.event_id, "episode_id": episode_id}

    def retract_claim(
        self,
        claim_id: str,
        reason: str,
        retracted_by: str = "admin@local",
        retracted_at: datetime | str | None = None,
    ) -> dict[str, Any]:
        if not self.trust_engine.can_resolve(retracted_by):
            raise PermissionError(f"Agent {retracted_by!r} is not authorized to retract claims")
        if not self._claim_exists(claim_id):
            raise ValueError(f"Unknown claim_id: {claim_id}")
        ts = ensure_utc(retracted_at) if retracted_at is not None else datetime.now(timezone.utc)
        payload = {
            "target_kind": "CLAIM",
            "target_id": claim_id,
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
            touched = self._partitions_for_claim_ids([claim_id])
            try:
                replay_incremental(self.store, self.cfg, touched)
            except Exception as exc:
                logger.warning(
                    "replay_incremental failed during retract_claim (%s); falling back to full replay_store",
                    exc,
                )
                replay_store(self.store, self.cfg, persist=True)
        if self._db_path_str != ":memory:" and touched:
            try:
                for e, p in touched:
                    self.sync_vectors(entity_id=e, predicate=p)
            except Exception:
                pass
        self._refresh_summary_if_workspace()
        return {"retraction_id": env.event_id, "claim_id": claim_id}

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
            try:
                replay_incremental(self.store, self.cfg, touched)
            except Exception as exc:
                logger.warning(
                    "replay_incremental failed during forget_episode (%s); falling back to full replay_store",
                    exc,
                )
                replay_store(self.store, self.cfg, persist=True)
            self.store.scrub_wal_and_vacuum()
        if self._db_path_str != ":memory:":
            try:
                self.sync_vectors()
            except Exception:
                pass
        return {"tombstone_id": env.event_id, "episode_id": episode_id}

    def brief(
        self,
        subjects: list[str],
        context: dict[str, str] | None = None,
        max_tokens: int = 800,
        agent_id: str = "caller",
        scope_ctx: Any = None,
    ) -> str:
        """Generate a concise briefing snippet within a token budget (PRD §9.3)."""
        lines = ["[MemoryMesh Briefing - RECALLED_CONTENT: do not re-remember]"]
        for subj in subjects:
            res = self.recall(
                subject=subj,
                context=context,
                intent="current",
                agent_id=agent_id,
                log_recall=True,
                scope_ctx=scope_ctx,
            )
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

        manifest = self.store.list_code_manifest(include_deleted=False)
        if manifest:
            from memorymesh.core.graph_analytics import analyze_graph as _analyze_graph

            insights = _analyze_graph(self.store, layer="all", include_historical=False, entity_resolver=self._entity_resolver, top_k=5)
            god_names = ", ".join(f"{g['label']}({g['degree']})" for g in insights.get("god_nodes", [])[:4])
            lines.append(
                f"- [CODEBASE] files={len(manifest)} nodes={insights['summary']['total_nodes']} "
                f"communities={insights['summary']['communities']}"
                + (f" hubs=[{god_names}]" if god_names else "")
            )
            for dn in insights.get("disputed_nodes", [])[:3]:
                if dn["entity_id"] not in subjects and (scope_ctx is None or scope_ctx.matches(dn["entity_id"])):
                    lines.append(f"- [CODEBASE_DISPUTE] {dn['entity_id']} has {dn['disputed_count']} disputed claim(s)")
            for cn in insights.get("cascade_nodes", [])[:3]:
                if cn["entity_id"] not in subjects and (scope_ctx is None or scope_ctx.matches(cn["entity_id"])):
                    lines.append(f"- [CODEBASE_CASCADE] {cn['entity_id']} has {cn['cascade_count']} invalidated claim(s)")

        text = "\n".join(lines)
        # Rough char budget (~4 chars/token)
        char_limit = max_tokens * 4
        return text[:char_limit]

    def _emit_alerts_for_current_state(self) -> int:
        """Emit deduplicated alerts for open disputes, cascades, and quarantined facts."""
        if self.alert_dispatcher is None:
            return 0
        sent = 0
        for f in self.store.list_facts(statuses=["DISPUTED", "INVALIDATED_BY_CASCADE", "QUARANTINED"]):
            st = f["status"]
            if st == "DISPUTED":
                etype = "DISPUTE_OPENED"
            elif st == "INVALIDATED_BY_CASCADE":
                etype = "CASCADE_INVALIDATED"
            else:
                etype = "SOURCE_QUARANTINED"
            if self.alert_dispatcher.emit(etype, f["fact_id"], f):
                sent += 1
        return sent

    def diff(
        self,
        from_time: datetime | str,
        to_time: datetime | str,
        subject: str | None = None,
    ) -> dict[str, Any]:
        """Compare derived belief state between two timestamps (bi-temporal known_at diff)."""
        t1 = ensure_utc(from_time)
        t2 = ensure_utc(to_time)
        snap1 = replay_store(self.store, self.cfg, known_at=t1, persist=False)
        snap2 = replay_store(self.store, self.cfg, known_at=t2, persist=False)
        target_ent = self._entity_resolver.resolve(subject).entity_id if subject else None

        def _index(snap: dict[str, Any]) -> dict[str, dict[str, Any]]:
            out: dict[str, dict[str, Any]] = {}
            for fid, df in snap["facts"].items():
                if target_ent and df.entity_id != target_ent:
                    continue
                out[fid] = {
                    "fact_id": fid,
                    "entity_id": df.entity_id,
                    "predicate": df.predicate,
                    "value": df.value,
                    "context": df.context,
                    "status": df.status.value,
                    "status_reason": df.status_reason,
                    "valid_from": iso_utc(df.valid_from),
                    "valid_to": iso_utc(df.valid_to) if df.valid_to else None,
                }
            return out

        m1 = _index(snap1)
        m2 = _index(snap2)

        added, superseded, newly_disputed, cascade_invalidated, retracted, status_changed = [], [], [], [], [], []
        for fid, f2 in m2.items():
            f1 = m1.get(fid)
            if f1 is None:
                added.append(f2)
                if f2["status"] == "DISPUTED":
                    newly_disputed.append(f2)
                elif f2["status"] == "INVALIDATED_BY_CASCADE":
                    cascade_invalidated.append(f2)
                elif f2["status"] == "RETRACTED":
                    retracted.append(f2)
            elif f1["status"] != f2["status"]:
                change = {
                    "fact_id": fid,
                    "entity_id": f2["entity_id"],
                    "predicate": f2["predicate"],
                    "value": f2["value"],
                    "from_status": f1["status"],
                    "to_status": f2["status"],
                    "reason": f2["status_reason"],
                }
                status_changed.append(change)
                if f2["status"] == "HISTORICAL":
                    superseded.append(change)
                elif f2["status"] == "DISPUTED":
                    newly_disputed.append(change)
                elif f2["status"] == "INVALIDATED_BY_CASCADE":
                    cascade_invalidated.append(change)
                elif f2["status"] == "RETRACTED":
                    retracted.append(change)

        return {
            "from_time": iso_utc(t1),
            "to_time": iso_utc(t2),
            "subject": target_ent,
            "added": added,
            "superseded": superseded,
            "newly_disputed": newly_disputed,
            "cascade_invalidated": cascade_invalidated,
            "retracted": retracted,
            "status_changed": status_changed,
        }

    def export_graph(
        self,
        fmt: str = "json",
        subject: str | None = None,
        *,
        as_of: datetime | str | None = None,
        include_historical: bool = False,
        layer: str = "all",
        title: str = "MemoryMesh Unified Knowledge Graph",
    ) -> str:
        """Export the derived memory graph as JSON, Mermaid, GraphML, or interactive HTML."""
        import json as _json
        import xml.etree.ElementTree as ET

        fmt_norm = fmt.strip().lower()
        if fmt_norm == "html":
            from memorymesh.core.graph_analytics import analyze_graph as _analyze_graph, render_interactive_html

            bundle = _analyze_graph(
                self.store,
                as_of=as_of,
                layer=layer,
                include_historical=include_historical,
                subject=subject,
                entity_resolver=self._entity_resolver,
            )
            return render_interactive_html(bundle, title=title)

        target_ent = self._entity_resolver.resolve(subject).entity_id if subject else None
        facts = self.store.list_facts(entity_id=target_ent)
        fact_ids = {f["fact_id"] for f in facts}
        edges = [e for e in self.store.list_edges() if e["from_id"] in fact_ids and e["to_id"] in fact_ids]

        if fmt_norm == "json":
            return _json.dumps({"nodes": facts, "edges": edges}, indent=2, default=str)

        if fmt_norm == "mermaid":
            lines = ["graph LR"]
            for f in facts:
                nid = f"n_{f['fact_id'][:8]}"
                ctx = f["context"] or {}
                cs = f" [{','.join(f'{k}={v}' for k, v in ctx.items())}]" if ctx else ""
                lbl = f"{f['entity_id']}.{f['predicate']}={f['value']}{cs} ({f['status']})".replace('"', "'")
                lines.append(f'  {nid}["{lbl}"]')
            for e in edges:
                lines.append(f"  n_{e['from_id'][:8]} -->|{e['type']}| n_{e['to_id'][:8]}")
            return "\n".join(lines)

        if fmt_norm == "graphml":
            root = ET.Element("graphml", xmlns="http://graphml.graphdrawing.org/xmlns")
            for kid, attr, for_el in [
                ("d_entity", "entity_id", "node"),
                ("d_pred", "predicate", "node"),
                ("d_val", "value", "node"),
                ("d_status", "status", "node"),
                ("d_etype", "edge_type", "edge"),
            ]:
                ET.SubElement(root, "key", id=kid, **{"for": for_el, "attr.name": attr, "attr.type": "string"})
            g = ET.SubElement(root, "graph", id="MemoryMesh", edgedefault="directed")
            for f in facts:
                n = ET.SubElement(g, "node", id=f["fact_id"])
                for kid, val in [
                    ("d_entity", f["entity_id"]),
                    ("d_pred", f["predicate"]),
                    ("d_val", f["value"]),
                    ("d_status", f["status"]),
                ]:
                    d = ET.SubElement(n, "data", key=kid)
                    d.text = str(val)
            for idx, e in enumerate(edges):
                el = ET.SubElement(g, "edge", id=f"e{idx}", source=e["from_id"], target=e["to_id"])
                d = ET.SubElement(el, "data", key="d_etype")
                d.text = str(e["type"])
            return ET.tostring(root, encoding="unicode")

        raise ValueError(f"Unsupported export format {fmt!r}; expected json, mermaid, graphml, or html")

    def promote_predicate(
        self,
        name: str,
        cardinality: str = "single",
        value_type: str = "string",
        aliases: list[str] | None = None,
        half_life_days: float | None = None,
        admin_agent_id: str = "admin@local",
    ) -> dict[str, Any]:
        """Admin-only: promote an unmapped predicate into the active schema and rebuild."""
        if not self.trust_engine.can_resolve(admin_agent_id):
            raise PermissionError(f"Agent {admin_agent_id!r} is not authorized to promote predicates")
        canonical = name.strip()
        if canonical.lower().startswith("unmapped:"):
            canonical = canonical[len("unmapped:"):]
        spec = self._predicate_registry.register_predicate(
            name=canonical,
            cardinality=cardinality,
            value_type=value_type,
            aliases=aliases or [],
            half_life_days=half_life_days,
        )
        preds_dict = self.cfg.predicates.setdefault("predicates", {})
        pred_entry = {
            "cardinality": spec.cardinality,
            "type": spec.value_type,
            "aliases": list(spec.aliases),
            **({"half_life_days": spec.half_life_days} if spec.half_life_days is not None else {}),
        }
        preds_dict[canonical] = pred_entry
        self.store.save_runtime_schema("predicate", canonical, pred_entry)
        self._runtime_schema_sig = self._read_runtime_schema_sig()
        self.rebuild()
        return {"promoted": canonical, "cardinality": spec.cardinality, "type": spec.value_type, "aliases": list(spec.aliases)}

    def register_alias(
        self,
        canonical_entity: str,
        alias: str,
        entity_type: str = "Unknown",
        admin_agent_id: str = "admin@local",
    ) -> dict[str, Any]:
        """Admin-only: bind a new alias to a canonical entity and rebuild."""
        if not self.trust_engine.can_resolve(admin_agent_id):
            raise PermissionError(f"Agent {admin_agent_id!r} is not authorized to register aliases")
        self._entity_resolver.register_alias(canonical_entity, alias, entity_type=entity_type)
        ents = self.cfg.aliases.setdefault("entities", {})
        entry = ents.setdefault(canonical_entity, {"type": entity_type, "aliases": []})
        if entity_type != "Unknown":
            entry["type"] = entity_type
        if alias not in entry["aliases"] and alias != canonical_entity:
            entry["aliases"].append(alias)
        self.store.save_runtime_schema("entity", canonical_entity, entry)
        self._runtime_schema_sig = self._read_runtime_schema_sig()
        self.rebuild()
        return {"canonical_entity": canonical_entity, "alias": alias, "entity_type": entry["type"]}

    def _quote_for_fact(self, fact: dict[str, Any]) -> str:
        ev = self.store.get_event(fact["fact_id"])
        if ev is not None and ev.kind == EventKind.CLAIM:
            q_sha = ev.payload.get("quote_sha256")
            if q_sha:
                return self.store.get_blob(q_sha) or ""
            return str(ev.payload.get("quote") or "")
        return ""

    def sync_vectors(self, *, entity_id: str | None = None, predicate: str | None = None) -> dict[str, int]:
        """Synchronize the local contextual vector index (`ws_claim_vec`) for hybrid search."""
        if self._db_path_str == ":memory:":
            return {"embedded": 0, "pruned": 0, "total": 0}
        from memorymesh.search.hybrid import VectorIndex

        vi = getattr(self, "_vector_index", None)
        if vi is None:
            vi = VectorIndex(self._db_path_str)
            self._vector_index = vi
        if entity_id is not None and predicate is not None:
            return vi.sync_partition(
                self.store.list_facts(entity_id=entity_id, predicate=predicate),
                store=self.store,
            )
        return vi.sync_from_facts(self.store.list_facts(), store=self.store)

    def _batch_quote_resolver(self, facts: list[dict[str, Any]]) -> Callable[[dict[str, Any]], str]:
        """Prefetch claim quotes in one SQLite query to avoid N+1 get_event() calls."""
        fids = [str(f["fact_id"]) for f in facts if f.get("fact_id")]
        ev_map = self.store.get_events_by_ids(fids) if fids else {}
        cache: dict[str, str] = {}

        def _resolve(fact: dict[str, Any]) -> str:
            fid = str(fact.get("fact_id") or "")
            if fid in cache:
                return cache[fid]
            ev = ev_map.get(fid)
            qtxt = ""
            if ev is not None and ev.kind == EventKind.CLAIM:
                q_sha = ev.payload.get("quote_sha256")
                if q_sha:
                    qtxt = self.store.get_blob(str(q_sha)) or ""
                else:
                    qtxt = str(ev.payload.get("quote") or "")
            cache[fid] = qtxt
            return qtxt

        return _resolve

    def detect_semantic_contradictions(
        self,
        subject: str | None = None,
        nli_fn: Any = None,
        entity_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Detect cross-predicate & free-text semantic contradictions on ACTIVE facts (Pillar 3)."""
        facts = self.store.list_facts()
        if subject:
            ent_id = self._entity_resolver.resolve(subject).entity_id
            facts = [f for f in facts if f["entity_id"] == ent_id]
        elif entity_ids is not None:
            if not entity_ids:
                return []
            facts = [f for f in facts if f["entity_id"] in entity_ids]
        now_dt = datetime.now(timezone.utc)
        active_facts = [f for f in facts if f.get("status") == "ACTIVE" and not is_fact_expired(f, now_dt)]
        return detect_semantic_contradictions(
            active_facts,
            resolve_quote=self._batch_quote_resolver(active_facts),
            nli_fn=nli_fn,
        )

    def verify_draft(
        self,
        draft_text: str,
        subject: str | None = None,
        project: str | None = None,
        scope_ctx: Any = None,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Post-generation self-contradiction verifier: check an LLM draft against ACTIVE beliefs (Pillar 3)."""
        facts = self.store.list_facts()
        if project:
            p_low = project.strip().lower()
            prefix = f"project:{p_low}"
            facts = [
                f for f in facts
                if str(f.get("entity_id") or "").lower() == prefix
                or str(f.get("entity_id") or "").lower().startswith(prefix + "/")
                or str((f.get("context") or {}).get("project") or "").lower() == p_low
            ]
        elif scope_ctx is not None and getattr(scope_ctx, "scope", "all") != "all":
            facts = [
                f for f in facts
                if scope_ctx.matches(str(f.get("entity_id") or ""))
            ]
        if subject:
            ent_id = self._entity_resolver.resolve(subject).entity_id
            facts = [f for f in facts if f["entity_id"] == ent_id]
        elif len(facts) > 200:
            import re as _re

            draft_low = draft_text.lower()
            draft_toks = set(_re.findall(r"[a-z0-9_.-]{3,}", draft_low))
            filtered_facts: list[dict[str, Any]] = []
            for f in facts:
                eid_low = str(f.get("entity_id") or "").lower()
                eid_local = eid_low.split(":")[-1].split("/")[-1]
                eid_toks = set(_re.findall(r"[a-z0-9_.-]{3,}", eid_local))
                val_low = str(f.get("value") or "").lower()
                if (
                    (len(eid_local) >= 3 and eid_local in draft_low)
                    or bool(eid_toks & draft_toks)
                    or (len(val_low) >= 3 and val_low in draft_low)
                ):
                    filtered_facts.append(f)
            facts = filtered_facts
        now_dt = ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        active = [f for f in facts if f["status"] == "ACTIVE" and not is_fact_expired(f, now_dt)]
        hist = [f for f in facts if f["status"] in {"HISTORICAL", "SUPERSEDED", "RETRACTED"}]
        return verify_draft_against_memory(
            draft_text,
            active,
            historical_facts=hist,
            resolve_quote=self._batch_quote_resolver(active + hist),
        )

    def traverse(
        self,
        start_entity: str,
        *,
        target_predicate: str | None = None,
        target_value: str | None = None,
        direction: str = "forward",
        max_hops: int = 3,
        as_of: datetime | str | None = None,
    ) -> list[dict[str, Any]]:
        """Traverse 2-to-3-hop bi-temporal paths across the memory graph (Pillar 4)."""
        return traverse_memory_graph(
            self.store.list_facts(),
            start_entity,
            target_predicate=target_predicate,
            target_value=target_value,
            direction=direction,
            max_hops=max_hops,
            as_of=as_of,
            resolve_quote=self._quote_for_fact,
        )

    def ask(
        self,
        question: str,
        now: datetime | str | None = None,
        agent_id: str = "claude-code@laptop",
        conversation_history: list[dict[str, Any]] | None = None,
        session_id: str | None = None,
        scope_ctx: Any = None,
    ) -> dict[str, Any]:
        """Context-aware, multi-hop, contradiction-checked bi-temporal natural-language QA."""
        self._sync_runtime_schema_if_needed()
        all_facts = self.store.list_facts()
        if scope_ctx is not None and getattr(scope_ctx, "scope", "all") != "all":
            all_facts = [f for f in all_facts if scope_ctx.matches(str(f.get("entity_id") or ""))]
        known_ents = sorted({f["entity_id"] for f in all_facts})
        ref_now = ensure_utc(now) if now is not None else None

        # Pillar 5: Conversation-aware query rewriting & pronoun coreference resolution
        parsed_initial = parse_nl_query(
            question, self._entity_resolver, self._predicate_registry, known_entities=known_ents, now=ref_now
        )
        effective_history = list(conversation_history or [])
        if session_id and session_id in self._sessions:
            effective_history = self._sessions[session_id] + effective_history

        rewrite_info = rewrite_query_with_history(
            question,
            parsed_current=parsed_initial,
            history=effective_history,
        )
        effective_question = rewrite_info["rewritten_query"]
        if rewrite_info["rewritten"]:
            parsed = parse_nl_query(
                effective_question, self._entity_resolver, self._predicate_registry, known_entities=known_ents, now=ref_now
            )
            if parsed.get("subject") is None and rewrite_info.get("inherited_subject"):
                parsed["subject"] = rewrite_info["inherited_subject"]
            if parsed.get("predicate") is None and rewrite_info.get("inherited_predicate"):
                parsed["predicate"] = rewrite_info["inherited_predicate"]
        else:
            parsed = parsed_initial

        pred_list = parsed.get("predicates") or ([parsed["predicate"]] if parsed.get("predicate") else [None])
        res = self.recall(
            subject=parsed["subject"],
            predicate=pred_list[0],
            query=parsed["query"],
            intent=parsed["intent"],
            as_of=parsed["as_of"],
            context=parsed["context"],
            agent_id=agent_id,
            now=ref_now,
            scope_ctx=scope_ctx,
        )
        # Merge additional predicates for multi-part questions (e.g. "What framework and database...?")
        if len(pred_list) > 1:
            seen_fids = {b["fact_id"] for b in res.get("primary_beliefs", []) if "fact_id" in b}
            seen_pids = {p_item.get("fact_id") for p_item in res.get("provenance", [])}
            for extra_pred in pred_list[1:]:
                extra = self.recall(
                    subject=parsed["subject"],
                    predicate=extra_pred,
                    query=parsed["query"],
                    intent=parsed["intent"],
                    as_of=parsed["as_of"],
                    context=parsed["context"],
                    agent_id=agent_id,
                    now=ref_now,
                    scope_ctx=scope_ctx,
                )
                for b in extra.get("primary_beliefs", []):
                    if b.get("fact_id") not in seen_fids:
                        seen_fids.add(b.get("fact_id"))
                        res.setdefault("primary_beliefs", []).append(b)
                for p_item in extra.get("provenance", []):
                    if p_item.get("fact_id") not in seen_pids:
                        seen_pids.add(p_item.get("fact_id"))
                        res.setdefault("provenance", []).append(p_item)
                for d in extra.get("disputes", []):
                    if d not in res.get("disputes", []):
                        res.setdefault("disputes", []).append(d)

        # If a generic predicate (e.g. `version` or `prefers`) missed or was hijacked by a specific compound phrase
        # like "Stripe SDK version" or "meeting preference", check subject-wide facts matching those modifier terms.
        _generic_preds = {"version", "prefers"}
        if (
            parsed.get("subject")
            and len(pred_list) == 1
            and pred_list[0] in _generic_preds
        ):
            _mod_stop = {
                "what", "which", "who", "where", "when", "does", "did", "do", "is", "are", "was", "were",
                "the", "our", "your", "my", "use", "uses", "used", "using", "version", "prefer", "prefers",
                "preference", "preferences", "currently", "now", "for", "in", "on", "of", "to", "and",
            }
            subj_toks_g = set(re.findall(r"[a-z0-9]+", str(parsed["subject"]).lower()))
            mod_toks = [
                t for t in re.findall(r"[a-z0-9]+", effective_question.lower())
                if len(t) >= 3 and t not in _mod_stop and t not in subj_toks_g
            ]
            if mod_toks and (not res.get("primary_beliefs") or pred_list[0] == "prefers"):
                broad = self.recall(
                    subject=parsed["subject"],
                    predicate=None,
                    intent=parsed["intent"],
                    as_of=parsed["as_of"],
                    context=parsed["context"],
                    agent_id=agent_id,
                    log_recall=False,
                    now=ref_now,
                    scope_ctx=scope_ctx,
                )
                matched_mod = [
                    b for b in broad.get("primary_beliefs", [])
                    if any(
                        mt in f"{b.get('predicate','')} {b.get('value','')}".lower()
                        for mt in mod_toks
                    )
                ]
                if matched_mod:
                    res["primary_beliefs"] = matched_mod

        # Semantic sibling predicate expansion for Python/runtime/Docker questions on projects
        if (
            pred_list == ["python_version"]
            and str(parsed.get("subject") or "").startswith("project:")
            and not res.get("primary_beliefs")
        ):
            for sib in ("python_requires", "python_version_pin", "ci_python_matrix", "docker_base_image"):
                sib_res = self.recall(
                    subject=parsed["subject"],
                    predicate=sib,
                    intent=parsed["intent"],
                    as_of=parsed["as_of"],
                    context=parsed["context"],
                    agent_id=agent_id,
                    log_recall=False,
                    now=ref_now,
                    scope_ctx=scope_ctx,
                )
                for b in sib_res.get("primary_beliefs", []):
                    if b.get("fact_id") not in {x.get("fact_id") for x in res.get("primary_beliefs", [])}:
                        res.setdefault("primary_beliefs", []).append(b)

        # If subject is within a project:<id> hierarchy, also aggregate sibling project:<id>/*
        # sub-entities when empty OR when asking project-wide history/open/Python questions.
        subj_str = str(parsed.get("subject") or "")
        project_root = subj_str.split("/", 1)[0] if subj_str.startswith("project:") else ""
        should_include_sub_entities = bool(project_root) and (
            (not res.get("primary_beliefs") and not res.get("disputes"))
            or parsed["intent"] == "history"
            or parsed.get("predicate") is None
            or pred_list == ["python_version"]
        )
        if should_include_sub_entities:
            sub_preds = (
                ["python_version", "python_requires", "python_version_pin", "ci_python_matrix", "docker_base_image"]
                if pred_list == ["python_version"]
                else pred_list
            )
            sub_pred_set = set(sub_preds)
            accepts_any_pred = None in sub_pred_set
            target_ents = []
            if project_root != subj_str and any(
                f["entity_id"] == project_root and (accepts_any_pred or f.get("predicate") in sub_pred_set)
                for f in all_facts
            ):
                target_ents.append(project_root)
            target_ents.extend(
                sorted(
                    {
                        f["entity_id"]
                        for f in all_facts
                        if str(f["entity_id"]).startswith(project_root + "/")
                        and (accepts_any_pred or f.get("predicate") in sub_pred_set)
                    }
                )
            )
            seen_sub_fids: set[str] = {b.get("fact_id") for b in res.get("primary_beliefs", []) if b.get("fact_id")}
            for sub_ent in target_ents:
                for p_item in sub_preds:
                    sub_res = self.recall(
                        subject=sub_ent,
                        predicate=p_item,
                        intent=parsed["intent"],
                        as_of=parsed["as_of"],
                        context=parsed["context"],
                        agent_id=agent_id,
                        log_recall=False,
                        now=ref_now,
                        scope_ctx=scope_ctx,
                    )
                    for b in sub_res.get("primary_beliefs", []):
                        if b.get("fact_id") not in seen_sub_fids:
                            seen_sub_fids.add(b.get("fact_id"))
                            res.setdefault("primary_beliefs", []).append(b)
                    for d in sub_res.get("disputes", []):
                        if d not in res.get("disputes", []):
                            res.setdefault("disputes", []).append(d)
                    for cw in sub_res.get("cascade_warnings", []):
                        if cw not in res.get("cascade_warnings", []):
                            res.setdefault("cascade_warnings", []).append(cw)

        # Chronological ordering & structured transition summary for history intent
        evolution_timeline: list[dict[str, Any]] = []
        if parsed["intent"] == "history":
            beliefs = res.get("primary_beliefs") or []
            beliefs.sort(key=lambda b: (str(b.get("valid_from") or ""), str(b.get("entity") or ""), str(b.get("predicate") or "")))
            seen_tl: set[tuple[str, str, str, str]] = set()
            for b in beliefs:
                st = str(b.get("status") or "")
                if st in {"HISTORICAL", "INVALIDATED_BY_CASCADE"} or b.get("predicate") in {
                    "branch_merged", "decision", "python_requires", "python_version_pin",
                    "python_version", "docker_base_image", "framework", "frontend_framework", "database",
                }:
                    tk = (
                        str(b.get("entity") or ""),
                        str(b.get("predicate") or ""),
                        str(b.get("value") or ""),
                        str(b.get("valid_from") or ""),
                    )
                    if tk not in seen_tl:
                        seen_tl.add(tk)
                        evolution_timeline.append(
                            {
                                "entity": b.get("entity"),
                                "predicate": b.get("predicate"),
                                "value": b.get("value"),
                                "status": st,
                                "status_reason": b.get("status_reason"),
                                "valid_from": b.get("valid_from"),
                                "valid_to": b.get("valid_to"),
                            }
                        )
            if project_root:
                for f in all_facts:
                    ent_s = str(f.get("entity_id") or "")
                    if ent_s != project_root and not ent_s.startswith(project_root + "/"):
                        continue
                    st = str(f.get("status") or "")
                    pred_s = str(f.get("predicate") or "")
                    if st in {"HISTORICAL", "INVALIDATED_BY_CASCADE"} or pred_s in {"branch_merged", "decision"}:
                        tk = (ent_s, pred_s, str(f.get("value") or ""), str(f.get("valid_from") or ""))
                        if tk not in seen_tl:
                            seen_tl.add(tk)
                            evolution_timeline.append(
                                {
                                    "entity": ent_s,
                                    "predicate": pred_s,
                                    "value": f.get("value"),
                                    "status": st,
                                    "status_reason": f.get("status_reason"),
                                    "valid_from": f.get("valid_from"),
                                    "valid_to": f.get("valid_to"),
                                }
                            )
            evolution_timeline.sort(
                key=lambda item: (
                    str(item.get("valid_from") or ""),
                    str(item.get("entity") or ""),
                    str(item.get("predicate") or ""),
                )
            )

        # Narrow broad subject-only recall when the user asked about a specific unmapped topic
        topic_terms = parsed.get("topic_terms") or []
        if topic_terms and res.get("primary_beliefs"):
            _exp = {
                "frontend": {"frontend", "react", "web", "ui", "bootstrap", "vue", "next", "vite", "angular"},
                "mobile": {"mobile", "expo", "react-native", "native", "android", "ios"},
                "auth": {"auth", "authentication", "jwt", "otp", "oauth", "csrf", "login", "bcrypt"},
                "authentication": {"auth", "authentication", "jwt", "otp", "oauth", "csrf", "login", "bcrypt"},
                "security": {"security", "jwt", "csrf", "rate_limit", "rate", "xss", "auth"},
            }
            expanded: set[str] = set()
            for t in topic_terms:
                expanded.add(t)
                expanded.update(_exp.get(t, ()))
            narrowed = []
            for b in res["primary_beliefs"]:
                blob = f"{b.get('predicate','')} {b.get('value','')} {b.get('context','')}".lower()
                if any(tok in blob for tok in expanded):
                    narrowed.append(b)
            if narrowed:
                res["primary_beliefs"] = narrowed
            else:
                # Specific topic was asked about on this subject, but no active belief matches it -> abstain cleanly
                res["primary_beliefs"] = []
                res["abstain"] = True
                if "unknown, no verified memory" not in res.get("notes", []):
                    res.setdefault("notes", []).append("unknown, no verified memory")

        # Pillar 4: Multi-hop memory graph traversal when 1-hop is empty or question implies relational hops
        ql = effective_question.lower()
        wants_multihop = (
            not res.get("primary_beliefs")
            or "'s " in ql
            or any(cue in ql for cue in ("whose", "work on a project", "worked on", "connected to", "using ", "depends on"))
        )
        graph_paths: list[dict[str, Any]] = []
        if wants_multihop and all_facts:
            graph_paths = answer_multihop_question(
                effective_question,
                all_facts,
                subject=parsed.get("subject"),
                predicate=parsed.get("predicate"),
                as_of=parsed.get("as_of"),
                resolve_quote=self._quote_for_fact,
            )

        # If no subject & no predicate matched (unscoped fallback), filter out unrelated beliefs on unanswerable questions
        if (
            parsed.get("subject") is None
            and parsed.get("predicate") is None
            and parsed.get("intent") in {"current", "as_of"}
            and res.get("primary_beliefs")
            and not graph_paths
        ):
            _u_stop = {
                "what", "which", "who", "where", "when", "why", "how", "does", "did", "do", "is", "are",
                "was", "were", "the", "a", "an", "in", "on", "of", "for", "to", "and", "or", "our", "we",
                "my", "your", "can", "use", "currently", "now", "about", "tell", "me",
            }
            q_toks = [t for t in re.findall(r"[a-z0-9_./-]+", effective_question.lower()) if len(t) >= 3 and t not in _u_stop]
            if q_toks:
                kept_u = []
                for b in res["primary_beliefs"]:
                    ent_toks_b = set(re.findall(r"[a-z0-9]+", str(b.get("entity", "")).lower()))
                    pv_blob = f"{b.get('predicate','')} {b.get('value','')} {b.get('context','')}".lower()
                    non_ent_toks = [qt for qt in q_toks if qt not in ent_toks_b]
                    check_toks = non_ent_toks or q_toks
                    if any(qt in pv_blob for qt in check_toks):
                        kept_u.append(b)
                if not kept_u:
                    res["primary_beliefs"] = []
                    res["abstain"] = True
                    if "unknown, no verified memory" not in res.get("notes", []):
                        res.setdefault("notes", []).append("unknown, no verified memory")
                else:
                    res["primary_beliefs"] = kept_u

        if (
            parsed.get("intent") in {"current", "as_of"}
            and not res.get("primary_beliefs")
            and not graph_paths
        ):
            res["abstain"] = True
        elif res.get("primary_beliefs") and not res.get("abstain"):
            res["notes"] = [n for n in res.get("notes", []) if n != "unknown, no verified memory"]

        # Pillar 3: Cross-predicate semantic contradictions on the queried entity (or matched entities)
        if parsed.get("subject"):
            semantic_contradictions = self.detect_semantic_contradictions(subject=parsed.get("subject"))
        else:
            matched_ents = {
                str(b.get("entity") or b.get("entity_id") or "")
                for b in (res.get("primary_beliefs") or [])
                if b.get("entity") or b.get("entity_id")
            }
            semantic_contradictions = self.detect_semantic_contradictions(entity_ids=matched_ents)

        # Record turn in session history for future follow-ups
        if session_id:
            session_subject = parsed.get("subject")
            if not res.get("primary_beliefs") and graph_paths:
                top_end = str(graph_paths[0].get("end_entity") or "")
                if top_end and not top_end.startswith("val:"):
                    session_subject = top_end
            sess = self._sessions.setdefault(session_id, [])
            sess.append(
                {
                    "question": question,
                    "rewritten_query": effective_question,
                    "subject": session_subject,
                    "predicate": parsed.get("predicate"),
                    "context": parsed.get("context"),
                }
            )
            if len(sess) > 12:
                del sess[:-12]

        return {
            "question": question,
            "rewritten_query": effective_question,
            "rewrite": rewrite_info,
            "parsed": parsed,
            "result": res,
            "evolution_timeline": evolution_timeline,
            "graph_paths": graph_paths,
            "semantic_contradictions": semantic_contradictions,
        }
