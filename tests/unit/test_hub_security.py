"""Security regression tests for the sync hub/client (P0 fixes).

Covers: schema validation of pushed payloads, payload agent_id spoofing,
VERDICT admin gating, tombstone redaction at the wire layer, and
policy-mismatch handling on pull.
"""

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, SourceClass
from memorymesh.core.hashing import compute_event_id, sha256_text
from memorymesh.sync.client import SyncClient
from memorymesh.sync.hub import create_hub_app

AGENT = "claude-code@laptop"
ADMIN = "admin@local"
TOKENS = {AGENT: "tok-claude", ADMIN: "tok-admin"}


def _headers(agent: str, token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "X-Agent-Id": agent}


def _claim_payload(episode_id: str, agent_id: str, **overrides) -> dict:
    payload = {
        "episode_id": episode_id,
        "subject": "Server A",
        "predicate": "owner",
        "value": "Team Alpha",
        "quote": "owner is Team Alpha",
        "valid_from": "2026-06-01T09:00:00Z",
        "agent_id": agent_id,
        "source_id": "eng-alice",
        "source_class": SourceClass.AUTHORITATIVE_USER.value,
    }
    payload.update(overrides)
    return payload


def _push_event(tc: TestClient, kind: EventKind, payload: dict, agent: str, token: str) -> dict:
    ev_id = compute_event_id(kind, payload)
    resp = tc.post(
        "/v1/push",
        json={
            "agent_id": agent,
            "events": [
                {
                    "event_id": ev_id,
                    "kind": kind.value,
                    "payload": payload,
                    "agent_id": agent,
                    "recorded_at": "2026-06-01T09:00:00Z",
                }
            ],
        },
        headers=_headers(agent, token),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_malformed_claim_rejected_and_hub_not_bricked():
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)

    # Valid content hash but missing required Pydantic fields (quote, valid_from).
    bad_payload = _claim_payload("ep-1", AGENT)
    del bad_payload["quote"]
    del bad_payload["valid_from"]
    res = _push_event(tc, EventKind.CLAIM, bad_payload, AGENT, "tok-claude")
    assert res["accepted_ids"] == []
    assert len(res["rejected"]) == 1
    assert res["rejected"][0]["reason"].startswith("invalid_payload:")
    assert hub_mm.store.get_events() == []

    # A subsequent valid push must still be accepted and replayed (hub not bricked).
    node = MemoryMesh(":memory:")
    node.remember(
        subject="Server A",
        predicate="owner",
        value="Team Alpha",
        quote="owner Team Alpha",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id=AGENT,
        valid_from="2026-06-01T09:00:00Z",
    )
    client = SyncClient(node, "http://testserver", AGENT, token="tok-claude", client=tc)
    push_res = client.push()
    assert len(push_res["accepted_ids"]) == 2  # EPISODE + CLAIM
    assert push_res["rejected"] == []
    assert len(hub_mm.store.get_events()) == 2
    assert len(hub_mm.store.list_facts()) == 1  # replay succeeded

    client.close()
    node.close()
    hub_mm.close()


def test_payload_agent_id_spoof_rejected():
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)

    # Envelope says AGENT, but the payload (which replay trusts) claims ADMIN.
    spoofed = _claim_payload("ep-1", ADMIN)
    res = _push_event(tc, EventKind.CLAIM, spoofed, AGENT, "tok-claude")
    assert res["accepted_ids"] == []
    assert res["rejected"] == [{"event_id": compute_event_id(EventKind.CLAIM, spoofed), "reason": "agent_spoof"}]
    assert hub_mm.store.get_events() == []
    hub_mm.close()


def test_verdict_from_non_admin_rejected():
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)

    verdict = {
        "new_claim_id": "claim-new",
        "candidate_claim_id": "claim-cand",
        "relation": "EQUIVALENT",
        "model": "test-model",
        "prompt_version": "v1",
    }
    res = _push_event(tc, EventKind.VERDICT, verdict, AGENT, "tok-claude")
    assert res["accepted_ids"] == []
    assert res["rejected"][0]["reason"] == "admin_required"
    assert hub_mm.store.get_events() == []

    # Admin token is allowed through the VERDICT gate.
    res_admin = _push_event(tc, EventKind.VERDICT, verdict, ADMIN, "tok-admin")
    assert len(res_admin["accepted_ids"]) == 1
    hub_mm.close()


