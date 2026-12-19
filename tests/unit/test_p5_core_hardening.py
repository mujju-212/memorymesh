"""Unit tests for P5 core hardening fixes (Track 3)."""

from __future__ import annotations

from datetime import datetime, timezone

from memorymesh.capture.scrub import scrub_secrets
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.core.policy import scope_relation


def test_scrub_new_secret_patterns_and_preserve_ssh_url() -> None:
    aiza = "AIza" + "A" * 35
    stripe = "rk_live_" + "1234567890abcdef"
    stripe_pk = "pk_live_" + "abcdef1234567890"
    sendgrid = "SG." + "a" * 22 + "." + "b" * 22
    hf = "hf_" + "aBcDeFgHiJkLmNoPqRsTuV"
    npm = "npm_" + "1234567890abcdefghij12"
    pypi = "pypi-" + "AgEIcHlwaS5vcmcCJDEyMzQ1Njc4"
    basic = "Authorization: Basic dXNlcjpwYXNzd29yZA=="
    client_sec = "client_secret=my_super_secret_val_99"
    pg = "postgres://user:pass@host/db"
    ssh_url = "ssh://git@github.com/org/repo.git"

    for secret in (aiza, stripe, stripe_pk, sendgrid, hf, npm, pypi):
        out = scrub_secrets(f"leak={secret}")
        assert secret not in out
        assert "[REDACTED_API_KEY]" in out

    out_basic = scrub_secrets(basic)
    assert "dXNlcjpwYXNzd29yZA==" not in out_basic
    assert "[REDACTED_TOKEN]" in out_basic

    out_cs = scrub_secrets(client_sec)
    assert "my_super_secret_val_99" not in out_cs
    assert "[REDACTED]" in out_cs

    out_pg = scrub_secrets(pg)
    assert "user:pass" not in out_pg
    assert "postgres://[REDACTED]@host/db" == out_pg

    assert scrub_secrets(ssh_url) == ssh_url


def test_remember_and_remember_batch_scrub_secrets_and_preserve_ssh() -> None:
    mm = MemoryMesh(":memory:")
    aiza = "AIza" + "Z" * 35
    sk = "sk-1234567890abcdefghijklmnop"
    pg = "postgres://user:pass@host/db"
    ssh_url = "ssh://git@github.com/org/repo.git"

    res = mm.remember(
        subject="ServiceA",
        predicate="config_note",
        value=f"key={sk} gemini={aiza} db={pg} repo={ssh_url}",
        quote=f"raw quote {sk} {aiza} {pg} {ssh_url}",
        raw_text=f"header raw quote {sk} {aiza} {pg} {ssh_url} footer",
        source_id="dev",
        source_class=SourceClass.AUTHORITATIVE_USER,
        valid_from="2026-01-01T00:00:00Z",
    )
    fact = mm.store.get_fact(res["claim_id"])
    assert fact is not None
    assert sk not in fact["value"]
    assert aiza not in fact["value"]
    assert "user:pass" not in fact["value"]
    assert "postgres://[REDACTED]@host/db" in fact["value"]
    assert ssh_url in fact["value"]

    explained = mm.explain(res["claim_id"])
    ep_text = explained["episode"]["raw_text"]
    cl_quote = explained["claim"]["quote"]
    for text in (ep_text, cl_quote):
        assert sk not in text
        assert aiza not in text
        assert "user:pass" not in text
        assert ssh_url in text

    batch_res = mm.remember_batch(
        [
            {
                "raw_text": f"batch ep batch quote {sk} {aiza} {pg} {ssh_url}",
                "source_id": "batch-src",
                "source_class": SourceClass.AUTHORITATIVE_USER,
                "occurred_at": "2026-01-02T00:00:00Z",
                "claims": [
                    {
                        "subject": "ServiceB",
                        "predicate": "config_note",
                        "value": f"batch {sk} {pg} {ssh_url}",
                        "quote": f"batch quote {sk} {aiza} {pg} {ssh_url}",
                        "valid_from": "2026-01-02T00:00:00Z",
                    }
                ],
            }
        ]
    )
    b_fact = mm.store.get_fact(batch_res["claim_ids"][0])
    assert b_fact is not None
    assert sk not in b_fact["value"]
    assert "user:pass" not in b_fact["value"]
    assert ssh_url in b_fact["value"]

    b_expl = mm.explain(batch_res["claim_ids"][0])
    assert sk not in b_expl["episode"]["raw_text"]
    assert aiza not in b_expl["episode"]["raw_text"]
    assert aiza not in b_expl["claim"]["quote"]
    assert ssh_url in b_expl["episode"]["raw_text"]


