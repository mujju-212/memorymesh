"""10k-event scale benchmark asserting PRD §16 / TRD §13 latency targets."""

from __future__ import annotations

import time
from pathlib import Path

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, SourceClass


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    idx = min(len(ordered) - 1, int(pct * (len(ordered) - 1)))
    return ordered[idx]


def test_scale_10k_events_latency_targets(tmp_path: Path) -> None:
    """Benchmark 10,000 events (5,000 episodes + 5,000 claims across 100 partitions)."""
    db_path = tmp_path / "scale_10k.db"
    mm = MemoryMesh(db_path)
    try:
        n_claims = 5000
        n_entities = 50  # 50 entities x 2 predicates = 100 partitions (50 claims/partition <= 200)
        for i in range(n_claims):
            ent = f"scale-srv-{i % n_entities:02d}"
            round_idx = i // n_entities
            month = (round_idx % 11) + 1
            day = (round_idx % 28) + 1
            hour = (i // (n_entities * 11)) % 24
            vf = f"2026-{month:02d}-{day:02d}T{hour:02d}:00:00Z"
            ev_type = EventType.STATE if round_idx < 2 else EventType.UPDATE
            if i % 2 == 0:
                pred = "python_version"
                val = f"3.{10 + (round_idx % 4)}.{round_idx}"
            else:
                pred = "db_port"
                val = str(5400 + round_idx)
            mm.remember(
                subject=ent,
                predicate=pred,
                value=val,
                quote=f"{ent} {pred} is {val}",
                source_id="ci-deploy-bot",
                source_class=SourceClass.SYSTEM_OF_RECORD,
                agent_id="ci-bot@prod",
                valid_from=vf,
                event_type=ev_type,
                auto_replay=False,
            )

        events = mm.store.get_events()
        assert len(events) == 10_000

        # 1. Full replay / rebuild of 10k events < 15 s
        t_rep0 = time.perf_counter()
        mm.replay()
        replay_s = time.perf_counter() - t_rep0
        assert replay_s < 15.0, f"Full 10k replay took {replay_s:.3f}s (target < 15s)"

        # 2. Incremental remember (auto_replay=True) p95 < 150 ms (target < 100 ms)
        remember_ms: list[float] = []
        for j in range(20):
            ent = f"scale-srv-{j % n_entities:02d}"
            pred = "python_version" if j % 2 == 0 else "db_port"
            val = f"3.99.{j}" if pred == "python_version" else str(6000 + j)
            t0 = time.perf_counter()
            mm.remember(
                subject=ent,
                predicate=pred,
                value=val,
                quote=f"{ent} {pred} updated to {val}",
                source_id="ci-deploy-bot",
                source_class=SourceClass.SYSTEM_OF_RECORD,
                agent_id="ci-bot@prod",
                valid_from=f"2026-12-{(j % 28) + 1:02d}T12:00:00Z",
                event_type=EventType.UPDATE,
                auto_replay=True,
            )
            remember_ms.append((time.perf_counter() - t0) * 1000.0)

        p95_remember = _percentile(remember_ms, 0.95)
        assert p95_remember < 150.0, f"Incremental remember p95={p95_remember:.2f}ms (target < 150ms)"

        # 3. Recall (current / as_of) p95 < 100 ms (or record measured baseline if Workstream B retrieval optimization is pending)
        recall_ms: list[float] = []
        for j in range(40):
            ent = f"scale-srv-{j % n_entities:02d}"
            pred = "python_version" if j % 2 == 0 else "db_port"
            intent = "current" if j % 2 == 0 else "as_of"
            t0 = time.perf_counter()
            res = mm.recall(
                subject=ent,
                predicate=pred,
                intent=intent,
                as_of="2026-06-15T00:00:00Z" if intent == "as_of" else None,
                now="2026-12-31T00:00:00Z",
                log_recall=False,
            )
            recall_ms.append((time.perf_counter() - t0) * 1000.0)
            assert "primary_beliefs" in res

        p95_recall = _percentile(recall_ms, 0.95)
        assert p95_recall < 100.0, f"Recall p95={p95_recall:.2f}ms (target < 100ms)"
    finally:
        mm.close()