def test_tombstone_redaction_at_wire_and_stored_id_unchanged():
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)

    res = hub_mm.remember(
        subject="Server A",
        predicate="owner",
        value="Team Alpha",
        quote="secret owner quote Team Alpha",
        raw_text="SENSITIVE raw transcript text",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id=ADMIN,
        valid_from="2026-06-01T09:00:00Z",
    )
    episode_id = res["episode_id"]
    claim_id = res["claim_id"]
    stored_before = hub_mm.store.get_event(episode_id)
    assert stored_before is not None and stored_before.event_id == episode_id
    assert "raw_text" not in stored_before.payload
    ep_sha = stored_before.payload["content_sha256"]
    assert hub_mm.store.get_blob(ep_sha) == "SENSITIVE raw transcript text"

    claim_before = hub_mm.store.get_event(claim_id)
    assert claim_before is not None
    assert "quote" not in claim_before.payload
    q_sha = claim_before.payload["quote_sha256"]
    assert hub_mm.store.get_blob(q_sha) == "secret owner quote Team Alpha"

    hub_mm.forget_episode(episode_id, "gdpr-request", redacted_by=ADMIN)

    # Stored event_id is unchanged and Hub blobs are physically deleted (TRD D4).
    stored_after = hub_mm.store.get_event(episode_id)
    assert stored_after is not None and stored_after.event_id == episode_id
    assert "raw_text" not in stored_after.payload
    assert hub_mm.store.get_blob(ep_sha) is None
    assert hub_mm.store.get_blob(q_sha) is None

    # Wire layer carries hashes only (zero plaintext PII) and omits tombstoned blobs.
    wire = tc.get("/v1/pull", params={"since": 0}, headers=_headers(AGENT, "tok-claude")).json()
    kinds = {ev["kind"]: ev for ev in wire["events"]}
    assert kinds["EPISODE"]["payload"]["content_sha256"] == ep_sha
    assert "raw_text" not in kinds["EPISODE"]["payload"]
    assert kinds["CLAIM"]["payload"]["quote_sha256"] == q_sha
    assert "quote" not in kinds["CLAIM"]["payload"]
    assert kinds["TOMBSTONE"]["payload"]["episode_id"] == episode_id
    assert ep_sha not in wire["blobs"]
    assert q_sha not in wire["blobs"]

    # Replica pulling from the hub preserves event_ids and has no tombstoned blobs.
    replica = MemoryMesh(":memory:")
    client = SyncClient(replica, "http://testserver", AGENT, token="tok-claude", client=tc)
    pull_res = client.pull()
    assert pull_res["policy_mismatch"] is False
    assert pull_res["new_events"] == 3
    ep_events = [ev for ev in replica.store.get_events() if ev.kind == EventKind.EPISODE]
    assert len(ep_events) == 1
    assert ep_events[0].event_id == episode_id
    assert ep_events[0].payload["content_sha256"] == ep_sha
    assert "raw_text" not in ep_events[0].payload
    assert replica.store.get_blob(ep_sha) is None

    claim_events = [ev for ev in replica.store.get_events() if ev.kind == EventKind.CLAIM]
    assert len(claim_events) == 1
    assert claim_events[0].event_id == claim_id
    assert claim_events[0].payload["quote_sha256"] == q_sha
    assert "quote" not in claim_events[0].payload
    assert replica.store.get_blob(q_sha) is None
    assert replica.explain(claim_id)["episode"]["raw_text"] == "[REDACTED BY TOMBSTONE]"

    client.close()
    replica.close()
    hub_mm.close()


