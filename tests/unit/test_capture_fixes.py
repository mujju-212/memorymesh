"""Tests for P1 capture fixes: secret scrubbing, rule extractor guards, LLM JSON parsing."""

import json

from memorymesh.capture.extractor import extract_claims, ingest_transcript
from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.capture.scrub import scrub_secrets
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import Role, SourceClass


# ---------- BUG 1: scrub_secrets ----------


def test_scrub_jwt():
    token = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    out = scrub_secrets(f"auth header: {token}")
    assert token not in out
    assert "[REDACTED_JWT]" in out


def test_scrub_github_pat():
    token = "github_pat_11ABCDEFG0abcdefghijklmnopqrstuvwxyz0123456789"
    out = scrub_secrets(f"token={token}")
    assert token not in out
    assert "[REDACTED_GH_TOKEN]" in out


def test_scrub_github_oauth_and_slack_tokens():
    for tok in ("gho_abcdefghijklmnopqrstuvwx", "ghs_abcdefghijklmnopqrstuvwx"):
        out = scrub_secrets(tok)
        assert tok not in out and "[REDACTED_GH_TOKEN]" in out
    slack = "xoxb-1234567890-abcdefghijkl"
    out = scrub_secrets(f"slack={slack}")
    assert slack not in out
    assert "[REDACTED_SLACK_TOKEN]" in out


def test_scrub_aws_secret_access_key():
    secret = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
    assert len(secret) == 40
    out = scrub_secrets(f"AWS_SECRET_ACCESS_KEY={secret}")
    assert secret not in out
    assert "[REDACTED]" in out
    assert "AWS_SECRET_ACCESS_KEY=" in out


def test_scrub_pem_block():
    pem = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        "MIIEpAIBAAKCAQEA7\n"
        "-----END RSA PRIVATE KEY-----"
    )
    out = scrub_secrets(f"key material:\n{pem}\ndone")
    assert "PRIVATE KEY-----" not in out
    assert "[REDACTED_PRIVATE_KEY]" in out


def test_scrub_connection_string():
    cs = "postgres://admin:hunter2secret@db.internal:5432/prod"
    out = scrub_secrets(f"conn: {cs}")
    assert "hunter2secret" not in out
    assert "postgres://[REDACTED]@db.internal:5432/prod" in out


def test_scrub_json_api_key_form():
    out = scrub_secrets('config = {"api_key": "supersecretvalue123"}')
    assert "supersecretvalue123" not in out
    assert "[REDACTED]" in out


def test_scrub_existing_replacements_stable():
    assert scrub_secrets("sk-abcdefghijklmnop1234") == "[REDACTED_API_KEY]"
    assert scrub_secrets("ghp_abcdefghijklmnopqrstuvwx") == "[REDACTED_GH_TOKEN]"
    assert scrub_secrets("AKIAIOSFODNN7EXAMPLE") == "[REDACTED_AWS_KEY]"
    assert scrub_secrets("Bearer abcdefghijklmnop123") == "Bearer [REDACTED_TOKEN]"
    assert scrub_secrets("password=hunter2secret") == "password=[REDACTED]"


# ---------- BUG 2: rule extractor ----------


def test_rule_extractor_drops_negations():
    text = "Server A no longer uses Python 3.10. Server A does not use Python 3.12. Server A is not on db-1."
    claims = extract_claims_rule_based(text, "2026-01-01T00:00:00Z")
    assert claims == []


def test_rule_extractor_collects_multiple_claims_per_sentence():
    text = "Server A uses Python 3.12 and port is 5432."
    claims = extract_claims_rule_based(text, "2026-01-01T00:00:00Z")
    preds = {c["predicate"] for c in claims}
    assert preds == {"python_version", "db_port"}
    by_pred = {c["predicate"]: c["value"] for c in claims}
    assert by_pred["python_version"] == "3.12"
    assert by_pred["db_port"] == "5432"


def test_rule_extractor_survives_invalid_date():
    text = "On 2026-02-30 Server A uses Python 3.12."
    claims = extract_claims_rule_based(text, "2026-01-01T00:00:00Z")
    assert len(claims) == 1
    assert claims[0]["valid_from_explicit"] is False
    assert claims[0]["valid_from"] == "2026-01-01T00:00:00.000000Z"


def test_rule_extractor_still_extracts_positive_fact():
    text = "Server A uses Python 3.12 in prod."
    claims = extract_claims_rule_based(text, "2026-01-01T00:00:00Z")
    assert len(claims) == 1
    assert claims[0]["value"] == "3.12"
    assert claims[0]["context"].get("env") == "prod"


# ---------- BUG 3: LLM extractor fenced JSON ----------


