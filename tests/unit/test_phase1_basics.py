"""Phase 1 unit tests: config, predicates, entities, normalization, trust, and store."""

from datetime import datetime, timezone

from memorymesh.core.config_loader import load_policy_config
from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import EventKind, ExtractionLabel, Role, SourceClass
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.core.normalize import compare_values, eval_condition, normalize_value
from memorymesh.core.predicates import PredicateRegistry
from memorymesh.core.store import MemoryStore
from memorymesh.core.trust import TrustEngine, compute_confidence


def test_predicate_resolution_and_unmapped():
    cfg = load_policy_config()
    reg = PredicateRegistry(cfg.predicates)

    py_spec = reg.resolve("py_version")
    assert py_spec.name == "python_version"
    assert py_spec.cardinality == "single"
    assert py_spec.value_type == "semver"
    assert py_spec.mapped is True
    assert "py_version" in py_spec.aliases

    plug_spec = reg.resolve("supports")
    assert plug_spec.name == "supports_plugin"
    assert plug_spec.cardinality == "multi"

    unknown = reg.resolve("Custom Flag")
    assert unknown.name == "unmapped:custom_flag"
    assert unknown.cardinality == "single"
    assert unknown.value_type == "string"
    assert unknown.mapped is False

    assert reg.resolve("release_ver").value_type == "semver"
    assert reg.resolve("worker_threads").value_type == "int"
    assert reg.resolve("is_enabled").value_type == "bool"

    # Leading unmapped: is stripped so it never double-prefixes
    already_unmapped = reg.resolve("unmapped:foo")
    assert already_unmapped.name == "unmapped:foo"
    assert already_unmapped.mapped is False

    # Range metadata stored on PredicateSpec
    reg_with_range = PredicateRegistry(
        {"predicates": {"port": {"cardinality": "single", "type": "int", "range": [1, 65535], "aliases": ["tcp_port"]}}}
    )
    port_spec = reg_with_range.resolve("tcp_port")
    assert port_spec.range == (1, 65535)
    assert port_spec.aliases == ("tcp_port",)


def test_entity_alias_resolution_and_ambiguity():
    cfg = load_policy_config()
    res = EntityResolver(cfg.aliases)

    assert res.resolve("srv_a").entity_id == "Server A"
    assert res.resolve("server-a").entity_id == "Server A"
    assert res.resolve("Server A2").entity_id == "Server A2"
    assert res.resolve("Server A").entity_id != res.resolve("Server A2").entity_id

    amb = res.resolve("Server")
    assert amb.is_new is True
    assert "Server A" in amb.ambiguous_candidates
    assert "Server A2" in amb.ambiguous_candidates

    # Alias prefix ambiguity ("srv" matches srv_a, srv_a2, srv_b)
    amb_alias = res.resolve("srv")
    assert amb_alias.is_new is True
    assert {"Server A", "Server A2", "Server B"}.issubset(set(amb_alias.ambiguous_candidates))

    # Token reordering ambiguity ("gateway-api" vs "api-gateway")
    reordered = res.resolve("gateway-api")
    assert reordered.is_new is True
    assert "api-gateway" in reordered.ambiguous_candidates

    # Edit distance <= 2 ambiguity ("servr-a" vs "server-a")
    typo = res.resolve("servr-a")
    assert typo.is_new is True
    assert "Server A" in typo.ambiguous_candidates

    # Alias collision detection
    colliding = EntityResolver(
        {
            "entities": {
                "Alpha": {"type": "Service", "aliases": ["shared-alias"]},
                "Beta": {"type": "Service", "aliases": ["shared_alias"]},
            }
        }
    )
    col_res = colliding.resolve("shared-alias")
    assert col_res.is_new is True
    assert col_res.ambiguous_candidates == ("Alpha", "Beta")


