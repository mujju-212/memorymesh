"""Regression tests for P0/P1/P2 engine fixes: TRD D4 blobs, tombstone immutability, brief polarity, incremental replay, FTS5."""

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, EventType, SourceClass
from memorymesh.core.hashing import compute_event_id, sha256_text


def _make_claim(mm: MemoryMesh, subject: str = "Server A", predicate: str = "owner") -> dict:
    return mm.remember(
        subject=subject,
        predicate=predicate,
        value="Ops",
        quote=f"{subject} {predicate} is Ops",
        raw_text=f"{subject} {predicate} is Ops per the runbook",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id="claude-code@laptop",
        valid_from="2026-01-01T00:00:00Z",
    )


def test_forget_episode_deletes_blobs_keeps_event_log_immutable_and_hash_valid():
    mm = MemoryMesh(":memory:")
    try:
        claim = _make_claim(mm)
        episode_id = claim["episode_id"]
        ep_before = mm.store.get_event(episode_id)
        cl_before = mm.store.get_event(claim["claim_id"])
        assert ep_before is not None and cl_before is not None
        original_event_id = ep_before.event_id
        original_raw_text = "Server A owner is Ops per the runbook"
        original_quote = "Server A owner is Ops"
        content_sha = sha256_text(original_raw_text)
        quote_sha = sha256_text(original_quote)

        # Zero PII in events.payload (TRD D4)
        assert "raw_text" not in ep_before.payload
        assert ep_before.payload["content_sha256"] == content_sha
        assert "quote" not in cl_before.payload
        assert cl_before.payload["quote_sha256"] == quote_sha
        assert mm.store.get_blob(content_sha) == original_raw_text
        assert mm.store.get_blob(quote_sha) == original_quote

        original_payload_json = dict(ep_before.payload)

        result = mm.forget_episode(episode_id, reason="privacy request")

        # TOMBSTONE event exists referencing the episode
        tombstones = [ev for ev in mm.store.get_events(kinds=[EventKind.TOMBSTONE])]
        assert len(tombstones) == 1
        assert tombstones[0].payload["episode_id"] == episode_id
        assert result["tombstone_id"] == tombstones[0].event_id
        assert result["episode_id"] == episode_id

        # Blobs deleted from blobs table
        assert mm.store.get_blob(content_sha) is None
        assert mm.store.get_blob(quote_sha) is None

        # Original EPISODE event is untouched: same id, same payload, hash still valid
        ep_after = mm.store.get_event(episode_id)
        assert ep_after is not None
        assert ep_after.event_id == original_event_id
        assert ep_after.payload == original_payload_json
        assert "raw_text" not in ep_after.payload
        assert compute_event_id(EventKind.EPISODE, ep_after.payload) == ep_after.event_id

        # Read-time redaction: explain() on a claim from the tombstoned episode
        explanation = mm.explain(claim["claim_id"])
        assert explanation["episode"] is not None
        assert explanation["episode"]["raw_text"] == "[REDACTED BY TOMBSTONE]"
        assert explanation["claim"]["quote"] == "[REDACTED BY TOMBSTONE]"
        assert explanation["fact"] is None

        # No BROKEN_QUOTE review item created for tombstoned episode
        assert not any(item["kind"] == "BROKEN_QUOTE" for item in mm.store.list_review_queue())

        # known_at before tombstone also returns no PII / empty beliefs (blob is gone)
        pre_tomb = mm.recall(
            subject="Server A",
            predicate="owner",
            intent="as_of",
            as_of="2026-06-01T00:00:00Z",
            known_at=ep_before.recorded_at,
            log_recall=False,
        )
        assert pre_tomb["primary_beliefs"] == []
    finally:
        mm.close()


