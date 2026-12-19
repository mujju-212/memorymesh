"""Track 1 P8 tests: unified TTL expiry, FTS active-first filtering, backdated claims,
atomic replay recovery, GDPR scrub warnings, lazy multihop quotes + bounded BFS,
and batched VectorIndex sync / no read-path rebuild.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from memorymesh.context.builder import build_context
from memorymesh.context.summary import render_summary_markdown
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventEnvelope, EventKind, FactStatus, SourceClass
from memorymesh.core.graph_analytics import _fact_visible_at
from memorymesh.core.multihop import _fact_valid_at, traverse_memory_graph
from memorymesh.core.policy import temporal_relation
from memorymesh.core.retrieval import is_fact_expired
from memorymesh.search.hybrid import VectorIndex


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class TestUnifiedTTLExpiry:
    def test_recall_disputes_excludes_expired(self) -> None:
        mm = MemoryMesh(":memory:")
        now = datetime.now(timezone.utc)
        past_exp = _iso(now - timedelta(hours=2))
        future_exp = _iso(now + timedelta(days=2))

        # Expired disputed pair
        mm.remember(
            subject="proj:alpha",
            predicate="primary_db",
            value="postgres",
            quote="alpha uses postgres",
            source_id="src-a",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="dev@local",
            valid_from=now - timedelta(days=5),
            context={"expires_at": past_exp},
        )
        mm.remember(
            subject="proj:alpha",
            predicate="primary_db",
            value="mysql",
            quote="alpha uses mysql",
            source_id="src-b",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="dev@local",
            valid_from=now - timedelta(days=5),
            context={"expires_at": past_exp},
        )

        # Active (non-expired) disputed pair
        mm.remember(
            subject="proj:beta",
            predicate="primary_db",
            value="redis",
            quote="beta uses redis",
            source_id="src-c",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="dev@local",
            valid_from=now - timedelta(days=1),
            context={"expires_at": future_exp},
        )
        mm.remember(
            subject="proj:beta",
            predicate="primary_db",
            value="memcached",
            quote="beta uses memcached",
            source_id="src-d",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="dev@local",
            valid_from=now - timedelta(days=1),
            context={"expires_at": future_exp},
        )

        res = mm.recall(intent="disputes", now=now)
        disputed = res.get("disputes", [])
        entities = {c["entity"] for group in disputed for c in group.get("claims", [])}
        assert "proj:alpha" not in entities
        assert "proj:beta" in entities

    def test_summary_excludes_expired_active_and_disputed(self) -> None:
        mm = MemoryMesh(":memory:")
        now = datetime.now(timezone.utc)
        past_exp = _iso(now - timedelta(hours=1))
        future_exp = _iso(now + timedelta(days=1))

        # Expired ACTIVE
        mm.remember(
            subject="project:p1",
            predicate="old_rule",
            value="expired_val",
            quote="old rule expired_val",
            source_id="src-1",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="user@local",
            valid_from=now - timedelta(days=3),
            context={"expires_at": past_exp},
        )
        # Live ACTIVE
        mm.remember(
            subject="project:p1",
            predicate="live_rule",
            value="live_val",
            quote="live rule live_val",
            source_id="src-1",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="user@local",
            valid_from=now - timedelta(days=1),
            context={"expires_at": future_exp},
        )
        # Expired DISPUTED pair
        mm.remember(
            subject="project:p1",
            predicate="expired_dispute",
            value="opt_a",
            quote="expired dispute opt_a",
            source_id="src-a",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="dev@local",
            valid_from=now - timedelta(days=3),
            context={"expires_at": past_exp},
        )
        mm.remember(
            subject="project:p1",
            predicate="expired_dispute",
            value="opt_b",
            quote="expired dispute opt_b",
            source_id="src-b",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="dev@local",
            valid_from=now - timedelta(days=3),
            context={"expires_at": past_exp},
        )

        md = render_summary_markdown(mm, project_id="p1")
        assert "expired_val" not in md
        assert "expired_dispute" not in md
        assert "opt_a" not in md
        assert "opt_b" not in md
        assert "live_val" in md

    def test_verify_draft_and_detect_semantic_contradictions_exclude_expired(self) -> None:
        mm = MemoryMesh(":memory:")
        now = datetime.now(timezone.utc)
        past_exp = _iso(now - timedelta(hours=3))

        mm.remember(
            subject="project:p1",
            predicate="database",
            value="PostgreSQL",
            quote="We use PostgreSQL for p1.",
            source_id="src-1",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="user@local",
            valid_from=now - timedelta(days=10),
            context={"expires_at": past_exp},
        )

        # verify_draft should not treat expired ACTIVE fact as an active contradiction
        v_res = mm.verify_draft("project:p1 uses MySQL as its database.", subject="project:p1")
        assert v_res.get("contradictions", []) == []

        # detect_semantic_contradictions should ignore expired facts
        c_res = mm.detect_semantic_contradictions(subject="project:p1")
        assert c_res == []

    def test_multihop_and_graph_analytics_exclude_expired_when_as_of_none(self) -> None:
        now = datetime.now(timezone.utc)
        past_exp = _iso(now - timedelta(hours=2))
        expired_fact = {
            "fact_id": "f1",
            "entity_id": "alice",
            "predicate": "works_on",
            "value": "apollo",
            "status": "ACTIVE",
            "valid_from": _iso(now - timedelta(days=5)),
            "valid_to": None,
            "context": {"expires_at": past_exp},
        }
        live_fact = {
            "fact_id": "f2",
            "entity_id": "apollo",
            "predicate": "framework",
            "value": "FastAPI",
            "status": "ACTIVE",
            "valid_from": _iso(now - timedelta(days=5)),
            "valid_to": None,
            "context": {},
        }
        assert is_fact_expired(expired_fact, now) is True
        assert _fact_valid_at(expired_fact, as_of=None) is False
        assert _fact_valid_at(live_fact, as_of=None) is True
        # Historical as_of query still sees the fact within its valid_from..valid_to
        assert _fact_valid_at(expired_fact, as_of=now) is True

        paths = traverse_memory_graph([expired_fact, live_fact], "alice", max_hops=3)
        assert paths == []

        vis_now, _ = _fact_visible_at(expired_fact, as_of_dt=None, include_historical=False)
        assert vis_now is False
        vis_live, _ = _fact_visible_at(live_fact, as_of_dt=None, include_historical=False)
        assert vis_live is True
        vis_as_of, _ = _fact_visible_at(expired_fact, as_of_dt=now, include_historical=False)
        assert vis_as_of is True


class TestFTSActiveFirst:
    def test_active_fact_not_crowded_out_by_260_historical_rows(self) -> None:
        mm = MemoryMesh(":memory:")
        base = datetime(2025, 1, 1, tzinfo=timezone.utc)
        # Insert 260 sequential updates so 260 HISTORICAL rows share keyword 'chromekeyword'
        for i in range(261):
            t = base + timedelta(days=i)
            mm.remember(
                subject="svc:search",
                predicate="config_note",
                value=f"chromekeyword_v{i}",
                quote=f"chromekeyword value version {i}",
                source_id="src-1",
                source_class=SourceClass.AUTHORITATIVE_USER,
                agent_id="user@local",
                valid_from=t,
                valid_from_explicit=True,
            )

        res = mm.recall(query="chromekeyword", intent="current", now=base + timedelta(days=300))
        primary = res.get("primary_beliefs", [])
        assert len(primary) == 1
        assert primary[0]["value"] == "chromekeyword_v260"
        assert primary[0]["status"] == FactStatus.ACTIVE.value


class TestBackdatedClaims:
    def test_temporal_relation_classifies_backdated(self) -> None:
        old_vf = datetime(2026, 6, 1, tzinfo=timezone.utc)
        new_vf = datetime(2026, 5, 1, tzinfo=timezone.utc)
        assert temporal_relation(new_vf, True, old_vf, False, epsilon_hours=24.0) == "BACKDATED"

        within_eps = old_vf - timedelta(hours=1)
        assert temporal_relation(within_eps, True, old_vf, False, epsilon_hours=24.0) == "SAME"

    def test_backdated_claim_stored_as_historical_preserving_newer_active(self) -> None:
        mm = MemoryMesh(":memory:")
        t_new = datetime(2026, 6, 1, tzinfo=timezone.utc)
        t_old = datetime(2026, 3, 1, tzinfo=timezone.utc)

        res_new = mm.remember(
            subject="svc:api",
            predicate="runtime",
            value="Python 3.12",
            quote="We upgraded to Python 3.12 in June.",
            source_id="src-1",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="user@local",
            valid_from=t_new,
            valid_from_explicit=True,
        )
        res_old = mm.remember(
            subject="svc:api",
            predicate="runtime",
            value="Python 3.10",
            quote="Back in March we ran Python 3.10.",
            source_id="src-2",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="user@local",
            valid_from=t_old,
            valid_from_explicit=True,
        )

        facts = {f["fact_id"]: f for f in mm.store.list_facts()}
        newer = facts[res_new["claim_id"]]
        older = facts[res_old["claim_id"]]

        assert newer["status"] == FactStatus.ACTIVE.value
        assert newer["value"] == "Python 3.12"
        assert older["status"] == FactStatus.HISTORICAL.value
        assert older["valid_to"] == newer["valid_from"]


class TestReplayRecoveryAndScrub:
    def test_scrub_wal_and_vacuum_returns_bool_and_logs_warning(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        db = tmp_path / "scrub.db"
        mm = MemoryMesh(db)
        assert mm.store.scrub_wal_and_vacuum() is True

        with patch.object(mm.store, "conn") as mock_conn:
            mock_conn.in_transaction = False
            mock_conn.execute.side_effect = RuntimeError("disk full")
            with caplog.at_level(logging.WARNING):
                ok = mm.store.scrub_wal_and_vacuum()
        assert ok is False
        assert any("scrub_wal_and_vacuum failed" in rec.message for rec in caplog.records)

    def test_engine_falls_back_to_replay_store_on_incremental_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        mm = MemoryMesh(":memory:")
        r = mm.remember(
            subject="svc:auth",
            predicate="owner",
            value="team-a",
            quote="auth owned by team-a",
            source_id="src-1",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="admin@local",
        )
        cid = r["claim_id"]
        with patch("memorymesh.core.engine.replay_incremental", side_effect=RuntimeError("boom")):
            with patch("memorymesh.core.engine.replay_store") as mock_full:
                with caplog.at_level(logging.WARNING):
                    mm.retract_claim(cid, reason="test fallback", retracted_by="admin@local")
                assert mock_full.called
        assert any("replay_incremental failed" in rec.message for rec in caplog.records)


class TestMultihopLazyQuotesAndBounds:
    def test_lazy_quote_resolution_only_for_returned_paths(self) -> None:
        facts = [
            {"fact_id": "f1", "entity_id": "alice", "predicate": "works_on", "value": "proj_x", "status": "ACTIVE"},
            {"fact_id": "f2", "entity_id": "proj_x", "predicate": "uses", "value": "FastAPI", "status": "ACTIVE"},
            # Unrelated facts that must NOT trigger resolve_quote
            *[
                {
                    "fact_id": f"noise_{i}",
                    "entity_id": f"other_{i}",
                    "predicate": "note",
                    "value": f"val_{i}",
                    "status": "ACTIVE",
                }
                for i in range(30)
            ],
        ]
        called_ids: list[str] = []

        def resolver(fact: dict) -> str:
            called_ids.append(fact["fact_id"])
            return f"quote:{fact['fact_id']}"

        paths = traverse_memory_graph(facts, "alice", max_hops=3, resolve_quote=resolver)
        assert len(paths) == 1
        assert set(called_ids) == {"f1", "f2"}
        assert paths[0]["path"][0]["quote"] == "quote:f1"
        assert paths[0]["path"][1]["quote"] == "quote:f2"

    def test_bfs_bounds_prevent_blowup_on_dense_hub(self) -> None:
        # Build a dense graph with high branching factor (40 hubs each pointing to 40 hubs)
        facts = []
        idx = 0
        for i in range(30):
            for j in range(30):
                if i != j:
                    idx += 1
                    facts.append(
                        {
                            "fact_id": f"e{idx}",
                            "entity_id": f"node_{i}",
                            "predicate": "links",
                            "value": f"node_{j}",
                            "status": "ACTIVE",
                        }
                    )
        paths = traverse_memory_graph(facts, "node_0", max_hops=4)
        assert len(paths) <= 20


class TestHybridBatchedAndNoReadRebuild:
    def test_sync_from_facts_uses_batched_lookups(self, tmp_path: Path) -> None:
        db = tmp_path / "vec.db"
        vi = VectorIndex(db)
        facts = [
            {"fact_id": f"f{i}", "entity_id": "proj:a", "predicate": "note", "value": f"v{i}", "status": "ACTIVE"}
            for i in range(5)
        ]
        now = datetime.now(timezone.utc)
        fake_store = MagicMock()
        fake_store.get_events_by_ids.return_value = {
            f"f{i}": EventEnvelope(
                event_id=f"f{i}",
                kind=EventKind.CLAIM,
                payload={"quote_sha256": f"h{i}", "source_id": f"s{i}"},
                agent_id="a@local",
                recorded_at=now,
                seq=i,
                origin="local",
            )
            for i in range(5)
        }
        fake_store.get_blobs_by_hashes.return_value = {f"h{i}": f"quote text {i}" for i in range(5)}

        stats = vi.sync_from_facts(facts, store=fake_store)
        assert stats["embedded"] == 5
        fake_store.get_events_by_ids.assert_called_once()
        fake_store.get_blobs_by_hashes.assert_called_once()
        fake_store.get_event.assert_not_called()
        fake_store.get_blob.assert_not_called()

    def test_context_builder_does_not_rebuild_vectors_on_read(self, tmp_path: Path) -> None:
        import subprocess
        from memorymesh.locate import locate
        from memorymesh.scan.init import InitOptions, init_project

        repo = tmp_path / "demo_repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
        rep = init_project(InitOptions(path=repo, git_history=0))
        mm = MemoryMesh(rep.db_path)
        try:
            mm.remember(
                subject=f"project:{rep.project_id}",
                predicate="framework",
                value="FastAPI",
                quote="demo uses FastAPI",
                source_id="src-1",
                source_class=SourceClass.AUTHORITATIVE_USER,
                agent_id="user@local",
            )
        finally:
            mm.close()

        loc = locate(repo)
        with patch("memorymesh.search.hybrid.VectorIndex.sync_from_facts") as mock_sync:
            pack = build_context(loc, query="FastAPI")
            mock_sync.assert_not_called()
        assert pack is not None
        assert "FastAPI" in pack.text
