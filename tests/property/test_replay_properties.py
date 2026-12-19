"""Hypothesis property tests for shuffle determinism, replay equivalence, and minimal change."""

import random

from hypothesis import given, settings
from hypothesis import strategies as st

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass


@settings(max_examples=20, deadline=None)
@given(
    seed=st.integers(min_value=0, max_value=10_000),
    n_claims=st.integers(min_value=3, max_value=10),
)
def test_shuffle_determinism_and_drop_replay_equivalence(seed: int, n_claims: int):
    rng = random.Random(seed)
    sources = [
        ("ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD, "ci-bot@prod"),
        ("eng-alice", SourceClass.AUTHORITATIVE_USER, "claude-code@laptop"),
        ("slack-anon", SourceClass.UNVERIFIED_CHAT, "claude-code@laptop"),
    ]
    values = ["3.9", "3.10", "3.11", "3.12"]
    envs = ["prod", "staging"]

    mm1 = MemoryMesh(":memory:")
    for i in range(n_claims):
        src_id, src_cls, ag = rng.choice(sources)
        val = rng.choice(values)
        env = rng.choice(envs)
        day = rng.randint(1, 28)
        mm1.remember(
            subject="Server A",
            predicate="python_version",
            value=val,
            quote=f"claim {i}: python {val}",
            source_id=src_id,
            source_class=src_cls,
            agent_id=ag,
            context={"env": env},
            valid_from=f"2026-01-{day:02d}T00:00:00Z",
            recorded_at=f"2026-02-{day:02d}T00:00:00Z",
            auto_replay=False,
        )
    mm1.replay()
    h1 = mm1.store.derived_state_hash()

    # Replay all events in shuffled order on a fresh store (carrying TRD D4 blobs)
    events = mm1.store.get_events()
    rng.shuffle(events)
    mm2 = MemoryMesh(":memory:")
    for ev in events:
        ev_blobs: dict[str, str] = {}
        for key in ("content_sha256", "quote_sha256", "value_sha256", "context_sha256"):
            sha = ev.payload.get(key)
            if sha:
                blob = mm1.store.get_blob(sha)
                if blob is not None:
                    ev_blobs[sha] = blob
        mm2.store.append_event(
            ev.kind,
            ev.payload,
            ev.agent_id,
            recorded_at=ev.recorded_at,
            origin=ev.origin,
            blobs=ev_blobs or None,
            preserve_event_id=ev.event_id,
        )
    mm2.replay()
    h2 = mm2.store.derived_state_hash()
    assert h1 == h2

    # Drop derived tables and rebuild
    mm2.store.clear_derived_tables()
    mm2.replay()
    assert mm2.store.derived_state_hash() == h1

    mm1.close()
    mm2.close()
