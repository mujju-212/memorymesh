"""P14 regression tests: 12-month project & general-purpose accuracy, verify_draft, ask abstention, context pinning."""

from __future__ import annotations

from pathlib import Path

from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.context.builder import build_context
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, SourceClass
from memorymesh.locate import locate
from memorymesh.registry import ProjectEntry, ProjectRegistry
from memorymesh.workspace import init_workspace


# ---------------------------------------------------------------------------
# 1. verify_draft: version boundary + env matching + prose prohibitions
# ---------------------------------------------------------------------------


def test_verify_draft_no_fp_on_postgres_16_4_and_catches_prose_prohibitions() -> None:
    mm = MemoryMesh(":memory:")
    try:
        mm.remember(
            subject="project:acme-payments",
            predicate="database",
            value="Postgres 16",
            quote="Prod moved to Postgres 16",
            context={"env": "prod"},
            source_id="lead",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2025-05-01T12:00:00Z",
            event_type=EventType.STATE,
        )
        mm.remember(
            subject="project:acme-payments",
            predicate="database",
            value="Postgres 16.4",
            quote="Prod upgraded to Postgres 16.4",
            context={"env": "prod"},
            source_id="lead",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2025-08-01T12:00:00Z",
            event_type=EventType.UPDATE,
        )
        mm.remember(
            subject="project:acme-payments",
            predicate="database",
            value="SQLite",
            quote="Dev uses SQLite",
            context={"env": "dev"},
            source_id="lead",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2025-01-01T12:00:00Z",
            event_type=EventType.STATE,
        )
        mm.remember(
            subject="project:acme-payments",
            predicate="security_policy",
            value="Never use yaml.load or pickle in production",
            quote="Never use yaml.load or pickle in production",
            source_id="lead",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2025-04-01T12:00:00Z",
            event_type=EventType.STATE,
        )
        mm.remember(
            subject="project:acme-payments",
            predicate="invariant",
            value="Deprecated /v1/charge, use /v2/intents",
            quote="Deprecated /v1/charge, use /v2/intents",
            source_id="lead",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from="2025-07-01T12:00:00Z",
            event_type=EventType.STATE,
        )

        # Compliant drafts must NOT trigger false positives
        ok1 = mm.verify_draft("PR: Load config with yaml.safe_load(raw) and store in Postgres 16.4.")
        assert ok1["grounded"] is True, f"Unexpected FP: {ok1['contradictions']}"
        ok2 = mm.verify_draft("PR: Checkout calls POST /v2/intents with Postgres 16.4.")
        assert ok2["grounded"] is True, f"Unexpected FP: {ok2['contradictions']}"

        # Violating drafts MUST be caught
        bad_yaml = mm.verify_draft("PR: data = yaml.load(raw_config)")
        assert bad_yaml["grounded"] is False
        bad_pickle = mm.verify_draft("PR: Cache session using pickle.loads(blob)")
        assert bad_pickle["grounded"] is False
        bad_route = mm.verify_draft("PR: Checkout flow calls POST /v1/charge")
        assert bad_route["grounded"] is False
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 2. ask() abstention on never-told facts + custom predicate fallback
# ---------------------------------------------------------------------------


def test_ask_abstains_on_unanswerable_and_handles_compound_predicates() -> None:
    mm = MemoryMesh(":memory:")
    try:
        mm.remember("Alex", "location", "Bengaluru", "Alex lives in Bengaluru", valid_from="2025-01-10T12:00:00Z")
        mm.remember("Alex", "location", "Austin", "Alex moved to Austin", valid_from="2025-10-10T12:00:00Z", event_type=EventType.UPDATE)
        mm.remember("Alex", "prefers", "dark mode", "Alex prefers dark mode", valid_from="2025-01-15T12:00:00Z")
        mm.remember("Alex", "meeting_preference", "no meetings before 10am", "No meetings before 10am", valid_from="2025-02-01T12:00:00Z")
        mm.remember("acme-payments", "stripe_sdk", "Stripe SDK v14", "Upgraded to Stripe SDK v14", valid_from="2025-09-01T12:00:00Z")

        # Never-told questions must abstain cleanly instead of dumping unrelated facts
        for q in (
            "What car does Alex drive?",
            "What is Alex's phone number?",
            "What Kubernetes cluster region hosts the analytics warehouse?",
            "Who is the CFO of Acme Payments?",
        ):
            ans = mm.ask(q)["result"]
            assert ans["primary_beliefs"] == [], f"Leaked beliefs on {q!r}: {ans['primary_beliefs']}"
            assert ans["abstain"] is True, f"Expected abstain=True on {q!r}"

        # Compound predicates must resolve cleanly
        sdk = mm.ask("What Stripe SDK version do we use for acme-payments?")["result"]
        assert any("v14" in str(b["value"]) for b in sdk["primary_beliefs"])

        mtg = mm.ask("What is Alex's meeting preference?")["result"]
        assert any("10am" in str(b["value"]) for b in mtg["primary_beliefs"])

        # Past-tense location query
        hist = mm.ask("Where did Alex live in February 2025?")["result"]
        assert any("Bengaluru" in str(b["value"]) for b in hist["primary_beliefs"])
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 3. Context packing: NEVER invariant rules pinned + budget redistributed + env tag
# ---------------------------------------------------------------------------


