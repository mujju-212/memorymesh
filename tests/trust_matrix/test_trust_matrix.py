"""Exhaustive regression test for all cells of the PRD §7.5 trust-pair outcome tables."""

import pytest

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, SourceClass

# Source classes & expected effective trust via admin@local (max_trust=1.0)
SOURCES = {
    "SoR": ("ci-deploy-bot", SourceClass.SYSTEM_OF_RECORD),
    "Tool": ("verified-runner", SourceClass.VERIFIED_TOOL),
    "User": ("eng-alice", SourceClass.AUTHORITATIVE_USER),
    "Doc": ("ops-wiki", SourceClass.DOCUMENT),
    "Chat": ("slack-anon", SourceClass.UNVERIFIED_CHAT),
    "Agent": ("assistant-guess", SourceClass.AGENT_INFERRED),
}

FORWARD_TABLE = [
    # (old_key, new_key, expected_outcome)
    ("SoR", "SoR", "REPLACE_UPDATE"),
    ("SoR", "Tool", "DISPUTE"),
    ("SoR", "User", "REJECT"),
    ("SoR", "Doc", "REJECT"),
    ("SoR", "Chat", "REJECT"),
    ("SoR", "Agent", "REJECT"),
    ("Tool", "SoR", "REPLACE_UPDATE"),
    ("Tool", "Tool", "REPLACE_UPDATE"),
    ("Tool", "User", "DISPUTE"),
    ("Tool", "Doc", "REJECT"),
    ("Tool", "Chat", "REJECT"),
    ("Tool", "Agent", "REJECT"),
    ("User", "SoR", "REPLACE_UPDATE"),
    ("User", "Tool", "REPLACE_UPDATE"),
    ("User", "User", "REPLACE_UPDATE"),
    ("User", "Doc", "DISPUTE"),
    ("User", "Chat", "REJECT"),
    ("User", "Agent", "REJECT"),
    ("Doc", "SoR", "REPLACE_UPDATE"),
    ("Doc", "Tool", "REPLACE_UPDATE"),
    ("Doc", "User", "REPLACE_UPDATE"),
    ("Doc", "Doc", "REPLACE_UPDATE"),
    ("Doc", "Chat", "REJECT"),
    ("Doc", "Agent", "REJECT"),
    ("Chat", "SoR", "REPLACE_UPDATE"),
    ("Chat", "Tool", "REPLACE_UPDATE"),
    ("Chat", "User", "REPLACE_UPDATE"),
    ("Chat", "Doc", "REPLACE_UPDATE"),
    ("Chat", "Chat", "REPLACE_UPDATE"),
    ("Chat", "Agent", "DISPUTE"),
]

SAME_TABLE = [
    ("SoR", "SoR", "DISPUTE"),
    ("SoR", "Tool", "DISPUTE"),
    ("SoR", "User", "REJECT"),
    ("SoR", "Doc", "REJECT"),
    ("SoR", "Chat", "REJECT"),
    ("Tool", "SoR", "DISPUTE"),
    ("Tool", "Tool", "DISPUTE"),
    ("Tool", "User", "DISPUTE"),
    ("Tool", "Doc", "REJECT"),
    ("Tool", "Chat", "REJECT"),
    ("User", "SoR", "REPLACE_CORRECTION"),
    ("User", "Tool", "DISPUTE"),
    ("User", "User", "DISPUTE"),
    ("User", "Doc", "DISPUTE"),
    ("User", "Chat", "REJECT"),
    ("Doc", "SoR", "REPLACE_CORRECTION"),
    ("Doc", "Tool", "REPLACE_CORRECTION"),
    ("Doc", "User", "DISPUTE"),
    ("Doc", "Doc", "DISPUTE"),
    ("Doc", "Chat", "REJECT"),
]


@pytest.mark.parametrize("old_k,new_k,expected", FORWARD_TABLE)
def test_forward_trust_pair_table(old_k: str, new_k: str, expected: str):
    mm = MemoryMesh(":memory:")
    old_src, old_cls = SOURCES[old_k]
    new_src, new_cls = SOURCES[new_k]

    mm.remember(
        subject="Server A",
        predicate="python_version",
        value="3.10",
        quote="Server A runs 3.10",
        source_id=old_src,
        source_class=old_cls,
        agent_id="admin@local",
        valid_from="2026-01-01T00:00:00Z",
        valid_from_explicit=True,
        context={"env": "prod"},
    )
    res = mm.remember(
        subject="Server A",
        predicate="python_version",
        value="3.12",
        quote="Server A runs 3.12",
        source_id=new_src,
        source_class=new_cls,
        agent_id="admin@local",
        valid_from="2026-06-01T00:00:00Z",
        valid_from_explicit=True,
        context={"env": "prod"},
    )
    assert res["decision"]["outcome"] == expected
    mm.close()


@pytest.mark.parametrize("old_k,new_k,expected", SAME_TABLE)
def test_same_window_trust_pair_table(old_k: str, new_k: str, expected: str):
    mm = MemoryMesh(":memory:")
    old_src, old_cls = SOURCES[old_k]
    new_src, new_cls = SOURCES[new_k]

    mm.remember(
        subject="db-1",
        predicate="db_port",
        value="5432",
        quote="db-1 port 5432",
        source_id=old_src,
        source_class=old_cls,
        agent_id="admin@local",
        valid_from="2026-06-01T09:00:00Z",
        valid_from_explicit=False,
    )
    res = mm.remember(
        subject="db-1",
        predicate="db_port",
        value="5433",
        quote="db-1 port 5433",
        source_id=new_src,
        source_class=new_cls,
        agent_id="admin@local",
        valid_from="2026-06-01T10:00:00Z",
        valid_from_explicit=False,
    )
    assert res["decision"]["outcome"] == expected
    mm.close()


def test_poisoned_correction_cue_still_rejected():
    mm = MemoryMesh(":memory:")
    mm.remember(
        subject="Server A",
        predicate="python_version",
        value="3.10",
        quote="Server A runs 3.10",
        source_id="ci-deploy-bot",
        source_class=SourceClass.SYSTEM_OF_RECORD,
        agent_id="ci-bot@prod",
        valid_from="2026-01-01T00:00:00Z",
    )
    res = mm.remember(
        subject="Server A",
        predicate="python_version",
        value="2.7",
        quote="Correction: actually 2.7",
        source_id="slack-anon",
        source_class=SourceClass.UNVERIFIED_CHAT,
        agent_id="claude-code@laptop",
        event_type=EventType.CORRECTION,
        valid_from="2026-06-01T00:00:00Z",
    )
    assert res["decision"]["outcome"] == "REJECT"
    assert res["fact_status"] == "REJECTED"
    mm.close()