def test_delete_blobs_reference_safe_across_episodes():
    mm = MemoryMesh(":memory:")
    try:
        shared_text = "Server A owner is Ops per shared runbook"
        c1 = mm.remember(
            subject="Server A",
            predicate="owner",
            value="Ops",
            quote="Server A owner is Ops",
            raw_text=shared_text,
            source_id="eng-alice",
            valid_from="2026-01-01T00:00:00Z",
        )
        c2 = mm.remember(
            subject="Server B",
            predicate="owner",
            value="Ops",
            quote="Server A owner is Ops",
            raw_text=shared_text,
            source_id="eng-bob",
            valid_from="2026-01-02T00:00:00Z",
        )
        assert c1["episode_id"] != c2["episode_id"]
        sha = sha256_text(shared_text)
        assert mm.store.get_blob(sha) == shared_text

        # Forgetting c1 must NOT delete the blob still referenced by c2
        mm.forget_episode(c1["episode_id"], reason="forget c1")
        assert mm.store.get_blob(sha) == shared_text
        assert mm.explain(c2["claim_id"])["episode"]["raw_text"] == shared_text

        # Even with shared blob preserved, known_at before tombstone must not surface c1
        r_known = mm.recall(
            subject="Server A",
            predicate="owner",
            intent="as_of",
            as_of="2026-01-02T00:00:00Z",
            known_at="2026-01-01T12:00:00Z",
            log_recall=False,
        )
        assert r_known["primary_beliefs"] == []
        assert r_known["provenance"] == []

        # Forgetting c2 deletes the now-unreferenced blob
        mm.forget_episode(c2["episode_id"], reason="forget c2")
        assert mm.store.get_blob(sha) is None
    finally:
        mm.close()


def test_explain_redacts_only_tombstoned_episodes_and_handles_corroboration():
    mm = MemoryMesh(":memory:")
    try:
        c1 = _make_claim(mm, predicate="owner")
        c2 = _make_claim(mm, subject="db-1", predicate="owner")
        c2_corr = mm.remember(
            subject="db-1",
            predicate="owner",
            value="Ops",
            quote="db-1 owner is Ops",
            raw_text="db-1 owner is Ops confirmed by bob",
            source_id="eng-bob",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="codex-cli@laptop",
            valid_from="2026-01-02T00:00:00Z",
        )
        assert c2_corr["decision"]["outcome"] == "CORROBORATE"

        mm.forget_episode(c1["episode_id"], reason="privacy request")

        ex_tomb = mm.explain(c1["claim_id"])
        assert ex_tomb["episode"]["raw_text"] == "[REDACTED BY TOMBSTONE]"

        ex_live = mm.explain(c2["claim_id"])
        assert ex_live["episode"]["raw_text"] != "[REDACTED BY TOMBSTONE]"
        assert ex_live["fact"] is not None

        ex_corr = mm.explain(c2_corr["claim_id"])
        assert ex_corr["fact"] is None
        assert ex_corr["corroborated_fact"]["fact_id"] == c2["claim_id"]
        assert len(ex_corr["evidence"]) >= 1
    finally:
        mm.close()


def test_brief_logs_recalls_with_agent_id_and_renders_polarity():
    mm = MemoryMesh(":memory:")
    try:
        _make_claim(mm)
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="Server A does not support LegacyPlugin",
            polarity=False,
            valid_from="2026-01-01T00:00:00Z",
        )
        snippet = mm.brief(["Server A"], agent_id="claude-code@laptop")
        assert "Server A.owner = Ops" in snippet
        assert "Server A.supports_plugin != LegacyPlugin" in snippet

        rows = mm.store.conn.execute(
            "SELECT DISTINCT agent_id FROM recall_log"
        ).fetchall()
        agent_ids = {r["agent_id"] for r in rows}
        assert "claude-code@laptop" in agent_ids
        assert "caller" not in agent_ids

        # Default remains "caller" when not specified
        mm.store.conn.execute("DELETE FROM recall_log")
        mm.store.conn.commit()
        mm.brief(["Server A"])
        rows = mm.store.conn.execute(
            "SELECT DISTINCT agent_id FROM recall_log"
        ).fetchall()
        assert {r["agent_id"] for r in rows} == {"caller"}

        # Disputed negated claim (same value, opposite polarity) renders != and [NEGATED]
        mm.remember(
            subject="db-1",
            predicate="read_only",
            value="true",
            quote="db-1 is read_only",
            polarity=True,
            source_id="eng-alice",
            agent_id="claude-code@laptop",
            valid_from="2026-01-01T09:00:00Z",
            valid_from_explicit=False,
        )
        mm.remember(
            subject="db-1",
            predicate="read_only",
            value="true",
            quote="db-1 is not read_only",
            polarity=False,
            source_id="eng-bob",
            agent_id="codex-cli@laptop",
            valid_from="2026-01-01T10:00:00Z",
            valid_from_explicit=False,
        )
        disp_brief = mm.brief(["db-1"])
        assert "[DISPUTED]" in disp_brief
        assert "!=" in disp_brief
        assert "[NEGATED]" in disp_brief
    finally:
        mm.close()