def test_extract_claims_with_fenced_json():
    text = "Server A uses Python 3.12 in prod."
    payload = [
        {
            "subject": "Server A",
            "predicate": "python_version",
            "value": "3.12",
            "context": {"env": "prod"},
            "event_type": "STATE",
            "extraction_label": "EXTRACTED",
            "quote": "Server A uses Python 3.12 in prod.",
            "assertion": True,
        }
    ]
    fenced = "```json\n" + json.dumps(payload) + "\n```"
    claims = extract_claims(text, "2026-01-01T00:00:00Z", role=Role.DOCUMENT, llm_fn=lambda p: fenced)
    assert len(claims) == 1
    assert claims[0]["subject"] == "Server A"
    assert claims[0]["predicate"] == "python_version"
    assert claims[0]["extractor_version"] == "llm-v1"


def test_extract_claims_llm_invalid_json_falls_back_to_rules():
    claims = extract_claims(
        "Server A uses Python 3.12.",
        "2026-01-01T00:00:00Z",
        role=Role.DOCUMENT,
        llm_fn=lambda p: "not json at all",
    )
    assert len(claims) == 1
    assert claims[0]["value"] == "3.12"
    assert claims[0]["extractor_version"] == "rule-v2"


def test_scrub_asia_aws_secret_trailing_symbols_bearer_and_compound_keys():
    # ASIA temporary STS key
    assert scrub_secrets("key=ASIAIOSFODNN7EXAMPLE") == "key=[REDACTED_AWS_KEY]"

    # 40-char AWS secret ending in '=' and JSON form
    sec_eq = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKE="
    assert len(sec_eq) == 40
    out_eq = scrub_secrets(f"AWS_SECRET_ACCESS_KEY={sec_eq}")
    assert sec_eq not in out_eq and "AWS_SECRET_ACCESS_KEY=[REDACTED]" in out_eq

    out_json = scrub_secrets(f'{{"AWS_SECRET_ACCESS_KEY": "{sec_eq}"}}')
    assert sec_eq not in out_json and "[REDACTED]" in out_json

    # Bearer token with +/=
    bearer = "Bearer abcdefghijklmnop+/=="
    assert scrub_secrets(bearer) == "Bearer [REDACTED_TOKEN]"

    # Compound keys without eating trailing ',', '}', '.'
    for k in ("secret_key", "api-key", "apiKey", "access_token", "auth_token", "client_secret"):
        s = f'{{"{k}": "supersecret123", "ok": true}} and {k}=supersecret123.'
        cleaned = scrub_secrets(s)
        assert "supersecret123" not in cleaned
        assert ', "ok": true}' in cleaned
        assert cleaned.endswith(".")


def test_rule_extractor_contractions_conditionals_newlines_clauses_and_owner():
    # Contractions dropped
    for contraction in (
        "isn't", "aren't", "wasn't", "weren't", "didn't",
        "haven't", "hasn't", "won't", "wouldn't", "couldn't", "shouldn't",
    ):
        assert extract_claims_rule_based(
            f"Server A {contraction} using Python 3.12.",
            "2026-01-01T00:00:00Z",
        ) == []

    # General if conditionals dropped
    assert extract_claims_rule_based("If Server A uses Python 3.12, tests pass.", "2026-01-01T00:00:00Z") == []
    assert extract_claims_rule_based("Server A uses Python 3.12 if tests pass.", "2026-01-01T00:00:00Z") == []

    # Newline splitting
    nl_claims = extract_claims_rule_based(
        "Server A uses Python 3.12\ndb-1 port is 5432",
        "2026-01-01T00:00:00Z",
    )
    assert {(c["subject"], c["predicate"], c["value"]) for c in nl_claims} == {
        ("Server A", "python_version", "3.12"),
        ("db-1", "db_port", "5432"),
    }

    # Clause-scoped multi-subject extraction
    c1 = extract_claims_rule_based(
        "Server A uses Python 3.12 and db-1 port is 5432.",
        "2026-01-01T00:00:00Z",
    )
    assert {(c["subject"], c["predicate"], c["value"]) for c in c1} == {
        ("Server A", "python_version", "3.12"),
        ("db-1", "db_port", "5432"),
    }

    c2 = extract_claims_rule_based(
        "Server A uses Python 3.12 and Server B uses Python 3.11.",
        "2026-01-01T00:00:00Z",
    )
    assert {(c["subject"], c["predicate"], c["value"]) for c in c2} == {
        ("Server A", "python_version", "3.12"),
        ("Server B", "python_version", "3.11"),
    }

    # Owner trailing preposition trimmed
    own = extract_claims_rule_based("Server A is owned by Platform in prod.", "2026-01-01T00:00:00Z")
    assert len(own) == 1
    assert own[0]["predicate"] == "owner"
    assert own[0]["value"] == "Platform"


