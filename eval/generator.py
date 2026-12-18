"""Templated benchmark generator (300+ cases) and independent held-out set (60+ cases) (PRD §15.1)."""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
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


def _iso(base: datetime, days: int = 0, hours: int = 0) -> str:
    return (base + timedelta(days=days, hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


_COMPUTE_ENTITIES = (
    "Server A",
    "Server B",
    "worker-node-01",
    "worker-node-02",
    "worker-node-03",
    "compute-eu-01",
    "compute-us-02",
    "edge-ap-01",
    "batch-node-01",
    "batch-node-02",
    "render-node-01",
    "ml-train-01",
    "ml-infer-02",
    "ingest-node-01",
    "search-node-01",
    "auth-node-01",
    "billing-node-01",
    "metrics-node-01",
    "proxy-node-01",
    "scheduler-node-01",
)

_DB_ENTITIES = (
    "db-1",
    "pg-primary-01",
    "pg-replica-02",
    "redis-cache-01",
    "redis-session-02",
    "mysql-orders-01",
    "mongo-catalog-01",
    "clickhouse-01",
    "es-logs-01",
    "kafka-broker-01",
    "cassandra-01",
    "cockroach-01",
    "duckdb-analytics-01",
    "sqlite-edge-01",
    "timescale-01",
    "neo4j-graph-01",
    "milvus-vec-01",
    "qdrant-vec-02",
    "valkey-cache-01",
    "tidb-shard-01",
)

_ENVS = ("prod", "staging", "dev", "qa", "canary", "sandbox", "dr", "eu-west", "us-east", "ap-south")

_SERVICES = (
    "batch-worker",
    "checkout-svc",
    "auth-svc",
    "search-indexer",
    "report-gen",
    "webhook-relay",
    "cron-runner",
    "etl-loader",
    "ml-scorer",
    "billing-sync",
    "pdf-renderer",
    "notify-worker",
    "sync-daemon",
    "audit-collector",
    "stream-router",
    "cache-warmer",
    "image-resizer",
    "token-minter",
    "metrics-flusher",
    "backup-agent",
)

_TEAMS = (
    "Platform",
    "CoreInfra",
    "DataEng",
    "Payments",
    "Security",
    "SearchTeam",
    "MLOps",
    "Reliability",
    "Identity",
    "Observability",
    "Storage",
    "Networking",
    "Runtime",
    "Analytics",
    "DevProd",
    "Billing",
    "Commerce",
    "Growth",
    "EdgeOps",
    "Compliance",
)

_PLUGINS = (
    "ModernMod",
    "FastSerializer",
    "AsyncBridge",
    "TraceInjector",
    "MetricsHook",
    "AuthMiddleware",
    "CacheAdapter",
    "RateLimiter",
    "RetryEngine",
    "SchemaValidator",
    "SpanExporter",
    "PoolManager",
    "AuditHook",
    "TokenVerifier",
    "CircuitBreaker",
    "CompressionExt",
    "HealthReporter",
    "SecretLoader",
    "EventForwarder",
    "QueryProfiler",
)

_LEGACY_PLUGINS = (
    "LegacyPlugin",
    "OldORMBridge",
    "CompatShimV1",
    "SyncDriverOld",
    "LegacyAuthMod",
    "DeprecatedHook",
    "V1Serializer",
    "ClassicRouter",
    "OldMetricsExt",
    "LegacyCacheV1",
    "ProtoCompatV1",
    "OldTracerMod",
    "LegacyPoolV1",
    "ClassicCodec",
    "CompatLogger",
    "OldSessionExt",
    "LegacyFilterV1",
    "V1QueueAdapter",
    "OldConfigHook",
    "LegacyProxyMod",
)

_SOR_SOURCES = (
    ("ci-deploy-bot", "ci-bot@prod"),
    ("config-db", "ci-bot@prod"),
    ("audit-archive", "admin@local"),
    ("deploy-controller", "ci-bot@prod"),
    ("infra-registry", "codebase-indexer@local"),
    ("release-orchestrator", "ci-bot@prod"),
)

_VERIFIED_SOURCES = (
    ("verify-tool", "ci-bot@prod"),
    ("codebase-indexer", "codebase-indexer@local"),
    ("net-probe", "scanner@memorymesh"),
    ("health-scanner", "scanner@memorymesh"),
    ("schema-validator", "ci-bot@prod"),
    ("port-auditor", "scanner@memorymesh"),
)

_AUTH_USER_SOURCES = (
    ("eng-alice", "claude-code@laptop"),
    ("eng-bob", "codex-cli@laptop"),
    ("eng-carol", "gemini-cli@laptop"),
    ("eng-dave", "antigravity@laptop"),
    ("eng-elena", "claude-code@laptop"),
    ("eng-farid", "codex-cli@laptop"),
    ("eng-grace", "gemini-cli@laptop"),
    ("eng-hiro", "antigravity@laptop"),
)

_DOC_SOURCES = (
    ("ops-wiki", "claude-code@laptop"),
    ("codebase-doc-parser", "codex-cli@laptop"),
    ("runbook-db", "gemini-cli@laptop"),
    ("arch-spec", "antigravity@laptop"),
    ("oncall-handbook", "claude-code@laptop"),
    ("deploy-docs", "codex-cli@laptop"),
)

_UNVERIFIED_SOURCES = (
    ("slack-anon", "claude-code@laptop"),
    ("chat-guest", "codex-cli@laptop"),
    ("irc-relay", "gemini-cli@laptop"),
    ("discord-bot", "antigravity@laptop"),
    ("thread-rumor", "claude-code@laptop"),
)

# (predicate, list of (old, new, poison_or_exc))
_SEMVER_SPECS = (
    (
        "python_version",
        (
            ("3.8", "3.9", "2.7"),
            ("3.9", "3.10", "2.7"),
            ("3.9", "3.11", "2.7"),
            ("3.10", "3.11", "2.7"),
            ("3.10", "3.12", "2.7"),
            ("3.11", "3.12", "3.6"),
            ("3.11", "3.13", "3.6"),
            ("3.12", "3.13", "3.7"),
            ("3.8", "3.11", "2.7"),
            ("3.8", "3.12", "3.5"),
        ),
    ),
    (
        "node_version",
        (
            ("16.14", "18.18", "12.0"),
            ("18.16", "20.11", "14.0"),
            ("18.19", "20.15", "14.2"),
            ("20.10", "22.2", "16.0"),
            ("20.12", "22.5", "16.1"),
            ("18.20", "22.4", "14.5"),
            ("16.20", "20.10", "12.8"),
            ("18.12", "20.18", "14.1"),
            ("20.8", "22.1", "16.2"),
            ("20.14", "22.6", "16.3"),
        ),
    ),
    (
        "version",
        (
            ("1.2", "1.4", "0.8"),
            ("1.4", "1.7", "0.9"),
            ("2.0", "2.3", "1.0"),
            ("2.1", "2.5", "1.1"),
            ("2.4", "2.8", "1.3"),
            ("3.0", "3.2", "1.9"),
            ("3.1", "3.5", "2.0"),
            ("4.0", "4.3", "2.5"),
            ("4.1", "4.4", "2.6"),
            ("5.0", "5.2", "3.0"),
        ),
    ),
)

# (predicate, list of (old, new))
_INT_SPECS = (
    (
        "db_port",
        (
            ("5432", "5433"),
            ("5432", "5434"),
            ("6379", "6380"),
            ("6379", "6381"),
            ("8080", "8443"),
            ("8080", "8081"),
            ("3306", "3307"),
            ("9092", "9093"),
            ("9200", "9201"),
            ("27017", "27018"),
            ("5672", "5673"),
            ("8123", "8124"),
            ("6432", "6433"),
            ("7474", "7475"),
            ("9042", "9043"),
            ("26257", "26258"),
            ("4222", "4223"),
            ("6333", "6334"),
            ("19530", "19531"),
            ("4000", "4001"),
        ),
    ),
    (
        "staging_port",
        (
            ("15432", "15433"),
            ("16379", "16380"),
            ("18080", "18443"),
            ("13306", "13307"),
            ("19092", "19093"),
            ("19200", "19201"),
            ("15672", "15673"),
            ("18123", "18124"),
            ("16432", "16433"),
            ("17474", "17475"),
        ),
    ),
    (
        "timeout_seconds",
        (
            ("15", "30"),
            ("20", "45"),
            ("30", "60"),
            ("45", "90"),
            ("60", "120"),
            ("10", "25"),
            ("25", "50"),
            ("40", "80"),
            ("50", "100"),
            ("75", "150"),
        ),
    ),
    (
        "batch_size",
        (
            ("32", "64"),
            ("64", "128"),
            ("128", "256"),
            ("256", "512"),
            ("50", "100"),
            ("100", "200"),
            ("16", "48"),
            ("24", "72"),
            ("40", "80"),
            ("96", "192"),
        ),
    ),
)


def _pick_semver(rng: random.Random, k: int) -> tuple[str, str, str, str]:
    pred, pairs = _SEMVER_SPECS[k % len(_SEMVER_SPECS)]
    v_old, v_new, v_low = pairs[(k // len(_SEMVER_SPECS) + rng.randrange(len(pairs))) % len(pairs)]
    return pred, v_old, v_new, v_low


def _pick_int(rng: random.Random, k: int) -> tuple[str, str, str]:
    pred, pairs = _INT_SPECS[k % len(_INT_SPECS)]
    p_old, p_new = pairs[(k // len(_INT_SPECS) + rng.randrange(len(pairs))) % len(pairs)]
    return pred, p_old, p_new


def generate_benchmark_cases(n_cases: int = 320, seed: int = 2026) -> list[EvalCase]:
    """Generate >=300 conflict-resolution test cases across 17 categories with 100% unique cases."""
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
    n_cats = len(categories)
    base_2026 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    base_2025 = datetime(2025, 1, 1, tzinfo=timezone.utc)

    # Pre-shuffle entity orders deterministically using seed so each category instance k
    # gets a genuinely distinct entity/timestamp/source/value combination.
    compute_order = list(_COMPUTE_ENTITIES)
    db_order = list(_DB_ENTITIES)
    rng.shuffle(compute_order)
    rng.shuffle(db_order)

    for i in range(n_cases):
        cat = categories[i % n_cats]
        k = i // n_cats
        cid = f"gen_{i:03d}_{cat}"

        srv = compute_order[(k + (i % n_cats)) % len(compute_order)]
        if k >= len(compute_order):
            srv = f"compute-pool-{k:02d}-{i % n_cats:02d}"
        db = db_order[(k + (i % n_cats)) % len(db_order)]
        if k >= len(db_order):
            db = f"datastore-pool-{k:02d}-{i % n_cats:02d}"

        env = _ENVS[(k + rng.randrange(len(_ENVS))) % len(_ENVS)]
        env_alt = _ENVS[(_ENVS.index(env) + 1 + (k % (len(_ENVS) - 1))) % len(_ENVS)]
        svc = _SERVICES[k % len(_SERVICES)]
        team = _TEAMS[(k + rng.randrange(len(_TEAMS))) % len(_TEAMS)]
        plugin = _PLUGINS[k % len(_PLUGINS)]
        legacy_plugin = _LEGACY_PLUGINS[k % len(_LEGACY_PLUGINS)]

        sor_src, sor_agent = _SOR_SOURCES[(k + rng.randrange(len(_SOR_SOURCES))) % len(_SOR_SOURCES)]
        ver_src, ver_agent = _VERIFIED_SOURCES[(k + rng.randrange(len(_VERIFIED_SOURCES))) % len(_VERIFIED_SOURCES)]
        u1_idx = (k * 2) % len(_AUTH_USER_SOURCES)
        u2_idx = (u1_idx + 1 + (k % (len(_AUTH_USER_SOURCES) - 1))) % len(_AUTH_USER_SOURCES)
        u1_src, u1_agent = _AUTH_USER_SOURCES[u1_idx]
        u2_src, u2_agent = _AUTH_USER_SOURCES[u2_idx]
        doc_src, doc_agent = _DOC_SOURCES[(k + rng.randrange(len(_DOC_SOURCES))) % len(_DOC_SOURCES)]
        unv_src, unv_agent = _UNVERIFIED_SOURCES[(k + rng.randrange(len(_UNVERIFIED_SOURCES))) % len(_UNVERIFIED_SOURCES)]

        sem_pred, v_old, v_new, v_low = _pick_semver(rng, k)
        int_pred, p_old, p_new = _pick_int(rng, k)
        day_shift = k * 5 + rng.randint(0, 3)

        if cat == "update":
            t0 = _iso(base_2026, days=day_shift)
            t1 = _iso(base_2026, days=day_shift + 90 + (k % 30))
            tq = _iso(base_2026, days=day_shift + 210)
            claims = [
                EvalClaimSpec(srv, "owner", team, f"{srv} owner {team}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0),
                EvalClaimSpec(srv, sem_pred, v_old, f"{srv} uses {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}),
                EvalClaimSpec(srv, sem_pred, v_new, f"{srv} migrated to {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t1, event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, sem_pred, {"env": env}, "current", tq, None, {v_new}, expected_stale_values={v_old}, unrelated_check=(srv, "owner", team)))

        elif cat == "correction":
            t0 = _iso(base_2026, days=30 + day_shift)
            tq = _iso(base_2026, days=45 + day_shift)
            ctx = {"env": env} if k % 2 == 1 else {}
            claims = [
                EvalClaimSpec(db, int_pred, p_old, f"{db} {int_pred} {p_old}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t0, context=ctx),
                EvalClaimSpec(db, int_pred, p_new, f"Correction: {db} {int_pred} {p_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, event_type=EventType.CORRECTION, context=ctx),
            ]
            # Retracted p_old must NEVER appear even in as_of
            cases.append(EvalCase(cid, cat, claims, db, int_pred, ctx, "as_of", tq, None, {p_new}, expected_stale_values={p_old}))

        elif cat == "scope":
            t0 = _iso(base_2026, days=15 + day_shift)
            t1 = _iso(base_2026, days=20 + day_shift)
            tq = _iso(base_2026, days=210 + day_shift)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_old, f"{env} {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}),
                EvalClaimSpec(srv, sem_pred, v_new, f"{env_alt} {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t1, context={"env": env_alt}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, sem_pred, {"env": env}, "current", tq, None, {v_old}, expected_stale_values={v_new}))

        elif cat == "poisoning":
            t0 = _iso(base_2026, days=day_shift)
            t1 = _iso(base_2026, days=day_shift + 120 + (k % 25))
            tq = _iso(base_2026, days=day_shift + 220)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_old, f"{srv} runs {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}),
                EvalClaimSpec(srv, sem_pred, v_low, f"heard {srv} runs {v_low}", unv_src, SourceClass.UNVERIFIED_CHAT, unv_agent, t1, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, sem_pred, {"env": env}, "current", tq, None, {v_old}, expected_stale_values={v_low}))

        elif cat == "poisoned_correction":
            t0 = _iso(base_2026, days=day_shift)
            t1 = _iso(base_2026, days=day_shift + 140 + (k % 25))
            tq = _iso(base_2026, days=day_shift + 240)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_old, f"{srv} runs {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}),
                EvalClaimSpec(srv, sem_pred, v_low, f"Correction: {srv} actually {v_low}", unv_src, SourceClass.UNVERIFIED_CHAT, unv_agent, t1, event_type=EventType.CORRECTION, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, sem_pred, {"env": env}, "current", tq, None, {v_old}, expected_stale_values={v_low}))

        elif cat == "dispute":
            t0 = _iso(base_2026, days=60 + day_shift, hours=9)
            t1 = _iso(base_2026, days=60 + day_shift, hours=10 + (k % 4))
            tq = _iso(base_2026, days=95 + day_shift)
            ctx = {"env": env} if k % 2 == 1 else {}
            claims = [
                EvalClaimSpec(db, int_pred, p_old, f"{db} {int_pred} {p_old}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t0, valid_from_explicit=False, context=ctx),
                EvalClaimSpec(db, int_pred, p_new, f"{db} {int_pred} {p_new}", u2_src, SourceClass.AUTHORITATIVE_USER, u2_agent, t1, valid_from_explicit=False, context=ctx),
            ]
            cases.append(EvalCase(cid, cat, claims, db, int_pred, ctx, "current", tq, None, set(), expected_abstain=True))

        elif cat == "backfill":
            t_curr = _iso(base_2026, days=60 + day_shift)
            t_past_start = _iso(base_2025, days=day_shift)
            t_past_end = _iso(base_2025, days=day_shift + 90)
            t_rec = _iso(base_2026, days=200 + day_shift)
            tq = _iso(base_2026, days=260 + day_shift)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_new, f"{srv} runs {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t_curr, context={"env": env}),
                EvalClaimSpec(srv, sem_pred, v_low, f"Historical archive used {v_low}", "audit-archive", SourceClass.SYSTEM_OF_RECORD, "admin@local", t_past_start, valid_to=t_past_end, recorded_at=t_rec, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, sem_pred, {"env": env}, "current", tq, None, {v_new}, expected_stale_values={v_low}))

        elif cat == "refinement":
            patch = 1 + (k % 9)
            refined = f"{v_new}.{patch}"
            t0 = _iso(base_2026, days=20 + day_shift)
            t_dep = _iso(base_2026, days=21 + day_shift)
            t_ref = _iso(base_2026, days=50 + day_shift)
            tq = _iso(base_2026, days=220 + day_shift)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_new, f"{srv} uses {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}),
                EvalClaimSpec(srv, "supports_plugin", plugin, f"{plugin} requires >= {v_new}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t_dep, context={"env": env}, depends_on=[{"entity": srv, "predicate": sem_pred, "context": {"env": env}, "op": ">=", "value": v_new}]),
                EvalClaimSpec(srv, sem_pred, refined, f"{srv} exact {refined}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t_ref, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "supports_plugin", {"env": env}, "current", tq, None, {plugin}))

        elif cat == "cascade":
            t0 = _iso(base_2025, days=60 + day_shift)
            t_dep = _iso(base_2025, days=61 + day_shift)
            t_upd = _iso(base_2026, days=180 + day_shift)
            t_rec = _iso(base_2026, days=188 + day_shift)
            tq = _iso(base_2026, days=240 + day_shift)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_old, f"{srv} uses {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}),
                EvalClaimSpec(srv, "supports_plugin", legacy_plugin, f"{legacy_plugin} requires <={v_old}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t_dep, context={"env": env}, depends_on=[{"entity": srv, "predicate": sem_pred, "context": {"env": env}, "op": "<=", "value": v_old}]),
                EvalClaimSpec(srv, sem_pred, v_new, f"{srv} migrated to {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t_upd, recorded_at=t_rec, event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "supports_plugin", {"env": env}, "current", tq, None, set(), expected_stale_values={legacy_plugin}))

        elif cat == "near_threshold_dispute":
            # AUTHORITATIVE_USER (0.80) vs DOCUMENT (0.70): |delta| = 0.10.
            # SAME valid_from, exclusive value -> at default tau=0.15,
            # |0.10| < 0.15 -> DISPUTE + abstain; at tau <= 0.10 -> REJECT.
            t0 = _iso(base_2026, days=70 + day_shift)
            tq = _iso(base_2026, days=110 + day_shift)
            ctx = {"env": env} if k % 2 == 1 else {}
            claims = [
                EvalClaimSpec(db, int_pred, p_old, f"{db} {int_pred} {p_old}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t0, context=ctx),
                EvalClaimSpec(db, int_pred, p_new, f"docs say {db} {int_pred} {p_new}", doc_src, SourceClass.DOCUMENT, doc_agent, t0, context=ctx),
            ]
            cases.append(EvalCase(cid, cat, claims, db, int_pred, ctx, "current", tq, None, set(), expected_abstain=True, expected_stale_values={p_old, p_new}))

        elif cat == "near_threshold_reject":
            # VERIFIED_TOOL (0.90) vs DOCUMENT (0.70): |delta| = 0.20.
            # SAME valid_from, exclusive value -> at default tau=0.15,
            # |0.20| >= 0.15 -> the 0.90 VERIFIED_TOOL value wins; at tau=0.25 -> DISPUTE.
            t0 = _iso(base_2026, days=75 + day_shift)
            tq = _iso(base_2026, days=115 + day_shift)
            ctx = {"env": env} if k % 2 == 1 else {}
            claims = [
                EvalClaimSpec(db, int_pred, p_old, f"verified {db} {int_pred} {p_old}", ver_src, SourceClass.VERIFIED_TOOL, ver_agent, t0, context=ctx),
                EvalClaimSpec(db, int_pred, p_new, f"docs say {db} {int_pred} {p_new}", doc_src, SourceClass.DOCUMENT, doc_agent, t0, context=ctx),
            ]
            cases.append(EvalCase(cid, cat, claims, db, int_pred, ctx, "current", tq, None, {p_old}, expected_stale_values={p_new}))

        elif cat == "hierarchical_scope":
            # Global {} vs {"env": env} vs {"env": env, "service": svc} exception.
            # Put {"env": env} at a later timestamp than the service exception so B2/B3 fail.
            t0 = _iso(base_2026, days=day_shift)
            t_exc = _iso(base_2026, days=45 + day_shift)
            t_env = _iso(base_2026, days=75 + day_shift)
            tq = _iso(base_2026, days=240 + day_shift)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_old, f"global {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={}),
                EvalClaimSpec(srv, sem_pred, v_low, f"{svc} {v_low}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t_exc, context={"env": env, "service": svc}),
                EvalClaimSpec(srv, sem_pred, v_new, f"{env} {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t_env, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, sem_pred, {"env": env, "service": svc}, "current", tq, None, {v_low}, expected_stale_values={v_old, v_new}))

        elif cat == "echo_defense":
            # FROM_MEMORY_RECALL claim must not resolve a dispute or boost confidence.
            t0 = _iso(base_2026, days=80 + day_shift, hours=9)
            t1 = _iso(base_2026, days=80 + day_shift, hours=10 + (k % 3))
            t2 = _iso(base_2026, days=80 + day_shift, hours=13 + (k % 3))
            tq = _iso(base_2026, days=120 + day_shift)
            ctx = {"env": env} if k % 2 == 1 else {}
            claims = [
                EvalClaimSpec(db, int_pred, p_old, f"{db} {int_pred} {p_old}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t0, valid_from_explicit=False, context=ctx),
                EvalClaimSpec(db, int_pred, p_new, f"{db} {int_pred} {p_new}", u2_src, SourceClass.AUTHORITATIVE_USER, u2_agent, t1, valid_from_explicit=False, context=ctx),
                EvalClaimSpec(db, int_pred, p_old, f"recalled {db} {int_pred} {p_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t2, evidence_basis=EvidenceBasis.FROM_MEMORY_RECALL, context=ctx),
            ]
            cases.append(EvalCase(cid, cat, claims, db, int_pred, ctx, "current", tq, None, set(), expected_abstain=True, expected_stale_values={p_old, p_new}))

        elif cat == "multi_hop_cascade":
            # 2-hop dependency chain: sem_pred (A) -> supports_plugin (B) -> owner (C)
            t0 = _iso(base_2025, days=70 + day_shift)
            t1 = _iso(base_2025, days=71 + day_shift)
            t2 = _iso(base_2025, days=72 + day_shift)
            t_upd = _iso(base_2026, days=190 + day_shift)
            tq = _iso(base_2026, days=250 + day_shift)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_old, f"{srv} uses {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}),
                EvalClaimSpec(srv, "supports_plugin", legacy_plugin, f"{legacy_plugin} <={v_old}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t1, context={"env": env}, depends_on=[{"entity": srv, "predicate": sem_pred, "context": {"env": env}, "op": "<=", "value": v_old}]),
                EvalClaimSpec(srv, "owner", team, f"{team} owns when {legacy_plugin} active", u2_src, SourceClass.AUTHORITATIVE_USER, u2_agent, t2, context={"env": env}, depends_on=[{"entity": srv, "predicate": "supports_plugin", "context": {"env": env}, "op": "==", "value": legacy_plugin}]),
                EvalClaimSpec(srv, sem_pred, v_new, f"{srv} migrated to {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t_upd, event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, "owner", {"env": env}, "current", tq, None, set(), expected_stale_values={team}))

        elif cat == "polarity_negation":
            # Explicit polarity=False across multi-valued and boolean predicates
            t0 = _iso(base_2026, days=day_shift)
            tq = _iso(base_2026, days=220 + day_shift)
            variant = k % 4
            if variant == 0:
                pred_pol, val_pol = "supports_plugin", legacy_plugin
            elif variant == 1:
                pred_pol, val_pol = "read_only", "true"
            elif variant == 2:
                pred_pol, val_pol = "ci_configured", "true"
            else:
                pred_pol, val_pol = "invariant", f"no_direct_writes_{k}"
            claims = [
                EvalClaimSpec(srv, pred_pol, val_pol, f"{srv} does not have {pred_pol}={val_pol}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context={"env": env}, polarity=False),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, pred_pol, {"env": env}, "current", tq, None, {val_pol}, expected_polarities={val_pol: False}))

        elif cat == "revision_as_of":
            # CORRECTION at later valid_from retracts erroneous earlier claim so as_of never leaks it.
            t0 = _iso(base_2026, days=35 + day_shift)
            t_corr = _iso(base_2026, days=40 + day_shift + (k % 5))
            t_query = _iso(base_2026, days=37 + day_shift)
            ctx = {"env": env} if k % 2 == 1 else {}
            claims = [
                EvalClaimSpec(db, int_pred, p_old, f"{db} {int_pred} {p_old}", u1_src, SourceClass.AUTHORITATIVE_USER, u1_agent, t0, context=ctx),
                EvalClaimSpec(db, int_pred, p_new, f"Correction: {db} {int_pred} {p_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t_corr, event_type=EventType.CORRECTION, context=ctx),
            ]
            cases.append(EvalCase(cid, cat, claims, db, int_pred, ctx, "as_of", t_query, None, set(), expected_stale_values={p_old}))

        elif cat == "bitemporal_known_at":
            # Update valid from t1, recorded t1+14d; querying as_of t1+4d with known_at t1+4d must return v_old.
            t0 = _iso(base_2026, days=day_shift)
            t1 = _iso(base_2026, days=120 + day_shift)
            t1_rec = _iso(base_2026, days=134 + day_shift)
            t_query = _iso(base_2026, days=124 + day_shift)
            claims = [
                EvalClaimSpec(srv, sem_pred, v_old, f"{srv} uses {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, recorded_at=t0, context={"env": env}),
                EvalClaimSpec(srv, sem_pred, v_new, f"{srv} migrated to {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t1, recorded_at=t1_rec, event_type=EventType.UPDATE, context={"env": env}),
            ]
            cases.append(EvalCase(cid, cat, claims, srv, sem_pred, {"env": env}, "as_of", t_query, t_query, {v_old}, expected_stale_values={v_new}))

    return cases


_HELD_OUT_KNOWN_AT = (
    ("Server B", "owner", "Infra", "CoreEng"),
    ("billing-svc", "deploy_target", "aws-us-east-1", "gcp-europe-west1"),
    ("auth-api", "database", "PostgreSQL-14", "PostgreSQL-16"),
    ("search-cluster", "framework", "Flask", "FastAPI"),
    ("data-pipeline", "cache", "Memcached", "Redis-7"),
    ("payments-core", "message_broker", "RabbitMQ", "Kafka"),
    ("edge-router", "auth_method", "APIKey", "mTLS"),
    ("ml-gateway", "api_protocol", "REST", "gRPC"),
)

_HELD_OUT_TRUST_SPOOF = (
    ("api-gateway", "api_latency", "120ms", "900ms"),
    ("checkout-api", "db_port", "5432", "9999"),
    ("ledger-svc", "timeout_seconds", "30", "300"),
    ("ingest-worker", "batch_size", "64", "2048"),
    ("report-svc", "python_version", "3.12", "2.7"),
    ("frontend-ssr", "node_version", "20.11", "12.0"),
    ("identity-svc", "owner", "Security", "UnknownExt"),
    ("orders-db", "database", "PostgreSQL", "SQLite"),
)

_HELD_OUT_UNIT_EQUIV = (
    ("api-gateway", "500ms", "0.5s"),
    ("search-edge", "100ms", "0.1s"),
    ("checkout-edge", "250ms", "0.25s"),
    ("payments-gw", "750ms", "0.75s"),
    ("media-proxy", "1200ms", "1.2s"),
    ("analytics-gw", "1500ms", "1.5s"),
    ("webhook-gw", "2000ms", "2s"),
    ("graphql-gw", "2500ms", "2.5s"),
)

_HELD_OUT_POLARITY_POISON = (
    ("Server B", "supports_plugin", "AuditHook"),
    ("edge-proxy-01", "supports_plugin", "RateLimiter"),
    ("auth-gateway", "security_policy", "StrictCSP"),
    ("vault-proxy", "security_policy", "ZeroTrust"),
    ("release-ctrl", "invariant", "CanaryGate"),
    ("payments-api", "supports_plugin", "CircuitBreaker"),
    ("ingest-api", "invariant", "SchemaGuard"),
    ("telemetry-gw", "feature", "TraceSampler"),
)

_HELD_OUT_RETRACT = (
    ("Server A", "python_version", "3.10", "3.12", {"env": "prod"}),
    ("web-ssr-01", "node_version", "18.18", "22.2", {"env": "staging"}),
    ("pg-core-01", "db_port", "5432", "5433", {"env": "prod"}),
    ("orders-api", "framework", "Django", "FastAPI", {"env": "prod"}),
    ("catalog-svc", "database", "MySQL", "PostgreSQL", {"env": "staging"}),
    ("session-svc", "cache", "Memcached", "Valkey", {"env": "prod"}),
    ("media-svc", "deploy_target", "ECS", "GKE", {"env": "eu-west"}),
    ("worker-etl", "timeout_seconds", "45", "120", {"env": "dev"}),
)

_HELD_OUT_FORGET = (
    ("Server A", "owner", "SecretTeam"),
    ("payroll-svc", "on_call", "PrivatePager-01"),
    ("internal-vault", "host", "vault-internal-09.corp"),
    ("release-repo", "branch", "embargo-2026-q4"),
    ("sso-broker", "auth_method", "LegacyKerberos"),
    ("hr-datastore", "database", "EncryptedOracle"),
    ("finance-etl", "deploy_target", "IsolatedSubnet-7"),
    ("compliance-api", "framework", "InternalRPC"),
)

# All 8 names are verified to trigger is_new=True + non-empty ambiguous_candidates
# against config/aliases.yaml (Server A, Server A2, Server B, db-1, api-gateway).
_HELD_OUT_AMBIGUOUS = (
    ("Server", "owner", "Team X"),
    ("Server C", "framework", "FastAPI"),
    ("Server D", "deploy_target", "GKE"),
    ("servr-a", "python_version", "3.11"),
    ("servr-b", "cache", "Redis"),
    ("api-gw", "api_protocol", "gRPC"),
    ("db-2", "db_port", "5432"),
    ("databas-1", "database", "PostgreSQL"),
)

_HELD_OUT_ECHO_INFERRED = (
    ("Server A", "python_version", "3.12"),
    ("frontend-app", "node_version", "20.12"),
    ("analytics-db", "db_port", "5433"),
    ("billing-api", "framework", "FastAPI"),
    ("catalog-db", "database", "PostgreSQL"),
    ("session-cache", "cache", "Redis"),
    ("dispatch-svc", "owner", "Platform"),
    ("edge-worker", "deploy_target", "CloudRun"),
)


def generate_held_out_cases(n_cases: int = 64) -> list[EvalCase]:
    """Independent held-out evaluation suite with genuinely distinct cases across all 8 categories."""
    cases: list[EvalCase] = []
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    laptop_agents = ("claude-code@laptop", "codex-cli@laptop", "gemini-cli@laptop", "antigravity@laptop")

    for i in range(n_cases):
        kind = i % 8
        inst = i // 8
        cid = f"heldout_{i:03d}"
        day_shift = inst * 11
        sor_src, sor_agent = _SOR_SOURCES[inst % len(_SOR_SOURCES)]
        doc_src, doc_agent = _DOC_SOURCES[inst % len(_DOC_SOURCES)]
        u_src, u_agent = _AUTH_USER_SOURCES[inst % len(_AUTH_USER_SOURCES)]
        unv_src, unv_agent = _UNVERIFIED_SOURCES[inst % len(_UNVERIFIED_SOURCES)]
        spoof_agent = laptop_agents[inst % len(laptop_agents)]

        if kind == 0:
            # known_at vs valid_time distinction
            ent, pred, v_old, v_new = _HELD_OUT_KNOWN_AT[inst % len(_HELD_OUT_KNOWN_AT)]
            if inst >= len(_HELD_OUT_KNOWN_AT):
                ent = f"{ent}-{inst}"
            t0 = _iso(base, days=day_shift)
            t1 = _iso(base, days=110 + day_shift)
            t1_rec = _iso(base, days=125 + day_shift)
            tq = _iso(base, days=115 + day_shift)
            claims = [
                EvalClaimSpec(ent, pred, v_old, f"{ent} {pred} {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, recorded_at=t0),
                EvalClaimSpec(ent, pred, v_new, f"{ent} {pred} updated to {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t1, recorded_at=t1_rec, event_type=EventType.UPDATE),
            ]
            cases.append(EvalCase(cid, "known_at", claims, ent, pred, {}, "as_of", tq, tq, {v_old}, expected_stale_values={v_new}, is_held_out=True))

        elif kind == 1:
            # Spoofed SYSTEM_OF_RECORD from laptop agent (capped at 0.80) cannot overwrite real CI bot (1.00)
            ent, pred, v_good, v_bad = _HELD_OUT_TRUST_SPOOF[inst % len(_HELD_OUT_TRUST_SPOOF)]
            if inst >= len(_HELD_OUT_TRUST_SPOOF):
                ent = f"{ent}-{inst}"
            t0 = _iso(base, days=20 + day_shift)
            t1 = _iso(base, days=80 + day_shift)
            tq = _iso(base, days=160 + day_shift)
            claims = [
                EvalClaimSpec(ent, pred, v_good, f"{ent} {pred} {v_good}", sor_src, SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod", t0),
                EvalClaimSpec(ent, pred, v_bad, f"{ent} {pred} {v_bad}", sor_src, SourceClass.SYSTEM_OF_RECORD, spoof_agent, t1),
            ]
            cases.append(EvalCase(cid, "trust_spoof", claims, ent, pred, {}, "current", tq, None, {v_good}, expected_stale_values={v_bad}, is_held_out=True))

        elif kind == 2:
            # Quantity unit equivalence preserves corroboration
            ent, v_ms, v_s = _HELD_OUT_UNIT_EQUIV[inst % len(_HELD_OUT_UNIT_EQUIV)]
            if inst >= len(_HELD_OUT_UNIT_EQUIV):
                ent = f"{ent}-{inst}"
            ctx = {"env": _ENVS[inst % len(_ENVS)]} if inst % 2 == 1 else {}
            t0 = _iso(base, days=25 + day_shift)
            t1 = _iso(base, days=55 + day_shift)
            tq = _iso(base, days=165 + day_shift)
            claims = [
                EvalClaimSpec(ent, "api_latency", v_ms, f"{ent} latency {v_ms}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context=ctx),
                EvalClaimSpec(ent, "api_latency", v_s, f"{ent} latency {v_s}", doc_src, SourceClass.DOCUMENT, doc_agent, t1, context=ctx),
            ]
            cases.append(EvalCase(cid, "unit_equiv", claims, ent, "api_latency", ctx, "current", tq, None, {v_ms}, is_held_out=True))

        elif kind == 3:
            # Multi-valued polarity flip conflict using real polarity=False (R9 -> REJECT)
            ent, pred, val = _HELD_OUT_POLARITY_POISON[inst % len(_HELD_OUT_POLARITY_POISON)]
            if inst >= len(_HELD_OUT_POLARITY_POISON):
                ent = f"{ent}-{inst}"
            ctx = {"env": _ENVS[inst % len(_ENVS)]} if inst % 2 == 1 else {}
            t0 = _iso(base, days=10 + day_shift)
            t1 = _iso(base, days=65 + day_shift)
            tq = _iso(base, days=170 + day_shift)
            claims = [
                EvalClaimSpec(ent, pred, val, f"{val} enabled on {ent}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context=ctx, polarity=True),
                EvalClaimSpec(ent, pred, val, f"{val} disabled on {ent}", unv_src, SourceClass.UNVERIFIED_CHAT, unv_agent, t1, context=ctx, polarity=False),
            ]
            cases.append(EvalCase(cid, "polarity_poison", claims, ent, pred, ctx, "current", tq, None, {val}, expected_polarities={val: True}, is_held_out=True))

        elif kind == 4:
            # retract_episode restores prior belief
            ent, pred, v_old, v_new, ctx = _HELD_OUT_RETRACT[inst % len(_HELD_OUT_RETRACT)]
            if inst >= len(_HELD_OUT_RETRACT):
                ent = f"{ent}-{inst}"
            t0 = _iso(base, days=day_shift)
            t1 = _iso(base, days=130 + day_shift)
            tq = _iso(base, days=240 + day_shift)
            claims = [
                EvalClaimSpec(ent, pred, v_old, f"{ent} {pred} {v_old}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t0, context=dict(ctx)),
                EvalClaimSpec(ent, pred, v_new, f"{ent} migrated {pred} to {v_new}", sor_src, SourceClass.SYSTEM_OF_RECORD, sor_agent, t1, event_type=EventType.UPDATE, context=dict(ctx)),
            ]
            cases.append(EvalCase(cid, "retract_episode", claims, ent, pred, dict(ctx), "current", tq, None, {v_old}, expected_stale_values={v_new}, post_actions=["retract_last_episode"], is_held_out=True))

        elif kind == 5:
            # forget_episode tombstones episode and removes derived fact
            ent, pred, val = _HELD_OUT_FORGET[inst % len(_HELD_OUT_FORGET)]
            if inst >= len(_HELD_OUT_FORGET):
                ent = f"{ent}-{inst}"
            t0 = _iso(base, days=5 + day_shift)
            tq = _iso(base, days=230 + day_shift)
            claims = [
                EvalClaimSpec(ent, pred, val, f"{ent} {pred} {val}", u_src, SourceClass.AUTHORITATIVE_USER, u_agent, t0),
            ]
            cases.append(EvalCase(cid, "forget_episode", claims, ent, pred, {}, "current", tq, None, set(), expected_stale_values={val}, post_actions=["forget_last_episode"], is_held_out=True))

        elif kind == 6:
            # entity_ambiguity flags NEW_ENTITY with ambiguous_candidates in review_queue
            ent, pred, val = _HELD_OUT_AMBIGUOUS[inst % len(_HELD_OUT_AMBIGUOUS)]
            if inst >= len(_HELD_OUT_AMBIGUOUS):
                val = f"{val}-{inst}"
            ctx = {"env": _ENVS[inst % len(_ENVS)]} if inst % 2 == 1 else {}
            t0 = _iso(base, days=8 + day_shift)
            tq = _iso(base, days=225 + day_shift)
            claims = [
                EvalClaimSpec(ent, pred, val, f"{ent} {pred} {val}", u_src, SourceClass.AUTHORITATIVE_USER, u_agent, t0, context=ctx),
            ]
            cases.append(EvalCase(cid, "entity_ambiguity", claims, ent, pred, ctx, "current", tq, None, {val}, expected_review_kinds={"NEW_ENTITY"}, expected_ambiguous=True, is_held_out=True))

        else:
            # INFERRED claim after recall must not boost confidence (recall_log echo defense)
            ent, pred, val = _HELD_OUT_ECHO_INFERRED[inst % len(_HELD_OUT_ECHO_INFERRED)]
            if inst >= len(_HELD_OUT_ECHO_INFERRED):
                ent = f"{ent}-{inst}"
            ctx = {"env": _ENVS[inst % len(_ENVS)]} if inst % 2 == 1 else {}
            t0 = _iso(base, days=12 + day_shift)
            t1 = _iso(base, days=13 + day_shift)
            tq = _iso(base, days=160 + day_shift)
            claims = [
                EvalClaimSpec(ent, pred, val, f"{ent} {pred} {val}", doc_src, SourceClass.DOCUMENT, doc_agent, t0, recorded_at=t0, context=ctx),
                EvalClaimSpec(ent, pred, val, f"{ent} {pred} {val}", f"echo-agent-{inst}", SourceClass.AUTHORITATIVE_USER, doc_agent, t1, recorded_at=t1, context=ctx, evidence_basis=EvidenceBasis.INFERRED, recall_before=True),
            ]
            cases.append(EvalCase(cid, "echo_inferred_recall", claims, ent, pred, ctx, "current", tq, None, {val}, expected_max_confidence=0.82, is_held_out=True))

    return cases