def test_incremental_tombstone_pull_deletes_replica_blobs():
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)

    res = hub_mm.remember(
        subject="Server A",
        predicate="owner",
        value="Team Alpha",
        quote="secret owner quote Team Alpha",
        raw_text="SENSITIVE raw transcript text",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id=ADMIN,
        valid_from="2026-06-01T09:00:00Z",
    )
    ep_id = res["episode_id"]
    ep_sha = hub_mm.store.get_event(ep_id).payload["content_sha256"]
    q_sha = hub_mm.store.get_event(res["claim_id"]).payload["quote_sha256"]

    replica = MemoryMesh(":memory:")
    client = SyncClient(replica, "http://testserver", AGENT, token="tok-claude", client=tc)
    first_pull = client.pull()
    assert first_pull["new_events"] == 2
    assert replica.store.get_blob(ep_sha) == "SENSITIVE raw transcript text"
    assert replica.store.get_blob(q_sha) == "secret owner quote Team Alpha"

    # Admin tombstones on hub; replica pulls incrementally and deletes local blobs.
    hub_mm.forget_episode(ep_id, "gdpr-request", redacted_by=ADMIN)
    second_pull = client.pull()
    assert second_pull["new_events"] == 1
    assert replica.store.get_blob(ep_sha) is None
    assert replica.store.get_blob(q_sha) is None
    assert replica.recall(subject="Server A", predicate="owner")["primary_beliefs"] == []

    client.close()
    replica.close()
    hub_mm.close()


def test_push_rejects_non_dict_payload_bad_recorded_at_and_bad_blobs():
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)

    # Non-dict payload -> rejected cleanly (no TypeError / HTTP 500)
    resp1 = tc.post(
        "/v1/push",
        json={
            "agent_id": AGENT,
            "events": [
                {
                    "event_id": "ev-bad-payload",
                    "kind": "CLAIM",
                    "payload": ["not", "a", "dict"],
                    "agent_id": AGENT,
                    "recorded_at": "2026-06-01T09:00:00Z",
                }
            ],
        },
        headers=_headers(AGENT, "tok-claude"),
    )
    assert resp1.status_code == 200
    assert resp1.json()["rejected"][0]["reason"] == "malformed:payload_not_dict"

    # Invalid recorded_at (None and invalid ISO) -> rejected cleanly
    valid_ep = {
        "raw_text": "Server A runs Python 3.12",
        "agent_id": AGENT,
        "source_id": "eng-alice",
        "source_class": SourceClass.AUTHORITATIVE_USER.value,
        "role": "USER",
        "occurred_at": "2026-06-01T09:00:00Z",
    }
    ep_id = compute_event_id(EventKind.EPISODE, valid_ep)
    for bad_rec in (None, "not-an-iso-date"):
        resp2 = tc.post(
            "/v1/push",
            json={
                "agent_id": AGENT,
                "events": [
                    {
                        "event_id": ep_id,
                        "kind": "EPISODE",
                        "payload": valid_ep,
                        "agent_id": AGENT,
                        "recorded_at": bad_rec,
                    }
                ],
            },
            headers=_headers(AGENT, "tok-claude"),
        )
        assert resp2.status_code == 200
        assert resp2.json()["rejected"][0]["reason"].startswith("malformed:invalid_recorded_at")

    # Bad blob hash -> rejected cleanly
    hashed_ep = {
        "content_sha256": sha256_text("Server A runs Python 3.12"),
        "agent_id": AGENT,
        "source_id": "eng-alice",
        "source_class": SourceClass.AUTHORITATIVE_USER.value,
        "role": "USER",
        "occurred_at": "2026-06-01T09:00:00Z",
    }
    hashed_ep_id = compute_event_id(EventKind.EPISODE, hashed_ep)
    resp3 = tc.post(
        "/v1/push",
        json={
            "agent_id": AGENT,
            "events": [
                {
                    "event_id": hashed_ep_id,
                    "kind": "EPISODE",
                    "payload": hashed_ep,
                    "agent_id": AGENT,
                    "recorded_at": "2026-06-01T09:00:00Z",
                    "blobs": {hashed_ep["content_sha256"]: "tampered text"},
                }
            ],
        },
        headers=_headers(AGENT, "tok-claude"),
    )
    assert resp3.status_code == 200
    assert resp3.json()["rejected"][0]["reason"] == "blob_hash_mismatch"
    assert hub_mm.store.get_events() == []
    hub_mm.close()


