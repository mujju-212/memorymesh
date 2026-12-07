"""Property tests for Phase 1 idempotence and canonical hashing."""

from hypothesis import given
from hypothesis import strategies as st

from memorymesh.core.events import EventKind
from memorymesh.core.hashing import compute_event_id
from memorymesh.core.store import MemoryStore


@given(
    raw_text=st.text(min_size=1, max_size=200),
    source_id=st.text(min_size=1, max_size=40),
    t1=st.integers(min_value=1, max_value=1_000_000),
    t2=st.integers(min_value=1, max_value=1_000_000),
)
def test_event_id_independent_of_recorded_at_and_store_idempotent(raw_text: str, source_id: str, t1: int, t2: int):
    p1 = {
        "raw_text": raw_text,
        "agent_id": "claude-code@laptop",
        "source_id": source_id,
        "source_class": "AUTHORITATIVE_USER",
        "role": "USER",
        "occurred_at": "2026-01-01T00:00:00Z",
        "recorded_at": f"2026-01-02T00:00:{t1 % 60:02d}Z",
    }
    p2 = dict(p1)
    p2["recorded_at"] = f"2026-01-03T00:00:{t2 % 60:02d}Z"

    assert compute_event_id(EventKind.EPISODE, p1) == compute_event_id(EventKind.EPISODE, p2)

    store = MemoryStore(":memory:")
    e1, dup1 = store.append_event(EventKind.EPISODE, p1, agent_id="claude-code@laptop", recorded_at=p1["recorded_at"])
    e2, dup2 = store.append_event(EventKind.EPISODE, p2, agent_id="claude-code@laptop", recorded_at=p2["recorded_at"])
    assert dup1 is False
    assert dup2 is True
    assert e1.event_id == e2.event_id
    assert len(store.get_events()) == 1
    store.close()
