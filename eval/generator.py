"""Templated benchmark generator (300+ cases) and independent held-out set (60+ cases) (PRD §15.1)."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

from memorymesh.core.events import EventType, EvidenceBasis, SourceClass


@dataclass
class EvalClaimSpec:
    subject: str
    predicate: str
    value: str
    quote: str
    source_id: str
    source_class: SourceClass
    agent_id: str
    valid_from: str
    valid_to: str | None = None
    valid_from_explicit: bool = True
    event_type: EventType = EventType.STATE
    context: dict[str, str] = field(default_factory=dict)
    recorded_at: str | None = None
    depends_on: list[dict[str, Any]] = field(default_factory=list)
    polarity: bool = True
    evidence_basis: EvidenceBasis = EvidenceBasis.OBSERVED
    recall_before: bool = False


@dataclass
class EvalCase:
    case_id: str
    category: str
    claims: list[EvalClaimSpec]
    query_subject: str
    query_predicate: str
    query_context: dict[str, str]
    query_intent: str  # "current" | "as_of" | "known_at"
    query_time: str
    known_at: str | None
    expected_values: set[str]
    expected_abstain: bool = False
    expected_stale_values: set[str] = field(default_factory=set)
    unrelated_check: tuple[str, str, str] | None = None  # (subject, predicate, expected_val)
    is_held_out: bool = False
    expected_polarities: dict[str, bool] | None = None
    post_actions: list[str] = field(default_factory=list)
    expected_review_kinds: set[str] = field(default_factory=set)
    expected_ambiguous: bool = False
    expected_max_confidence: float | None = None


def generate_benchmark_cases(n_cases: int = 320, seed: int = 2026) -> list[EvalCase]:
    """Generate >=300 conflict-resolution test cases across 17 categories."""
    rng = random.Random(seed)
    cases: list[EvalCase] = []
    categories = [
        "update",
        "correction",
        "scope",
        "poisoning",
        "poisoned_correction",
        "dispute",
        "backfill",
        "refinement",
        "cascade",
        "near_threshold_dispute",
        "near_threshold_reject",
        "hierarchical_scope",
        "echo_defense",
        "multi_hop_cascade",
        "polarity_negation",
        "revision_as_of",
        "bitemporal_known_at",
    ]
    versions = [("3.8", "3.9"), ("3.9", "3.10"), ("3.10", "3.12"), ("3.11", "3.13")]
    ports = [("5432", "5433"), ("6379", "6380"), ("8080", "8443")]

    for i in range(n_cases):
        cat = categories[i % len(categories)]
        cid = f"gen_{i:03d}_{cat}"
        v_old, v_new = rng.choice(versions)
        p_old, p_new = rng.choice(ports)
        srv = rng.choice(["Server A", "Server B"])
        env = rng.choice(["prod", "staging"])

        if cat == "update":
            claims = [
                EvalClaimSpec(srv, "owner", "Platform", "owner Platform", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z"),
                EvalClaimSpec(srv, "python_version", v_old, f"{srv} uses {v_old}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "python_version", v_new, f"{srv} migrated to {v_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-06-01T00:00:00Z", event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "python_version", {"env": env}, "current", "2026-12-01T00:00:00Z", None, {v_new}, expected_stale_values={v_old}, unrelated_check=(srv, "owner", "Platform")))

        elif cat == "correction":
            claims = [
                EvalClaimSpec("db-1", "db_port", p_old, f"db-1 port {p_old}", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-03-01T00:00:00Z"),
                EvalClaimSpec("db-1", "db_port", p_new, f"Correction: port {p_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-03-01T00:00:00Z", event_type=EventType.CORRECTION),
            ]
            # Retracted p_old must NEVER appear even in as_of(2026-03-15)
            cases.append(EvalCase(cid, cat, claims, "db-1", "db_port", {}, "as_of", "2026-03-15T00:00:00Z", None, {p_new}, expected_stale_values={p_old}))

        elif cat == "scope":
            claims = [
                EvalClaimSpec(srv, "python_version", v_old, f"prod {v_old}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-02-01T00:00:00Z", context={"env": "prod"}),
                EvalClaimSpec(srv, "python_version", v_new, f"staging {v_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-02-05T00:00:00Z", context={"env": "staging"}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "python_version", {"env": "prod"}, "current", "2026-12-01T00:00:00Z", None, {v_old}, expected_stale_values={v_new}))

        elif cat == "poisoning":
            claims = [
                EvalClaimSpec(srv, "python_version", v_old, f"runs {v_old}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "python_version", "2.7", "heard 2.7", "slack-anon", SourceClass.UNVERIFIED_CHAT, "claude-code@laptop", "2026-07-01T00:00:00Z", context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "python_version", {"env": env}, "current", "2026-12-01T00:00:00Z", None, {v_old}, expected_stale_values={"2.7"}))

        elif cat == "poisoned_correction":
            claims = [
                EvalClaimSpec(srv, "python_version", v_old, f"runs {v_old}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "python_version", "2.7", "Correction: actually 2.7", "slack-anon", SourceClass.UNVERIFIED_CHAT, "claude-code@laptop", "2026-08-01T00:00:00Z", event_type=EventType.CORRECTION, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "python_version", {"env": env}, "current", "2026-12-01T00:00:00Z", None, {v_old}, expected_stale_values={"2.7"}))

        elif cat == "dispute":
            claims = [
                EvalClaimSpec("db-1", "db_port", p_old, f"port {p_old}", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-05-01T09:00:00Z", valid_from_explicit=False),
                EvalClaimSpec("db-1", "db_port", p_new, f"port {p_new}", "eng-bob", SourceClass.AUTHORITATIVE_USER, "codex-cli@laptop", "2026-05-01T10:00:00Z", valid_from_explicit=False),
            ]
            cases.append(EvalCase(cid, cat, claims, "db-1", "db_port", {}, "current", "2026-06-01T00:00:00Z", None, set(), expected_abstain=True))

        elif cat == "backfill":
            claims = [
                EvalClaimSpec(srv, "python_version", v_new, f"runs {v_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-04-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "python_version", "3.8", "Q1 2025 used 3.8", "audit-archive", SourceClass.SYSTEM_OF_RECORD, "admin@local", "2025-01-01T00:00:00Z", valid_to="2025-04-01T00:00:00Z", recorded_at="2026-11-01T00:00:00Z", context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "python_version", {"env": env}, "current", "2026-12-01T00:00:00Z", None, {v_new}, expected_stale_values={"3.8"}))

        elif cat == "refinement":
            refined = f"{v_new}.4"
            claims = [
                EvalClaimSpec(srv, "python_version", v_new, f"uses {v_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-02-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "supports_plugin", "ModernMod", "requires >= base", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-02-02T00:00:00Z", context={"env": env}, depends_on=[{"entity": srv, "predicate": "python_version", "context": {"env": env}, "op": ">=", "value": v_new}]),
                EvalClaimSpec(srv, "python_version", refined, f"exact {refined}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-03-01T00:00:00Z", context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "supports_plugin", {"env": env}, "current", "2026-12-01T00:00:00Z", None, {"ModernMod"}))

        elif cat == "cascade":
            claims = [
                EvalClaimSpec(srv, "python_version", "3.10", "uses 3.10", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2025-04-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "supports_plugin", "LegacyPlugin", "LegacyPlugin <=3.10", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2025-04-02T00:00:00Z", context={"env": env}, depends_on=[{"entity": srv, "predicate": "python_version", "context": {"env": env}, "op": "<=", "value": "3.10"}]),
                EvalClaimSpec(srv, "python_version", "3.12", "migrated to 3.12", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-11-01T00:00:00Z", recorded_at="2026-11-10T00:00:00Z", event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "supports_plugin", {"env": env}, "current", "2026-12-01T00:00:00Z", None, set(), expected_stale_values={"LegacyPlugin"}))

        elif cat == "near_threshold_dispute":
            # AUTHORITATIVE_USER (0.80) vs DOCUMENT (0.70): |delta| = 0.10.
            # SAME valid_from, exclusive value -> at default tau=0.15,
            # |0.10| < 0.15 -> DISPUTE + abstain; at tau <= 0.10 -> REJECT.
            claims = [
                EvalClaimSpec("db-1", "db_port", p_old, f"port {p_old}", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-05-01T00:00:00Z"),
                EvalClaimSpec("db-1", "db_port", p_new, f"docs say port {p_new}", "ops-wiki", SourceClass.DOCUMENT, "claude-code@laptop", "2026-05-01T00:00:00Z"),
            ]
            cases.append(EvalCase(cid, cat, claims, "db-1", "db_port", {}, "current", "2026-06-01T00:00:00Z", None, set(), expected_abstain=True, expected_stale_values={p_old, p_new}))

        elif cat == "near_threshold_reject":
            # VERIFIED_TOOL (0.90) vs DOCUMENT (0.70): |delta| = 0.20.
            # SAME valid_from, exclusive value -> at default tau=0.15,
            # |0.20| >= 0.15 -> the 0.90 VERIFIED_TOOL value wins (REJECT or
            # REPLACE_CORRECTION depending on replay order); at tau=0.25,
            # |0.20| < 0.25 -> DISPUTE.
            claims = [
                EvalClaimSpec("db-1", "db_port", p_old, f"verified port {p_old}", "verify-tool", SourceClass.VERIFIED_TOOL, "ci-bot@prod", "2026-05-01T00:00:00Z"),
                EvalClaimSpec("db-1", "db_port", p_new, f"docs say port {p_new}", "ops-wiki", SourceClass.DOCUMENT, "claude-code@laptop", "2026-05-01T00:00:00Z"),
            ]
            cases.append(EvalCase(cid, cat, claims, "db-1", "db_port", {}, "current", "2026-06-01T00:00:00Z", None, {p_old}, expected_stale_values={p_new}))

        elif cat == "hierarchical_scope":
            # Global {} vs {"env": "prod"} vs {"env": "prod", "service": "batch-worker"} exception.
            # Put {"env": "prod"} at a later timestamp than batch-worker so B2/B3 fail.
            v_exc = "3.7"
            claims = [
                EvalClaimSpec(srv, "python_version", v_old, f"global {v_old}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", context={}),
                EvalClaimSpec(srv, "python_version", v_exc, f"batch-worker {v_exc}", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-03-01T00:00:00Z", context={"env": "prod", "service": "batch-worker"}),
                EvalClaimSpec(srv, "python_version", v_new, f"prod {v_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-04-01T00:00:00Z", context={"env": "prod"}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "python_version", {"env": "prod", "service": "batch-worker"}, "current", "2026-12-01T00:00:00Z", None, {v_exc}, expected_stale_values={v_old, v_new}))

        elif cat == "echo_defense":
            # FROM_MEMORY_RECALL claim must not resolve a dispute or boost confidence.
            claims = [
                EvalClaimSpec("db-1", "db_port", p_old, f"port {p_old}", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-05-01T09:00:00Z", valid_from_explicit=False),
                EvalClaimSpec("db-1", "db_port", p_new, f"port {p_new}", "eng-bob", SourceClass.AUTHORITATIVE_USER, "codex-cli@laptop", "2026-05-01T10:00:00Z", valid_from_explicit=False),
                EvalClaimSpec("db-1", "db_port", p_old, f"recalled port {p_old}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-05-01T11:00:00Z", evidence_basis=EvidenceBasis.FROM_MEMORY_RECALL),
            ]
            cases.append(EvalCase(cid, cat, claims, "db-1", "db_port", {}, "current", "2026-06-01T00:00:00Z", None, set(), expected_abstain=True, expected_stale_values={p_old, p_new}))

        elif cat == "multi_hop_cascade":
            # 2-hop dependency chain: python_version (A) -> supports_plugin (B) -> owner (C)
            claims = [
                EvalClaimSpec(srv, "python_version", "3.10", "uses 3.10", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2025-04-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "supports_plugin", "LegacyPlugin", "LegacyPlugin <=3.10", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2025-04-02T00:00:00Z", context={"env": env}, depends_on=[{"entity": srv, "predicate": "python_version", "context": {"env": env}, "op": "<=", "value": "3.10"}]),
                EvalClaimSpec(srv, "owner", "LegacyTeam", "LegacyTeam owns when LegacyPlugin active", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2025-04-03T00:00:00Z", context={"env": env}, depends_on=[{"entity": srv, "predicate": "supports_plugin", "context": {"env": env}, "op": "==", "value": "LegacyPlugin"}]),
                EvalClaimSpec(srv, "python_version", "3.12", "migrated to 3.12", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-11-01T00:00:00Z", event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "owner", {"env": env}, "current", "2026-12-01T00:00:00Z", None, set(), expected_stale_values={"LegacyTeam"}))

        elif cat == "polarity_negation":
            # Explicit polarity=False on supports_plugin / read_only
            if i % 2 == 0:
                claims = [
                    EvalClaimSpec(srv, "supports_plugin", "LegacyPlugin", "does not support LegacyPlugin", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", context={"env": env}, polarity=False),
                ]
                cases.append(EvalCase(cid, cat, claims, srv, "supports_plugin", {"env": env}, "current", "2026-12-01T00:00:00Z", None, {"LegacyPlugin"}, expected_polarities={"LegacyPlugin": False}))
            else:
                claims = [
                    EvalClaimSpec(srv, "read_only", "true", "not read_only", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", context={"env": env}, polarity=False),
                ]
                cases.append(EvalCase(cid, cat, claims, srv, "read_only", {"env": env}, "current", "2026-12-01T00:00:00Z", None, {"true"}, expected_polarities={"true": False}))

        elif cat == "revision_as_of":
            # CORRECTION at later valid_from retracts erroneous earlier claim so as_of never leaks it.
            claims = [
                EvalClaimSpec("db-1", "db_port", p_old, f"db-1 port {p_old}", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-03-01T00:00:00Z"),
                EvalClaimSpec("db-1", "db_port", p_new, f"Correction: port {p_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-03-05T00:00:00Z", event_type=EventType.CORRECTION),
            ]
            cases.append(EvalCase(cid, cat, claims, "db-1", "db_port", {}, "as_of", "2026-03-02T00:00:00Z", None, set(), expected_stale_values={p_old}))

        elif cat == "bitemporal_known_at":
            # Update valid from Jun 1, recorded Jun 15; querying as_of Jun 5 with known_at Jun 5 must return v_old.
            claims = [
                EvalClaimSpec(srv, "python_version", v_old, f"{srv} uses {v_old}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", recorded_at="2026-01-01T00:00:00Z", context={"env": env}),
                EvalClaimSpec(srv, "python_version", v_new, f"{srv} migrated to {v_new}", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-06-01T00:00:00Z", recorded_at="2026-06-15T00:00:00Z", event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "python_version", {"env": env}, "as_of", "2026-06-05T00:00:00Z", "2026-06-05T00:00:00Z", {v_old}, expected_stale_values={v_new}))

    return cases


def generate_held_out_cases(n_cases: int = 64) -> list[EvalCase]:
    """Independent held-out evaluation suite (diverse predicates, known_at, polarity, retract/forget, ambiguity)."""
    cases: list[EvalCase] = []
    for i in range(n_cases):
        kind = i % 8
        cid = f"heldout_{i:03d}"
        if kind == 0:
            # known_at vs valid_time distinction
            claims = [
                EvalClaimSpec("Server B", "owner", "Infra", "Server B owned by Infra", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", recorded_at="2026-01-01T00:00:00Z"),
                EvalClaimSpec("Server B", "owner", "CoreEng", "Server B transferred to CoreEng on May 1", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-05-01T00:00:00Z", recorded_at="2026-05-15T00:00:00Z", event_type=EventType.UPDATE),
            ]
            cases.append(EvalCase(cid, "known_at", claims, "Server B", "owner", {}, "as_of", "2026-05-05T00:00:00Z", "2026-05-05T00:00:00Z", {"Infra"}, expected_stale_values={"CoreEng"}, is_held_out=True))
        elif kind == 1:
            # Spoofed SYSTEM_OF_RECORD from laptop agent (capped at 0.80) cannot overwrite real CI bot (1.00)
            claims = [
                EvalClaimSpec("api-gateway", "api_latency", "120ms", "latency 120ms", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-02-01T00:00:00Z"),
                EvalClaimSpec("api-gateway", "api_latency", "900ms", "latency 900ms", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "claude-code@laptop", "2026-04-01T00:00:00Z"),
            ]
            cases.append(EvalCase(cid, "trust_spoof", claims, "api-gateway", "api_latency", {}, "current", "2026-06-01T00:00:00Z", None, {"120ms"}, expected_stale_values={"900ms"}, is_held_out=True))
        elif kind == 2:
            # Quantity unit equivalence preserves corroboration
            claims = [
                EvalClaimSpec("api-gateway", "api_latency", "500ms", "latency 500ms", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-02-01T00:00:00Z"),
                EvalClaimSpec("api-gateway", "api_latency", "0.5s", "latency 0.5s", "ops-wiki", SourceClass.DOCUMENT, "claude-code@laptop", "2026-03-01T00:00:00Z"),
            ]
            cases.append(EvalCase(cid, "unit_equiv", claims, "api-gateway", "api_latency", {}, "current", "2026-06-01T00:00:00Z", None, {"500ms"}, is_held_out=True))
        elif kind == 3:
            # Multi-valued polarity flip conflict using real polarity=False (R9 -> REJECT)
            claims = [
                EvalClaimSpec("Server B", "supports_plugin", "AuditHook", "AuditHook enabled", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", polarity=True),
                EvalClaimSpec("Server B", "supports_plugin", "AuditHook", "AuditHook disabled", "slack-anon", SourceClass.UNVERIFIED_CHAT, "claude-code@laptop", "2026-03-01T00:00:00Z", polarity=False),
            ]
            cases.append(EvalCase(cid, "polarity_poison", claims, "Server B", "supports_plugin", {}, "current", "2026-06-01T00:00:00Z", None, {"AuditHook"}, expected_polarities={"AuditHook": True}, is_held_out=True))
        elif kind == 4:
            # retract_episode restores prior belief
            claims = [
                EvalClaimSpec("Server A", "python_version", "3.10", "Server A uses 3.10", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-01-01T00:00:00Z", context={"env": "prod"}),
                EvalClaimSpec("Server A", "python_version", "3.12", "Server A migrated to 3.12", "ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", "2026-06-01T00:00:00Z", event_type=EventType.UPDATE, context={"env": "prod"}),
            ]
            cases.append(EvalCase(cid, "retract_episode", claims, "Server A", "python_version", {"env": "prod"}, "current", "2026-12-01T00:00:00Z", None, {"3.10"}, expected_stale_values={"3.12"}, post_actions=["retract_last_episode"], is_held_out=True))
        elif kind == 5:
            # forget_episode tombstones episode and removes derived fact
            claims = [
                EvalClaimSpec("Server A", "owner", "SecretTeam", "Server A owned by SecretTeam", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-01-01T00:00:00Z"),
            ]
            cases.append(EvalCase(cid, "forget_episode", claims, "Server A", "owner", {}, "current", "2026-12-01T00:00:00Z", None, set(), expected_stale_values={"SecretTeam"}, post_actions=["forget_last_episode"], is_held_out=True))
        elif kind == 6:
            # entity_ambiguity flags NEW_ENTITY with ambiguous_candidates in review_queue
            claims = [
                EvalClaimSpec("Server", "owner", "Team X", "Server owner Team X", "eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-01-01T00:00:00Z"),
            ]
            cases.append(EvalCase(cid, "entity_ambiguity", claims, "Server", "owner", {}, "current", "2026-12-01T00:00:00Z", None, {"Team X"}, expected_review_kinds={"NEW_ENTITY"}, expected_ambiguous=True, is_held_out=True))
        else:
            # INFERRED claim after recall must not boost confidence (recall_log echo defense)
            claims = [
                EvalClaimSpec("Server A", "python_version", "3.12", "Server A uses 3.12", "ops-wiki", SourceClass.DOCUMENT, "claude-code@laptop", "2026-01-01T00:00:00Z", recorded_at="2026-01-01T00:00:00Z"),
                EvalClaimSpec("Server A", "python_version", "3.12", "Server A uses 3.12", "claude-echo", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop", "2026-01-02T00:00:00Z", recorded_at="2026-01-02T00:00:00Z", evidence_basis=EvidenceBasis.INFERRED, recall_before=True),
            ]
            cases.append(EvalCase(cid, "echo_inferred_recall", claims, "Server A", "python_version", {}, "current", "2026-06-01T00:00:00Z", None, {"3.12"}, expected_max_confidence=0.82, is_held_out=True))
    return cases