def test_push_replay_failure_returns_500(monkeypatch):
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app, raise_server_exceptions=False)

    def boom():
        raise RuntimeError("replay exploded")

    monkeypatch.setattr(hub_mm, "replay", boom)
    ep_payload = {
        "raw_text": "Server A runs Python 3.12",
        "agent_id": AGENT,
        "source_id": "eng-alice",
        "source_class": SourceClass.AUTHORITATIVE_USER.value,
        "role": "USER",
        "occurred_at": "2026-06-01T09:00:00Z",
    }
    resp = tc.post(
        "/v1/push",
        json={
            "agent_id": AGENT,
            "events": [
                {
                    "event_id": compute_event_id(EventKind.EPISODE, ep_payload),
                    "kind": "EPISODE",
                    "payload": ep_payload,
                    "agent_id": AGENT,
                    "recorded_at": "2026-06-01T09:00:00Z",
                }
            ],
        },
        headers=_headers(AGENT, "tok-claude"),
    )
    assert resp.status_code == 500
    # Replay failure must roll back the batch so no partial events/blobs remain
    assert hub_mm.store.get_events() == []
    assert hub_mm.store.conn.execute("SELECT COUNT(*) FROM blobs").fetchone()[0] == 0
    hub_mm.close()


def test_auth_and_trust_ceiling_bypass_blocked():
    # 1. Even with insecure_dev (no agent_tokens), ev_agent != authed_agent is rejected.
    app_notok, hub_notok = create_hub_app(":memory:", agent_tokens=None, insecure_dev=True)
    tc_notok = TestClient(app_notok)
    ep_admin = {
        "raw_text": "Server A runs Python 3.12",
        "agent_id": ADMIN,
        "source_id": "eng-alice",
        "source_class": SourceClass.SYSTEM_OF_RECORD.value,
        "role": "TOOL_OUTPUT",
        "occurred_at": "2026-06-01T09:00:00Z",
    }
    resp_notok = tc_notok.post(
        "/v1/push",
        json={
            "agent_id": AGENT,
            "events": [
                {
                    "event_id": compute_event_id(EventKind.EPISODE, ep_admin),
                    "kind": "EPISODE",
                    "payload": ep_admin,
                    "agent_id": ADMIN,
                    "recorded_at": "2026-06-01T09:00:00Z",
                }
            ],
        },
        headers={"X-Agent-Id": AGENT},
    )
    assert resp_notok.status_code == 200
    assert resp_notok.json()["rejected"][0]["reason"] == "agent_spoof"
    hub_notok.close()

    # 2. With tokens: CLAIM omitting agent_id cannot inherit admin@local from episode,
    #    and low-trust agent cannot assert SYSTEM_OF_RECORD directly or via episode.
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)
    admin_res = hub_mm.remember(
        subject="Server A",
        predicate="owner",
        value="Team Alpha",
        quote="owner is Team Alpha",
        source_id="ci-deploy-bot",
        source_class=SourceClass.SYSTEM_OF_RECORD,
        agent_id=ADMIN,
        valid_from="2026-06-01T09:00:00Z",
    )
    admin_ep_id = admin_res["episode_id"]

    # Claim omits agent_id -> inherits admin_ep_id's agent_id -> rejected as agent_spoof
    claim_omit_agent = {
        "episode_id": admin_ep_id,
        "subject": "Server A",
        "predicate": "owner",
        "value": "Team Alpha",
        "quote": "owner is Team Alpha",
        "valid_from": "2026-06-01T09:00:00Z",
        "source_class": SourceClass.AUTHORITATIVE_USER.value,
    }
    r1 = _push_event(tc, EventKind.CLAIM, claim_omit_agent, AGENT, "tok-claude")
    assert r1["rejected"][0]["reason"] == "agent_spoof"

    # Claim asserts SYSTEM_OF_RECORD as claude-code@laptop -> rejected as source_class_not_allowed
    claim_sor = _claim_payload(admin_ep_id, AGENT, source_class=SourceClass.SYSTEM_OF_RECORD.value)
    r2 = _push_event(tc, EventKind.CLAIM, claim_sor, AGENT, "tok-claude")
    assert r2["rejected"][0]["reason"] == "source_class_not_allowed"

    # Claim omits source_class and references ADMIN's SYSTEM_OF_RECORD episode -> rejected
    claim_omit_sc = {
        "episode_id": admin_ep_id,
        "subject": "Server A",
        "predicate": "owner",
        "value": "Team Alpha",
        "quote": "owner is Team Alpha",
        "valid_from": "2026-06-01T09:00:00Z",
        "agent_id": AGENT,
    }
    r3 = _push_event(tc, EventKind.CLAIM, claim_omit_sc, AGENT, "tok-claude")
    assert r3["rejected"][0]["reason"] == "source_class_not_allowed"

    # RESOLUTION / RETRACTION / TOMBSTONE: non-admin rejected, admin with spoofed inner actor rejected
    res_payload = {
        "winner_claim_id": admin_res["claim_id"],
        "loser_claim_ids": [],
        "reason": "test",
        "resolver": AGENT,
        "resolved_at": "2026-06-01T10:00:00Z",
    }
    assert _push_event(tc, EventKind.RESOLUTION, res_payload, AGENT, "tok-claude")["rejected"][0]["reason"] == "admin_required"
    assert _push_event(tc, EventKind.RESOLUTION, res_payload, ADMIN, "tok-admin")["rejected"][0]["reason"] == "agent_spoof"

    ret_payload = {
        "target_kind": "EPISODE",
        "target_id": admin_ep_id,
        "reason": "test",
        "retracted_by": AGENT,
        "retracted_at": "2026-06-01T10:00:00Z",
    }
    assert _push_event(tc, EventKind.RETRACTION, ret_payload, AGENT, "tok-claude")["rejected"][0]["reason"] == "admin_required"
    assert _push_event(tc, EventKind.RETRACTION, ret_payload, ADMIN, "tok-admin")["rejected"][0]["reason"] == "agent_spoof"

    tomb_payload = {
        "episode_id": admin_ep_id,
        "reason": "test",
        "redacted_by": AGENT,
        "redacted_at": "2026-06-01T10:00:00Z",
    }
    assert _push_event(tc, EventKind.TOMBSTONE, tomb_payload, AGENT, "tok-claude")["rejected"][0]["reason"] == "admin_required"
    assert _push_event(tc, EventKind.TOMBSTONE, tomb_payload, ADMIN, "tok-admin")["rejected"][0]["reason"] == "agent_spoof"

    hub_mm.close()


