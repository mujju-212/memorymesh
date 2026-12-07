"""Bi-temporal history, contradiction resolution, and chat+code cascade tests."""

from __future__ import annotations

import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from memorymesh.capture.extractor import ingest_transcript
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, SourceClass, iso_utc


def _seed_sample_repo(root: Path) -> None:
    (root / "pkg").mkdir(parents=True, exist_ok=True)
    (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "pkg" / "core.py").write_text(
        "class Engine:\n"
        "    def run(self, mode: str) -> str:\n"
        '        """Run primary mode."""\n'
        "        return mode\n\n"
        "def legacy_helper(x: int) -> int:\n"
        '    """Legacy helper slated for removal."""\n'
        "    return x + 1\n",
        encoding="utf-8",
    )
    (root / "pkg" / "old_mod.py").write_text(
        "def deprecated_ep() -> str:\n"
        '    return "v1"\n',
        encoding="utf-8",
    )


def test_codebase_init_refactor_deletion_preserves_bitemporal_history(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _seed_sample_repo(repo)
    db_path = tmp_path / "mem.db"
    mm = MemoryMesh(db_path=db_path)
    try:
        init_rep = mm.init_codebase(repo)
        assert init_rep["files_added"] == 3
        # Auto-registered entities keep review_queue clean of NEW_ENTITY noise
        assert not [r for r in mm.store.list_review_queue() if r["kind"] == "NEW_ENTITY"]

        # Hash before and after deterministic rebuild must match identically
        h1 = mm.store.derived_state_hash()
        mm.rebuild()
        assert mm.store.derived_state_hash() == h1

        time.sleep(0.05)
        t_before = iso_utc(datetime.now(timezone.utc))
        time.sleep(0.05)

        # Chat transcript references pkg/old_mod.py while it is active -> gets depends_on automatically
        tx = tmp_path / "chat.jsonl"
        tx.write_text(
            json.dumps(
                {
                    "role": "user",
                    "source_id": "eng-alice",
                    "source_class": "AUTHORITATIVE_USER",
                    "occurred_at": t_before,
                    "text": "Server A uses Python 3.12 implemented in pkg/old_mod.py.",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        ing_res = ingest_transcript(mm, tx)
        assert ing_res["claims_ingested"] == 1
        tx_claim_id = ing_res["results"][0]["claim_id"]
        assert ing_res["results"][0]["fact_status"] == "ACTIVE"

        # Explicitly attach a chat claim depending on legacy_helper remaining active
        dep_claim = mm.remember(
            subject="api-gateway",
            predicate="timeout_seconds",
            value="30",
            quote="api-gateway timeout is 30s because legacy_helper is active",
            depends_on=[{"entity": "code:symbol:pkg.core.legacy_helper", "predicate": "file_status", "op": "==", "value": "active"}],
            valid_from=t_before,
        )
        assert dep_claim["fact_status"] == "ACTIVE"

        # Now refactor pkg/core.py (modify Engine.run signature, remove legacy_helper) and delete pkg/old_mod.py
        time.sleep(0.05)
        (repo / "pkg" / "core.py").write_text(
            "class Engine:\n"
            "    def run(self, mode: str, retries: int = 3) -> dict:\n"
            '        """Run primary mode with retries."""\n'
            '        return {"mode": mode, "retries": retries}\n',
            encoding="utf-8",
        )
        (repo / "pkg" / "old_mod.py").unlink()

        upd_rep = mm.update_codebase(repo)
        assert upd_rep["files_modified"] == 1
        assert upd_rep["files_deleted"] == 1
        assert upd_rep["retractions_emitted"] >= 1

        # Current belief shows updated signature
        cur_sig = mm.recall(subject="code:symbol:pkg.core.Engine.run", predicate="symbol_signature", intent="current")
        assert cur_sig["primary_beliefs"][0]["value"] == "(self, mode: str, retries: int=...) -> dict"

        # Bi-temporal as_of query at t_before restores original pre-refactor signature!
        past_sig = mm.recall(
            subject="code:symbol:pkg.core.Engine.run",
            predicate="symbol_signature",
            intent="as_of",
            as_of=t_before,
        )
        assert past_sig["primary_beliefs"][0]["value"] == "(self, mode: str) -> str"

        # History timeline contains both HISTORICAL (with valid_to) and ACTIVE versions
        hist = mm.history("code:symbol:pkg.core.Engine.run", "symbol_signature")
        statuses = {h["status"] for h in hist["primary_beliefs"]}
        assert statuses == {"HISTORICAL", "ACTIVE"}
        hist_entry = next(h for h in hist["primary_beliefs"] if h["status"] == "HISTORICAL")
        assert hist_entry["valid_to"] is not None

        # Transcript chat claim referencing deleted pkg/old_mod.py automatically got cascade-invalidated!
        tx_fact = mm.store.get_fact(tx_claim_id)
        assert tx_fact is not None and tx_fact["status"] == "INVALIDATED_BY_CASCADE"

        # Cascade invalidation automatically fires on dependent chat claim when legacy_helper disappears!
        dep_fact = mm.store.get_fact(dep_claim["claim_id"])
        assert dep_fact is not None and dep_fact["status"] == "INVALIDATED_BY_CASCADE"

        # Re-adding deleted old_mod.py later restores active state cleanly without sticking in deleted state
        time.sleep(0.05)
        (repo / "pkg" / "old_mod.py").write_text("def deprecated_ep() -> str:\n    return 'v2'\n", encoding="utf-8")
        re_rep = mm.update_codebase(repo)
        assert re_rep["files_added"] == 1
        restored = mm.recall(subject="code:module:pkg.old_mod", predicate="file_status", intent="current")
        assert restored["primary_beliefs"][0]["value"] == "active"

        # Trust-tier interaction: AUTHORITATIVE_USER (0.80) contradicting VERIFIED_TOOL (0.90) at same time -> DISPUTED
        cur_sha = mm.recall(subject="code:module:pkg.core", predicate="file_sha256", intent="current")["primary_beliefs"][0]
        user_contra = mm.remember(
            subject="code:module:pkg.core",
            predicate="file_language",
            value="rust",
            quote="Actually pkg.core was rewritten in rust",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            valid_from=cur_sha["valid_from"],
            event_type=EventType.STATE,
        )
        assert user_contra["fact_status"] == "DISPUTED"

        # UNVERIFIED_CHAT (0.35) contradicting VERIFIED_TOOL (0.90) -> auto-REJECTED
        anon_contra = mm.remember(
            subject="code:module:pkg.core",
            predicate="file_line_count",
            value="9999",
            quote="Someone in slack said core has 9999 lines",
            source_id="slack-anon",
            source_class=SourceClass.UNVERIFIED_CHAT,
            valid_from=cur_sha["valid_from"],
            event_type=EventType.STATE,
        )
        assert anon_contra["fact_status"] == "REJECTED"

        # Unified brief reflects codebase metrics & dispute alerts alongside memory subjects
        brief_txt = mm.brief(["api-gateway"])
        assert "[CODEBASE]" in brief_txt
        assert "[CODEBASE_DISPUTE]" in brief_txt
    finally:
        mm.close()


def test_git_history_backfill_creates_historical_timeline(tmp_path: Path) -> None:
    repo = tmp_path / "git_repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True, capture_output=True)

    mod = repo / "calc.py"
    mod.write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    subprocess.run(["git", "add", "calc.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "v1"],
        cwd=repo,
        check=True,
        capture_output=True,
        env={**dict(__import__("os").environ), "GIT_AUTHOR_DATE": "2026-01-01T10:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T10:00:00Z"},
    )

    mod.write_text("def add(a: int, b: int, c: int = 0) -> int:\n    return a + b + c\n", encoding="utf-8")
    subprocess.run(["git", "add", "calc.py"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "v2"],
        cwd=repo,
        check=True,
        capture_output=True,
        env={**dict(__import__("os").environ), "GIT_AUTHOR_DATE": "2026-02-01T10:00:00Z", "GIT_COMMITTER_DATE": "2026-02-01T10:00:00Z"},
    )

    mm = MemoryMesh(db_path=tmp_path / "git.db")
    try:
        rep = mm.init_codebase(repo, git_history=2)
        assert rep["commits_replayed"] == 2
        old_res = mm.recall(
            subject="code:symbol:calc.add",
            predicate="symbol_signature",
            intent="as_of",
            as_of="2026-01-15T00:00:00Z",
        )
        assert old_res["primary_beliefs"][0]["value"] == "(a: int, b: int) -> int"
        cur_res = mm.recall(subject="code:symbol:calc.add", predicate="symbol_signature", intent="current")
        assert cur_res["primary_beliefs"][0]["value"] == "(a: int, b: int, c: int=...) -> int"
    finally:
        mm.close()