def test_llm_extractor_prose_fence_bad_item_event_type_and_time_phrase():
    text = "Server A migrated to Python 3.12 in prod on 2026-11-01."
    payload = [
        {"bad": "missing required fields"},
        {
            "subject": "Server A",
            "predicate": "python_version",
            "value": "3.12",
            "context": {"env": "prod"},
            "event_type": "NOT_A_TYPE",
            "time_phrase": "on 2026-11-01",
            "extraction_label": "EXTRACTED",
            "quote": text,
            "assertion": True,
        },
    ]
    prose_fenced = "Here are the extracted claims:\n```json\n" + json.dumps(payload) + "\n```\nLet me know!"
    claims = extract_claims(text, "not-a-date", role=Role.DOCUMENT, llm_fn=lambda p: prose_fenced)
    assert len(claims) == 1
    assert claims[0]["event_type"] == "STATE"
    assert claims[0]["valid_from"] == "2026-11-01T00:00:00.000000Z"
    assert claims[0]["valid_from_explicit"] is True

    # Quarter time_phrase sets valid_from and valid_to
    q_text = "In Q1 2026 Server A used Python 3.11."
    q_payload = [
        {
            "subject": "Server A",
            "predicate": "python_version",
            "value": "3.11",
            "time_phrase": "in Q1 2026",
            "quote": q_text,
            "assertion": True,
        }
    ]
    q_claims = extract_claims(q_text, "2026-06-01T00:00:00Z", llm_fn=lambda p: json.dumps(q_payload))
    assert len(q_claims) == 1
    assert q_claims[0]["valid_from"] == "2026-01-01T00:00:00.000000Z"
    assert q_claims[0]["valid_to"] == "2026-04-01T00:00:00.000000Z"


def test_ingest_transcript_guards_blocks_rate_limit_and_refreshes_status(tmp_path):
    transcript = tmp_path / "mixed.jsonl"
    lines = [
        "{not valid json",
        json.dumps({"role": "USER", "content": [{"type": "text", "text": "   "}]}),
        json.dumps(
            {
                "role": "USER",
                "source_id": "eng-alice",
                "source_class": "AUTHORITATIVE_USER",
                "occurred_at": "2026-01-01T00:00:00Z",
                "content": [{"type": "text", "text": "Server A runs Python 3.12 in prod."}],
            }
        ),
        json.dumps(
            {
                "role": "TOOL_OUTPUT",
                "source_id": "ci-deploy-bot",
                "source_class": "SYSTEM_OF_RECORD",
                "occurred_at": "2026-01-02T00:00:00Z",
                "text": "Server A runs Python 3.13 in prod.",
            }
        ),
    ]
    transcript.write_text("\n".join(lines), encoding="utf-8")

    mm = MemoryMesh(":memory:")
    try:
        res = ingest_transcript(mm, transcript, agent_id="claude-code@laptop")
        assert res["claims_ingested"] == 1
        assert res["episodes_processed"] == 1
        assert res["results"][0]["fact_status"] == "ACTIVE"
        assert res["results"][0]["decision"] is not None
        # Malformed JSONL line + disallowed SYSTEM_OF_RECORD for claude-code@laptop recorded cleanly
        errors = {r["error"] for r in res["rejected"]}
        assert "malformed_json" in errors
        assert "source_class_not_allowed" in errors

        # Short Bearer token and mid-sentence conditional with decimal
        assert scrub_secrets("Authorization: Bearer abc+def/ghi==") == "Authorization: Bearer [REDACTED_TOKEN]"
        assert extract_claims_rule_based("We deploy if Server A uses Python 3.12 then restart.", "2026-01-01T00:00:00Z") == []
        assert extract_claims_rule_based("Restart if Server A uses Python 3.12.", "2026-01-01T00:00:00Z") == []
    finally:
        mm.close()

    # Rate limit enforcement in ingest_transcript
    mm_rl = MemoryMesh(":memory:")
    try:
        mm_rl.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A runs Python 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-01-01T00:00:00Z",
        )
        # Seed rejected claims up to max_rejected_per_agent
        limit = mm_rl.cfg.max_rejected_per_agent
        for i in range(limit):
            mm_rl.remember(
                subject="Server A",
                predicate="python_version",
                value=f"3.{100 + i}",
                quote=f"rumor {i}",
                source_id="slack-anon",
                source_class=SourceClass.UNVERIFIED_CHAT,
                agent_id="claude-code@laptop",
                valid_from="2026-01-02T00:00:00Z",
                auto_replay=False,
            )
        mm_rl.replay()

        rl_file = tmp_path / "rl.jsonl"
        rl_file.write_text(
            json.dumps(
                {
                    "role": "USER",
                    "source_id": "eng-alice",
                    "source_class": "AUTHORITATIVE_USER",
                    "occurred_at": "2026-01-03T00:00:00Z",
                    "text": "Server B runs Python 3.11 in prod.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        rl_res = ingest_transcript(mm_rl, rl_file, agent_id="claude-code@laptop")
        assert rl_res["claims_ingested"] == 0
        assert any(r["error"] == "rate_limit_exceeded" for r in rl_res["rejected"])
    finally:
        mm_rl.close()