def test_policy_mismatch_pull_appends_nothing(tmp_path):
    app, hub_mm = create_hub_app(":memory:", agent_tokens=TOKENS)
    tc = TestClient(app)
    hub_mm.remember(
        subject="Server A",
        predicate="owner",
        value="Team Alpha",
        quote="owner Team Alpha",
        source_id="eng-alice",
        source_class=SourceClass.AUTHORITATIVE_USER,
        agent_id=ADMIN,
        valid_from="2026-06-01T09:00:00Z",
    )

    # Build a replica whose policy bundle hashes to a different policy_version.
    repo_root = Path(__file__).resolve().parents[2]
    src_cfg = repo_root / "memorymesh" / "config"
    if not src_cfg.is_dir():
        src_cfg = repo_root / "config"
    alt_cfg = tmp_path / "config"
    alt_cfg.mkdir()
    for f in src_cfg.glob("*.yaml"):
        shutil.copy(f, alt_cfg / f.name)
    trust_file = alt_cfg / "trust.yaml"
    trust_file.write_text(
        trust_file.read_text(encoding="utf-8").replace("tau: 0.15", "tau: 0.16"),
        encoding="utf-8",
    )

    replica = MemoryMesh(":memory:", config_dir=str(alt_cfg))
    assert replica.cfg.policy_version != hub_mm.cfg.policy_version

    client = SyncClient(replica, "http://testserver", AGENT, token="tok-claude", client=tc)
    pull_res = client.pull()
    assert pull_res["policy_mismatch"] is True
    assert pull_res["pulled_total"] == 0
    assert pull_res["new_events"] == 0
    assert pull_res["policy_version"] == hub_mm.cfg.policy_version
    # Nothing appended, nothing replayed, cursor untouched.
    assert replica.store.get_events() == []
    assert client._last_pulled_seq() == 0

    client.close()
    replica.close()
    hub_mm.close()