def test_enforce_source_class_and_context_mode_api():
    mm = MemoryMesh(":memory:")
    try:
        # Default enforce_source_class=False allows trust-capped ingestion
        res = mm.remember(
            subject="Server A",
            predicate="owner",
            value="Ops",
            quote="Server A owner is Ops",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="claude-code@laptop",
            valid_from="2026-01-01T00:00:00Z",
        )
        assert res["fact_status"] == "ACTIVE"

        # enforce_source_class=True raises PermissionError for disallowed source_class
        try:
            mm.remember(
                subject="Server A",
                predicate="db_port",
                value="5432",
                quote="port 5432",
                source_class=SourceClass.SYSTEM_OF_RECORD,
                agent_id="claude-code@laptop",
                enforce_source_class=True,
            )
            assert False, "Expected PermissionError"
        except PermissionError:
            pass

        # context_mode exposed on recall, history, list_disputes
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.11",
            quote="3.11 in prod batch",
            context={"env": "prod", "service": "batch"},
            valid_from="2026-01-01T00:00:00Z",
        )
        r_app = mm.recall(subject="Server A", predicate="python_version", context={"env": "prod"}, context_mode="applicable")
        r_flt = mm.recall(subject="Server A", predicate="python_version", context={"env": "prod"}, context_mode="filter")
        assert r_app["primary_beliefs"] == []
        assert [b["value"] for b in r_flt["primary_beliefs"]] == ["3.11"]
        assert mm.history("Server A", context={"env": "prod"}, context_mode="filter")["primary_beliefs"]
        assert "disputes" in mm.list_disputes(context={"env": "prod"}, context_mode="filter")
    finally:
        mm.close()


def test_incremental_replay_matches_full_replay_and_fts5():
    mm = MemoryMesh(":memory:")
    try:
        # Premise + 2-hop cascade + unrelated partition + quarantined + dispute
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.10",
            quote="Server A runs Python 3.10",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            valid_from="2026-01-01T00:00:00Z",
        )
        mm.remember(
            subject="Server A",
            predicate="supports_plugin",
            value="LegacyPlugin",
            quote="LegacyPlugin requires python <= 3.10",
            valid_from="2026-01-02T00:00:00Z",
            depends_on=[{"entity": "Server A", "predicate": "python_version", "op": "<=", "value": "3.10"}],
        )
        mm.remember(
            subject="db-1",
            predicate="db_port",
            value="5432",
            quote="db-1 port is 5432",
            valid_from="2026-01-01T00:00:00Z",
        )
        # Quarantined claim must NOT appear in FTS
        mm.remember(
            subject="Server B",
            predicate="owner",
            value="SecretUntrusted",
            quote="SecretUntrusted owns Server B",
            source_id="web-scraper",
            source_class=SourceClass.EXTERNAL_UNTRUSTED,
            valid_from="2026-01-01T00:00:00Z",
        )

        # FTS finds live claims via alias/value/quote, skips quarantined
        assert len(mm.store.search_fts("LegacyPlugin")) == 1
        assert len(mm.store.search_fts("db-1")) == 1
        assert mm.store.search_fts("SecretUntrusted") == []
        assert mm.store.search_fts("NOT OR foo*bar") == []

        # Update premise -> incremental replay cascades to LegacyPlugin
        mm.remember(
            subject="Server A",
            predicate="python_version",
            value="3.12",
            quote="Server A upgraded to Python 3.12",
            source_id="ci-deploy-bot",
            source_class=SourceClass.SYSTEM_OF_RECORD,
            agent_id="ci-bot@prod",
            event_type=EventType.UPDATE,
            valid_from="2026-02-01T00:00:00Z",
        )
        inc_hash = mm.store.derived_state_hash()

        # Full rebuild must produce the exact same derived_state_hash
        mm.rebuild()
        full_hash = mm.store.derived_state_hash()
        assert inc_hash == full_hash
    finally:
        mm.close()