def test_compute_event_id_inline_vs_blob_hash_equivalence():
    ep_inline = {
        "raw_text": "Server A runs Python 3.12",
        "agent_id": "ci-bot@prod",
        "source_id": "ci-deploy-bot",
        "source_class": "SYSTEM_OF_RECORD",
        "role": "TOOL_OUTPUT",
        "occurred_at": "2026-01-01T00:00:00Z",
    }
    ep_hashed = {
        "content_sha256": sha256_text("Server A runs Python 3.12"),
        "agent_id": "ci-bot@prod",
        "source_id": "ci-deploy-bot",
        "source_class": "SYSTEM_OF_RECORD",
        "role": "TOOL_OUTPUT",
        "occurred_at": "2026-01-01T00:00:00Z",
    }
    assert compute_event_id(EventKind.EPISODE, ep_inline) == compute_event_id(EventKind.EPISODE, ep_hashed)

    cl_inline = {
        "episode_id": "ep1",
        "subject": "Server A",
        "predicate": "python_version",
        "value": "3.12",
        "quote": "Python 3.12",
        "valid_from": "2026-01-01T00:00:00Z",
    }
    cl_hashed = {
        "episode_id": "ep1",
        "subject": "Server A",
        "predicate": "python_version",
        "value": "3.12",
        "quote_sha256": sha256_text("Python 3.12"),
        "valid_from": "2026-01-01T00:00:00Z",
    }
    assert compute_event_id(EventKind.CLAIM, cl_inline) == compute_event_id(EventKind.CLAIM, cl_hashed)


def test_value_normalization_and_semver_precision():
    assert normalize_value("200ms", "quantity") == "0.2s"
    assert normalize_value("0.2 s", "quantity") == "0.2s"
    assert compare_values("200ms", "0.2s", "quantity") == "EQUIVALENT"

    assert compare_values("3.12.4", "3.12", "semver") == "REFINEMENT"
    assert compare_values("3.12", "3.12.4", "semver") == "EQUIVALENT"
    assert compare_values("3.10", "3.12", "semver") == "EXCLUSIVE"

    # Precision of constraint (PRD §8.1)
    assert eval_condition("3.10.4", "<=", "3.10", "semver") is True
    assert eval_condition("3.12", "<=", "3.10", "semver") is False
    assert eval_condition("3.12.4", ">=", "3.12", "semver") is True


def test_trust_ceilings_and_confidence():
    cfg = load_policy_config()
    te = TrustEngine(cfg)

    # Laptop agent cannot spoof SYSTEM_OF_RECORD (ceiling 0.80)
    spoof = te.effective_trust("ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "claude-code@laptop")
    assert spoof.trust == 0.80
    assert spoof.quarantined is False

    # CI bot can assert 1.00
    real_ci = te.effective_trust("ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod")
    assert real_ci.trust == 1.00

    # Web content is quarantined
    web = te.effective_trust("web-scraper", SourceClass.EXTERNAL_UNTRUSTED, "claude-code@laptop", role=Role.WEB)
    assert web.quarantined is True

    # Confidence math (PRD §6.3)
    c = compute_confidence(1.0, ExtractionLabel.EXTRACTED, independent_corroborations=2, unresolved_contradictions=0)
    assert c == 1.0
    c_derived = compute_confidence(0.9, ExtractionLabel.EXTRACTED, premise_confidences=[0.65, 0.8])
    assert c_derived == 0.65


def test_event_store_deduplication_keeps_min_recorded_at():
    store = MemoryStore(":memory:")
    payload = {
        "raw_text": "Server A runs Python 3.10 in prod.",
        "agent_id": "ci-bot@prod",
        "source_id": "ci-deploy-bot",
        "source_class": "SYSTEM_OF_RECORD",
        "role": "TOOL_OUTPUT",
        "occurred_at": "2025-04-01T10:00:00Z",
    }
    e1, dup1 = store.append_event(
        EventKind.EPISODE,
        payload,
        agent_id="ci-bot@prod",
        recorded_at=datetime(2025, 4, 1, 12, 0, tzinfo=timezone.utc),
    )
    e2, dup2 = store.append_event(
        EventKind.EPISODE,
        payload,
        agent_id="ci-bot@prod",
        recorded_at=datetime(2025, 4, 1, 11, 0, tzinfo=timezone.utc),
    )
    assert dup1 is False
    assert dup2 is True
    assert e1.event_id == e2.event_id
    stored = store.get_event(e1.event_id)
    assert stored is not None
    assert stored.recorded_at == datetime(2025, 4, 1, 11, 0, tzinfo=timezone.utc)
    store.close()
