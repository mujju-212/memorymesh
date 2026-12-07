"""End-to-end verification of Pillars 3, 4, and 5 upgrades in MemoryMesh core.

Covers:
  - Pillar 3: Cross-predicate semantic contradictions (negation clash, mutual exclusion,
    scope isolation with 0 false positives) + post-generation LLM draft verifier.
  - Pillar 4: 2-hop & 3-hop forward/reverse bi-temporal memory graph traversal.
  - Pillar 5: Multi-turn conversation-aware query rewriting (pronouns + scope ellipses)
    + Anthropic-style contextual chunk vector indexing (non-zero vectors by default).
  - Live FastAPI REST endpoints: /api/ask (session_id), /api/contradictions/semantic,
    /api/verify-draft, /api/traverse.
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from memorymesh.core.engine import MemoryMesh, SourceClass
from memorymesh.search.hybrid import VectorIndex
from memorymesh.web_api import mount_web_ui


def test_pillars_3_4_5_end_to_end() -> None:
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "pillars.db"
        mm = MemoryMesh(db_path=str(db_path))
        sc = SourceClass.AUTHORITATIVE_USER

        # --- Seed rich multi-entity, bi-temporal, cross-predicate knowledge ---
        # 1. CampusConnect framework evolution: Flask (Jan) -> FastAPI (Mar)
        mm.remember(
            subject="CampusConnect",
            predicate="framework",
            value="Flask",
            quote="CampusConnect started on Flask in January 2026.",
            source_id="docs/arch-jan.md",
            source_class=sc,
            valid_from="2026-01-10T10:00:00Z",
        )
        mm.remember(
            subject="CampusConnect",
            predicate="framework",
            value="FastAPI",
            quote="CampusConnect migrated to FastAPI in March 2026.",
            source_id="docs/arch-mar.md",
            source_class=sc,
            valid_from="2026-03-05T10:00:00Z",
        )
        # 2. Scope-specific databases (prod vs staging)
        mm.remember(
            subject="CampusConnect",
            predicate="database",
            value="PostgreSQL",
            quote="CampusConnect uses PostgreSQL in production.",
            context={"env": "prod"},
            source_class=sc,
            valid_from="2026-03-01T10:00:00Z",
        )
        mm.remember(
            subject="CampusConnect",
            predicate="database",
            value="SQLite",
            quote="CampusConnect uses SQLite in staging.",
            context={"env": "staging"},
            source_class=sc,
            valid_from="2026-03-01T10:00:00Z",
        )
        # 3. Cross-predicate semantic contradictions on CampusConnect
        mm.remember(
            subject="CampusConnect",
            predicate="auth_policy",
            value="no cookies",
            quote="Security policy: CampusConnect uses no cookies for authentication.",
            source_class=sc,
            valid_from="2026-03-02T10:00:00Z",
        )
        mm.remember(
            subject="CampusConnect",
            predicate="session_storage",
            value="HTTP-only cookies",
            quote="Web middleware stores session IDs in HTTP-only cookies.",
            source_class=sc,
            valid_from="2026-03-03T10:00:00Z",
        )
        mm.remember(
            subject="CampusConnect",
            predicate="sync_mode",
            value="offline-only",
            quote="Client operates strictly offline-only.",
            source_class=sc,
            valid_from="2026-03-04T10:00:00Z",
        )
        mm.remember(
            subject="CampusConnect",
            predicate="telemetry_pipeline",
            value="streams to cloud",
            quote="Analytics worker streams to cloud every 5 minutes.",
            source_class=sc,
            valid_from="2026-03-04T12:00:00Z",
        )
        # Disjoint scopes should NOT trigger a false-positive contradiction
        mm.remember(
            subject="ServerA",
            predicate="dev_storage",
            value="plaintext",
            quote="Dev logs are plaintext.",
            context={"env": "dev"},
            source_class=sc,
            valid_from="2026-03-01T10:00:00Z",
        )
        mm.remember(
            subject="ServerA",
            predicate="prod_storage",
            value="encrypted",
            quote="Prod logs are encrypted.",
            context={"env": "prod"},
            source_class=sc,
            valid_from="2026-03-01T10:00:00Z",
        )

        # 4. 3-hop chain: Rahul --[works_on]--> CampusConnect --[framework]--> FastAPI --[requires]--> Python 3.12
        mm.remember(
            subject="Rahul",
            predicate="works_on",
            value="CampusConnect",
            quote="Rahul is the lead engineer working on CampusConnect.",
            source_class=sc,
            valid_from="2026-01-05T10:00:00Z",
        )
        mm.remember(
            subject="FastAPI",
            predicate="requires",
            value="Python 3.12",
            quote="Our FastAPI deployment requires Python 3.12.",
            source_class=sc,
            valid_from="2026-03-05T10:00:00Z",
        )

        # ================= PILLAR 3 TESTS =================
        sem = mm.detect_semantic_contradictions(subject="CampusConnect")
        kinds = {c["kind"] for c in sem}
        assert "NEGATION_CLASH" in kinds, f"Expected NEGATION_CLASH, got {sem}"
        assert "MUTUAL_EXCLUSION" in kinds, f"Expected MUTUAL_EXCLUSION, got {sem}"
        # Disjoint scopes on ServerA must produce 0 false positives
        assert mm.detect_semantic_contradictions(subject="ServerA") == []
        print(f"[PASS Pillar 3a] Caught {len(sem)} cross-predicate semantic contradictions with 0 scope false positives")

        bad_draft = mm.verify_draft(
            "CampusConnect currently runs on Flask and saves tokens in HTTP-only cookies.",
            subject="CampusConnect",
        )
        assert bad_draft["grounded"] is False
        bad_kinds = {c["kind"] for c in bad_draft["contradictions"]}
        assert "STALE_VALUE_IN_DRAFT" in bad_kinds, bad_draft
        assert "DRAFT_NEGATION_CLASH" in bad_kinds, bad_draft

        good_draft = mm.verify_draft(
            "CampusConnect previously used Flask, and now runs on FastAPI with PostgreSQL.",
            subject="CampusConnect",
        )
        assert good_draft["grounded"] is True, good_draft
        print("[PASS Pillar 3b] Post-generation draft verifier caught stale Flask + cookie violation, passed grounded draft")

        # ================= PILLAR 4 TESTS =================
        # Forward 2-hop via ask()
        q_fwd = mm.ask("What backend does Rahul's project use?")
        assert any(p["answer_value"] == "FastAPI" and p["hops"] == 2 for p in q_fwd["graph_paths"]), q_fwd["graph_paths"]

        # Reverse 2-hop via ask()
        q_rev = mm.ask("Which engineers work on a project using FastAPI?")
        assert any("Rahul" in p["end_entity"] and p["hops"] == 2 for p in q_rev["graph_paths"]), q_rev["graph_paths"]

        # 3-hop chain via traverse()
        p3 = mm.traverse("Rahul", max_hops=3)
        assert any(p["answer_value"] == "Python 3.12" and p["hops"] == 3 for p in p3), p3

        # Bi-temporal multi-hop as_of January 2026 -> must return Flask, NOT FastAPI!
        p_jan = mm.traverse("Rahul", target_predicate="framework", as_of="2026-01-20T00:00:00Z")
        assert any(p["answer_value"] == "Flask" for p in p_jan), p_jan
        assert not any(p["answer_value"] == "FastAPI" for p in p_jan), p_jan
        print("[PASS Pillar 4] 2-hop forward, 2-hop reverse, 3-hop chain, and bi-temporal as_of multi-hop traversal verified")

        # ================= PILLAR 5 TESTS =================
        # Multi-turn conversation-aware query rewriting
        t1 = mm.ask("What backend does CampusConnect use?", session_id="chat-1")
        assert any(b["value"] == "FastAPI" for b in t1["result"]["primary_beliefs"])

        t2 = mm.ask("What is its database?", session_id="chat-1")
        assert t2["rewrite"]["rewritten"] is True, t2["rewrite"]
        assert "CampusConnect" in t2["rewritten_query"]
        assert any(b["value"] == "PostgreSQL" for b in t2["result"]["primary_beliefs"]), t2["result"]["primary_beliefs"]

        t3 = mm.ask("and in staging?", session_id="chat-1")
        assert t3["rewrite"]["rewritten"] is True, t3["rewrite"]
        assert any(b["value"] == "SQLite" for b in t3["result"]["primary_beliefs"]), t3["result"]["primary_beliefs"]
        print(f"[PASS Pillar 5a] Multi-turn query rewriting verified: 'What is its database?' -> '{t2['rewritten_query']}', 'and in staging?' -> '{t3['rewritten_query']}'")

        # Anthropic-style contextual chunk vector indexing (auto-populated on remember!)
        vi = VectorIndex(db_path)
        vec_hits = vi.search("middleware session HTTP-only", limit=5)
        assert len(vec_hits) > 0, "Expected non-zero contextual vector hits!"
        top_fact = mm.store.get_fact(vec_hits[0][0])
        assert top_fact is not None and top_fact["value"] == "HTTP-only cookies", top_fact
        print(f"[PASS Pillar 5b] Contextual chunk vector search auto-indexed and matched top hit: {top_fact['entity_id']}.{top_fact['predicate']}={top_fact['value']}")

        # ================= LIVE FASTAPI ROUTES =================
        app = FastAPI()
        mount_web_ui(app, mm, db_path)
        client = TestClient(app)

        r_sem = client.get("/api/contradictions/semantic", params={"subject": "CampusConnect"})
        assert r_sem.status_code == 200 and r_sem.json()["total"] >= 2

        r_vd = client.post("/api/verify-draft", json={"draft_text": "CampusConnect uses Flask.", "subject": "CampusConnect"})
        assert r_vd.status_code == 200 and r_vd.json()["grounded"] is False, (r_vd.status_code, r_vd.text)

        r_tr = client.get("/api/traverse", params={"start": "Rahul", "max_hops": 3})
        assert r_tr.status_code == 200 and r_tr.json()["total"] >= 2

        r_a1 = client.post("/api/ask", json={"question": "What backend does CampusConnect use?", "session_id": "web-s1"})
        r_a2 = client.post("/api/ask", json={"question": "What is its database?", "session_id": "web-s1"})
        assert r_a1.status_code == 200 and r_a2.status_code == 200
        assert r_a2.json()["rewrite"]["rewritten"] is True
        print("[PASS REST API] /api/ask (session), /api/contradictions/semantic, /api/verify-draft, /api/traverse all 200 OK")

        mm.close()


def test_verify_draft_direct_tech_stack_and_wiki_sanitization() -> None:
    """Verify Draft catches conflicting active tech values even without historical supersession,
    and /api/wiki cleans unmapped: prefixes and HTML tags from README excerpts.
    """
    from memorymesh.workspace import Project, init_workspace
    from memorymesh.registry import ProjectRegistry

    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        proj = root / "nexlab"
        proj.mkdir(parents=True)
        (proj / "README.md").write_text(
            '<div align="center">\n  <h1>NexLab Backend</h1>\n  <p>RAG &amp; Graph platform</p>\n'
            '  <img src="https://example.com/badge.svg" />\n</div>\n\n## Overview\nRuns on Flask + Socket.IO.\n',
            encoding="utf-8",
        )
        ws = init_workspace(proj, "nexlab")
        ProjectRegistry(ws.db_path).register(Project("nexlab", "NexLab", "."))
        mm = MemoryMesh(db_path=str(ws.db_path))
        try:
            sc = SourceClass.AUTHORITATIVE_USER

            mm.remember(
                subject="NexLab Backend",
                predicate="framework",
                value="Flask + Socket.IO",
                quote="NexLab Backend runs on Flask + Socket.IO.",
                source_class=sc,
            )
            mm.remember(
                subject="NexLab Backend",
                predicate="database",
                value="PostgreSQL",
                quote="NexLab Backend stores data in PostgreSQL.",
                source_class=sc,
            )
            mm.remember(
                subject="NexLab Backend",
                predicate="python_version",
                value="3.12",
                quote="NexLab Backend targets Python 3.12.",
                source_class=sc,
            )
            mm.remember(
                subject="NexLab Backend",
                predicate="db_port",
                value="5432",
                quote="PostgreSQL listens on port 5432.",
                source_class=sc,
            )
            mm.remember(
                subject="project:nexlab",
                predicate="uses_rag_model",
                value="bge-small-en-v1.5",
                quote="Uses RAG model bge-small-en-v1.5.",
                source_class=sc,
            )

            # Direct false tech-stack claims never present in history
            bad = mm.verify_draft("NexLab Backend runs on FastAPI with MySQL.")
            assert bad["grounded"] is False, bad
            assert len(bad["contradictions"]) == 2, bad
            details = " | ".join(c["detail"] for c in bad["contradictions"])
            assert "FastAPI" in details and "MySQL" in details, bad

            # Direct version / port mismatch
            bad_ver = mm.verify_draft("NexLab Backend runs Python 3.10 on port 3306.")
            assert bad_ver["grounded"] is False and len(bad_ver["contradictions"]) == 2, bad_ver

            # Aliases and negated alternatives must NOT false-positive
            good = mm.verify_draft("NexLab Backend uses Flask with Postgres, does not use FastAPI, and runs Python 3.12 on port 5432.")
            assert good["grounded"] is True, good

            # Wiki API sanitization: no unmapped: prefix in prose, no raw HTML tags in readme_excerpt
            app = FastAPI()
            mount_web_ui(app, mm, ws.db_path)
            client = TestClient(app)
            wres = client.get("/api/wiki")
            assert wres.status_code == 200
            pages = wres.json()["pages"]
            proj_page = next(p for p in pages if p["entity_id"] == "project:nexlab")
            assert "unmapped:" not in proj_page["narrative"], proj_page["narrative"]
            assert all(not f["predicate"].startswith("unmapped:") for f in proj_page["active_facts"])
            readme = proj_page.get("readme_excerpt", "")
            assert "<div" not in readme and "<img" not in readme and "NexLab Backend" in readme, readme

            # ask() evolution intent & multi-predicate extraction & clean review_queue
            assert not [r for r in mm.store.list_review_queue() if r["kind"] == "NEW_ENTITY"]
            assert not [r for r in mm.store.list_review_queue() if r["kind"] == "UNMAPPED_PREDICATE"]

            hist_q = mm.ask("How has this app / nexlab evolved historically?")
            assert hist_q["parsed"]["intent"] == "history", hist_q["parsed"]
            assert hist_q["parsed"]["predicate"] is None, hist_q["parsed"]

            multi_q = mm.ask("What framework and database does NexLab Backend use?")
            assert multi_q["parsed"]["predicates"] == ["framework", "database"], multi_q["parsed"]
            multi_preds = {b["predicate"] for b in multi_q["result"]["primary_beliefs"]}
            assert {"framework", "database"}.issubset(multi_preds), multi_q["result"]
        finally:
            mm.close()


if __name__ == "__main__":
    test_pillars_3_4_5_end_to_end()
    test_verify_draft_direct_tech_stack_and_wiki_sanitization()
    print("\nALL PILLARS 3, 4, AND 5 E2E TESTS PASSED!")