def test_scope_relation_env_region_case_insensitive() -> None:
    assert scope_relation({"env": "PROD"}, {"env": "prod"}) == "EQUAL"
    assert scope_relation({"region": "US-EAST-1"}, {"region": "us-east-1"}) == "EQUAL"
    assert scope_relation({"env": "PROD", "region": "EU"}, {"env": "prod", "region": "eu"}) == "EQUAL"
    assert scope_relation({"env": "PROD"}, {"env": "staging"}) == "DISJOINT"
    # Non-env/region keys stay case-sensitive
    assert scope_relation({"tenant": "Acme"}, {"tenant": "acme"}) == "DISJOINT"


def test_env_case_insensitive_supersedes_instead_of_disjoint() -> None:
    mm = MemoryMesh(":memory:")
    r1 = mm.remember(
        subject="CampusConnect",
        predicate="framework",
        value="Django",
        quote="CampusConnect uses Django in PROD.",
        context={"env": "PROD"},
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        valid_from="2026-01-01T00:00:00Z",
    )
    r2 = mm.remember(
        subject="CampusConnect",
        predicate="framework",
        value="FastAPI",
        quote="CampusConnect switched to FastAPI in prod.",
        context={"env": "prod"},
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        valid_from="2026-02-01T00:00:00Z",
    )
    f1 = mm.store.get_fact(r1["claim_id"])
    f2 = mm.store.get_fact(r2["claim_id"])
    assert f1 is not None and f2 is not None
    assert f2["status"] == "ACTIVE"
    assert f1["status"] == "HISTORICAL"
    assert r2["decision"] is not None
    assert r2["decision"]["outcome"] == "REPLACE_UPDATE"


def test_fts_recall_finds_active_fact_beyond_50_historical_rows() -> None:
    mm = MemoryMesh(":memory:")
    token = "zephyrclustertoken"
    batch_claims = []
    quote_lines = []
    for i in range(60):
        q = f"OldSvc{i} used {token} node-{i}"
        quote_lines.append(q)
        batch_claims.append(
            {
                "subject": f"OldSvc{i}",
                "predicate": "deployment_note",
                "value": f"deprecated {token} node-{i}",
                "quote": q,
                "valid_from": f"2025-01-01T00:{i:02d}:00Z",
                "valid_to": f"2025-02-01T00:{i:02d}:00Z",
            }
        )
    live_q = f"LiveSvc currently runs {token} primary"
    quote_lines.append(live_q)
    batch_claims.append(
        {
            "subject": "LiveSvc",
            "predicate": "deployment_note",
            "value": f"active {token} primary",
            "quote": live_q,
            "valid_from": "2026-01-01T00:00:00Z",
        }
    )
    mm.remember_batch(
        [
            {
                "raw_text": "\n".join(quote_lines),
                "source_id": "ops",
                "source_class": SourceClass.AUTHORITATIVE_USER,
                "occurred_at": "2026-01-01T00:00:00Z",
                "claims": batch_claims,
            }
        ]
    )

    recalled = mm.recall(query=token, now=datetime(2026, 6, 1, tzinfo=timezone.utc))
    active_ids = {f["entity"] for f in recalled["primary_beliefs"]}
    assert any("livesvc" in eid.lower() for eid in active_ids)


def test_wal_checkpoint_interval_resets_after_threshold(tmp_path) -> None:
    db_file = tmp_path / "wal_test.db"
    mm = MemoryMesh(db_file)
    try:
        mm.store._wal_checkpoint_interval = 5
        for i in range(5):
            mm.add_episode(
                raw_text=f"episode {i}",
                source_id="src",
                source_class=SourceClass.AUTHORITATIVE_USER,
            )
        assert mm.store._writes_since_checkpoint == 0
    finally:
        mm.close()