def test_get_context_pins_invariant_rules_under_noise(tmp_path: Path) -> None:
    ws = init_workspace(tmp_path)
    ProjectRegistry(ws.db_path).register(ProjectEntry(project_id='demo', name='demo', rel_path='.', created_at='2025-01-01T00:00:00Z', last_scan_at=None, last_commit=None, scanner_version='1'))
    loc = locate(tmp_path)
    mm = MemoryMesh(loc.db_path)
    try:
        # 120 noisy recent facts
        for i in range(120):
            mm.remember(
                f"project:{loc.project_id}/noise_{i}",
                "description",
                f"Background metric {i}",
                f"Background metric {i}",
                source_class=SourceClass.AUTHORITATIVE_USER,
                valid_from="2025-12-20T12:00:00Z",
            )
        # 3 older critical NEVER invariant rules
        rules = [
            "NEVER run DROP TABLE in production",
            "NEVER log customer card PAN numbers",
            "NEVER bypass CSRF check on OAuth authorize",
        ]
        for idx, r in enumerate(rules):
            mm.remember(
                f"project:{loc.project_id}",
                "invariant",
                r,
                r,
                context={"env": "prod"},
                source_class=SourceClass.SYSTEM_OF_RECORD,
                valid_from=f"2025-01-1{idx}T12:00:00Z",
            )

        ctx = build_context(loc, query=None, budget_tokens=600, scope="project", mesh=mm)
        for r in rules:
            assert r in ctx.text, f"Critical invariant dropped from context: {r}"
        assert "env=prod" in ctx.text
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 4. Predicate cardinality, aliases & polarity transitions
# ---------------------------------------------------------------------------


def test_predicate_cardinality_aliases_and_polarity_transitions() -> None:
    mm = MemoryMesh(":memory:")
    try:
        # Multi-value sets coexist
        for lang in ("python", "typescript", "go"):
            mm.remember("sdk", "supported_languages", lang, f"Supports {lang}", valid_from="2025-01-01T12:00:00Z")
        langs = {b["value"] for b in mm.recall("sdk", "supported_languages")["primary_beliefs"]}
        assert langs == {"python", "typescript", "go"}

        for origin in ("https://app.acme.com", "https://admin.acme.com"):
            mm.remember("api", "allowed_origins", origin, f"Origin {origin}", valid_from="2025-01-01T12:00:00Z")
        origins = {b["value"] for b in mm.recall("api", "allowed_origins")["primary_beliefs"]}
        assert origins == {"https://app.acme.com", "https://admin.acme.com"}

        # Aliases collapse into canonical predicates
        mm.remember("svc", "database", "MySQL", "uses MySQL", valid_from="2025-01-01T12:00:00Z")
        mm.remember("svc", "db", "Postgres", "uses Postgres", valid_from="2025-06-01T12:00:00Z", event_type=EventType.UPDATE)
        db_vals = [b["value"] for b in mm.recall("svc", "database")["primary_beliefs"]]
        assert db_vals == ["Postgres"]

        # Polarity flip + new value on single-valued predicate supersedes old NOT(yes)
        mm.remember("Alex", "drinks_coffee", "yes", "Stopped coffee", polarity=False, valid_from="2025-07-01T12:00:00Z", event_type=EventType.UPDATE)
        mm.remember("Alex", "drinks_coffee", "decaf", "Started decaf", polarity=True, valid_from="2025-11-01T12:00:00Z", event_type=EventType.UPDATE)
        coffee = mm.recall("Alex", "drinks_coffee")["primary_beliefs"]
        assert [(b["value"], b["polarity"]) for b in coffee] == [("decaf", True)]

        # Multi-value phrased polarity flip raises DISPUTE
        mm.remember("cache-svc", "uses", "Redis", "uses Redis", polarity=True, source_id="a1", valid_from="2025-05-01T12:00:00Z", valid_from_explicit=True)
        mm.remember("cache-svc", "uses", "uses Redis", "does not use Redis", polarity=False, source_id="a2", valid_from="2025-05-01T12:00:00Z", valid_from_explicit=True)
        rec = mm.recall("cache-svc", "uses")
        assert len(rec["disputes"]) == 1
    finally:
        mm.close()


# ---------------------------------------------------------------------------
# 5. 1st-person general-purpose rule extraction & moved-to location fix
# ---------------------------------------------------------------------------


def test_first_person_general_purpose_extraction() -> None:
    ts = "2025-05-15T12:00:00Z"
    cases = [
        ("I live in Bengaluru", "location", "Bengaluru", True),
        ("Just moved to San Francisco for the new role", "location", "San Francisco", True),
        ("I work at Stripe as a backend engineer", "works_at", "Stripe", True),
        ("I'm severely allergic to peanuts", "allergy", "peanuts", True),
        ("I went vegetarian in March", "diet", "vegetarian", True),
        ("I stopped drinking coffee in July", "drinks_coffee", "coffee", False),
        ("No meetings before 10am please", "meeting_preference", "no meetings before 10am", True),
        ("My manager is Priya", "manager", "Priya", True),
        ("My dog's name is Pixel", "pet_name", "Pixel", True),
        ("Alex moved to San Francisco", "location", "San Francisco", True),
    ]
    for utterance, exp_pred, exp_val, exp_pol in cases:
        claims = extract_claims_rule_based(utterance, ts, known_subjects=["Alex"])
        assert any(
            c["predicate"] == exp_pred
            and exp_val.lower() in str(c["value"]).lower()
            and bool(c.get("polarity", True)) is exp_pol
            for c in claims
        ), f"Failed on {utterance!r}: got {claims}"
