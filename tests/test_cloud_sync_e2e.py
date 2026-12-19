"""End-to-end 2-Laptop CLI Multi-Machine Cloud Sync simulation.

Exercises the real CLI (`python -m memorymesh.cli cloud login|status|sync|logout`)
across two completely isolated laptop home directories (`HOME=/tmp/.../laptop_a`
and `HOME=/tmp/.../laptop_b`) against the Vercel FastAPI Cloud Sync API (`api/index.py`).
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import uvicorn
from fastapi.testclient import TestClient

import memorymesh.api.index as cloud_api
from memorymesh.core.engine import MemoryMesh, SourceClass
from memorymesh.sync.supabase_store import generate_sync_token, hash_token


class _InMemoryCloudStore:
    """In-memory stand-in for Supabase PostgREST used during local E2E testing."""

    def __init__(self) -> None:
        self.configured = True
        self.url = "https://mock-project.supabase.co"
        self.anon_key = "mock_anon_key"
        self.tokens: dict[str, dict] = {}
        self.events: dict[tuple[str, str], dict] = {}

    def verify_jwt(self, jwt_token: str):
        if jwt_token == "valid_jwt_user1":
            return {"id": "user-1", "email": "dev@memorymesh.local"}
        return None

    def create_token(self, user_id: str, label: str = "Laptop"):
        raw, prefix, tok_hash = generate_sync_token()
        tid = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        row = {
            "id": tid,
            "user_id": user_id,
            "label": label,
            "token_hash": tok_hash,
            "token_prefix": prefix,
            "created_at": now,
            "last_used_at": None,
        }
        self.tokens[tid] = row
        return {"id": tid, "label": label, "token": raw, "token_prefix": prefix, "created_at": now}

    def list_tokens(self, user_id: str):
        return [
            {k: v for k, v in r.items() if k != "token_hash"}
            for r in self.tokens.values()
            if r["user_id"] == user_id
        ]

    def revoke_token(self, user_id: str, token_id: str) -> bool:
        r = self.tokens.get(token_id)
        if r and r["user_id"] == user_id:
            del self.tokens[token_id]
            return True
        return False

    def resolve_sync_token(self, raw_token: str):
        th = hash_token(raw_token)
        for r in self.tokens.values():
            if r["token_hash"] == th:
                r["last_used_at"] = datetime.now(timezone.utc).isoformat()
                return r
        return None

    def upsert_events(self, user_id: str, events: list[dict]) -> int:
        added = 0
        for ev in events:
            key = (user_id, str(ev["event_id"]))
            if key not in self.events:
                self.events[key] = ev
                added += 1
        return added

    def fetch_events(self, user_id: str, since_iso: str | None = None) -> list[dict]:
        out = [ev for (uid, _), ev in self.events.items() if uid == user_id]
        if since_iso:
            out = [ev for ev in out if str(ev.get("recorded_at", "")) > since_iso]
        out.sort(key=lambda e: str(e.get("recorded_at", "")))
        return out

    def fetch_tombstoned_episodes(self, user_id: str) -> set[str]:
        out: set[str] = set()
        for (uid, _), ev in self.events.items():
            if uid != user_id or str(ev.get("kind") or "") != "TOMBSTONE":
                continue
            pl = ev.get("payload")
            if isinstance(pl, dict) and pl.get("episode_id"):
                out.add(str(pl["episode_id"]))
        return out

    def scrub_tombstoned_blobs(self, user_id: str, episode_ids: set[str]) -> int:
        scrubbed = 0
        for (uid, eid), ev in list(self.events.items()):
            if uid != user_id:
                continue
            kind_str = str(ev.get("kind") or "")
            pl = dict(ev.get("payload") or {})
            ep_ref = str(ev.get("event_id") or "") if kind_str == "EPISODE" else str(pl.get("episode_id") or "")
            if ep_ref not in episode_ids:
                continue
            dirty = False
            if "_blobs" in pl:
                pl.pop("_blobs", None)
                dirty = True
            if kind_str == "EPISODE" and "raw_text" in pl and pl["raw_text"] != "[REDACTED BY TOMBSTONE]":
                pl["raw_text"] = "[REDACTED BY TOMBSTONE]"
                dirty = True
            elif kind_str == "CLAIM":
                if "quote" in pl and pl["quote"] != "[REDACTED BY TOMBSTONE]":
                    pl["quote"] = "[REDACTED BY TOMBSTONE]"
                    dirty = True
                if "value" in pl and pl["value"] != "[REDACTED BY TOMBSTONE]":
                    pl["value"] = "[REDACTED BY TOMBSTONE]"
                    dirty = True
                if "context" in pl and pl["context"]:
                    pl.pop("context", None)
                    dirty = True
            if dirty:
                self.events[(uid, eid)] = {**ev, "payload": pl}
                scrubbed += 1
        return scrubbed


def _run_cli(home_dir: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["HOME"] = str(home_dir)
    env.pop("MEMORYMESH_HOME", None)
    env.pop("MEMORYMESH_DB", None)
    env.pop("MEMORYMESH_ROOT", None)
    env.pop("MEMORYMESH_HUB_TOKEN", None)
    return subprocess.run(
        [sys.executable, "-m", "memorymesh.cli", *args],
        cwd=str(home_dir),
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )


def _snapshot(db_path: Path) -> dict:
    mm = MemoryMesh(db_path=str(db_path))
    try:
        facts = mm.store.list_facts()
        active = sorted(
            (f["entity_id"], f["predicate"], f["value"])
            for f in facts
            if f["status"] == "ACTIVE"
        )
        disputed = sorted(
            (f["entity_id"], f["predicate"], f["value"])
            for f in facts
            if f["status"] == "DISPUTED"
        )
        quotes = sorted(
            mm.store.get_blob(str(ev_pl["quote_sha256"]))
            for r in mm.store.conn.execute("SELECT payload FROM events WHERE kind='CLAIM'").fetchall()
            for ev_pl in [json.loads(r["payload"])]
            if ev_pl.get("quote_sha256") and mm.store.get_blob(str(ev_pl["quote_sha256"]))
        )
        open_disputes = len(mm.list_disputes().get("disputes", []))
        return {
            "active": active,
            "disputed": disputed,
            "open_disputes": open_disputes,
            "quotes": quotes,
        }
    finally:
        mm.close()


def test_two_laptop_cli_convergence() -> None:
    store = _InMemoryCloudStore()
    cloud_api._cloud = store
    client = TestClient(cloud_api.app)

    # Mint 2 separate per-laptop tokens (like clicking Generate Token twice in UI)
    tok_a = client.post(
        "/api/tokens",
        json={"label": "Laptop A (MacBook)"},
        headers={"Authorization": "Bearer valid_jwt_user1"},
    ).json()
    tok_b = client.post(
        "/api/tokens",
        json={"label": "Laptop B (Linux Desktop)"},
        headers={"Authorization": "Bearer valid_jwt_user1"},
    ).json()

    port = 18805
    hub_url = f"http://127.0.0.1:{port}"
    server = uvicorn.Server(uvicorn.Config(cloud_api.app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    time.sleep(0.8)

    try:
        with tempfile.TemporaryDirectory() as td:
            home_a = Path(td) / "laptop_a"
            home_b = Path(td) / "laptop_b"
            home_a.mkdir()
            home_b.mkdir()
            db_a = home_a / ".memorymesh" / "memory.db"
            db_b = home_b / ".memorymesh" / "memory.db"
            db_a.parent.mkdir(parents=True, exist_ok=True)
            db_b.parent.mkdir(parents=True, exist_ok=True)

            # 1. Bad token is rejected on login and does NOT write cloud.json
            bad = _run_cli(home_a, ["cloud", "login", hub_url, "mm_tok_wrong_secret"])
            assert bad.returncode == 1, f"expected 1, got {bad.returncode}: {bad.stdout} {bad.stderr}"
            assert not (home_a / ".memorymesh" / "cloud.json").exists()
            print("[PASS 1/7] Bad token rejected cleanly on `memorymesh cloud login`")

            # 2. Laptop A logs in -> verifies 0600 permissions on ~/.memorymesh/cloud.json
            login_a = _run_cli(home_a, ["cloud", "login", hub_url, tok_a["token"]])
            assert login_a.returncode == 0, login_a.stderr
            cred_a = home_a / ".memorymesh" / "cloud.json"
            assert cred_a.is_file()
            if os.name != "nt":
                mode_bits = stat.S_IMODE(cred_a.stat().st_mode)
                assert mode_bits == 0o600, f"expected 0600, got {oct(mode_bits)}"
                print("[PASS 2/7] Laptop A logged in (`~/.memorymesh/cloud.json` mode=0600)")
            else:
                print("[PASS 2/7] Laptop A logged in (`~/.memorymesh/cloud.json` written)")

            # 3. Divergent offline writes on Laptop A and Laptop B (including equal-trust conflict!)
            sc = list(SourceClass)[0].value
            t_shared = "2026-03-10T12:00:00Z"

            mm_a = MemoryMesh(db_path=str(db_a))
            ep_a1 = mm_a.add_episode(
                source_id="chat-a-1",
                source_class=sc,
                raw_text="QuickCart backend is FastAPI.",
                occurred_at="2026-03-01T10:00:00Z",
                agent_id="antigravity-laptop-a",
            )
            mm_a.remember(
                episode_id=ep_a1,
                subject="project:quickcart",
                predicate="backend",
                value="FastAPI",
                quote="QuickCart backend is FastAPI.",
                valid_from="2026-03-01T10:00:00Z",
                agent_id="antigravity-laptop-a",
            )
            ep_a2 = mm_a.add_episode(
                source_id="chat-a-2",
                source_class=sc,
                raw_text="QuickCart database is PostgreSQL.",
                occurred_at=t_shared,
                agent_id="antigravity-laptop-a",
            )
            mm_a.remember(
                episode_id=ep_a2,
                subject="project:quickcart",
                predicate="database",
                value="PostgreSQL",
                quote="QuickCart database is PostgreSQL.",
                valid_from=t_shared,
                agent_id="antigravity-laptop-a",
            )
            mm_a.close()

            mm_b = MemoryMesh(db_path=str(db_b))
            ep_b1 = mm_b.add_episode(
                source_id="chat-b-1",
                source_class=sc,
                raw_text="QuickCart mobile client uses React Native.",
                occurred_at="2026-03-05T10:00:00Z",
                agent_id="claude-code-laptop-b",
            )
            mm_b.remember(
                episode_id=ep_b1,
                subject="project:quickcart",
                predicate="frontend",
                value="React Native",
                quote="QuickCart mobile client uses React Native.",
                valid_from="2026-03-05T10:00:00Z",
                agent_id="claude-code-laptop-b",
            )
            ep_b2 = mm_b.add_episode(
                source_id="chat-b-2",
                source_class=sc,
                raw_text="QuickCart database is MongoDB.",
                occurred_at=t_shared,
                agent_id="claude-code-laptop-b",
            )
            mm_b.remember(
                episode_id=ep_b2,
                subject="project:quickcart",
                predicate="database",
                value="MongoDB",
                quote="QuickCart database is MongoDB.",
                valid_from=t_shared,
                agent_id="claude-code-laptop-b",
            )
            mm_b.close()

            # 4. Sync Laptop A -> Login+Sync Laptop B -> Sync Laptop A
            s_a1 = _run_cli(home_a, ["cloud", "sync", "--json"])
            assert s_a1.returncode == 0, s_a1.stderr
            j_a1 = json.loads(s_a1.stdout)
            assert j_a1["pushed"] == 4 and j_a1["pulled"] == 0

            login_b = _run_cli(home_b, ["cloud", "login", hub_url, tok_b["token"]])
            assert login_b.returncode == 0, login_b.stderr

            s_a2 = _run_cli(home_a, ["cloud", "sync", "--json"])
            assert s_a2.returncode == 0, s_a2.stderr
            j_a2 = json.loads(s_a2.stdout)
            assert j_a2["pulled"] == 4

            snap_a = _snapshot(db_a)
            snap_b = _snapshot(db_b)
            assert snap_a == snap_b, f"DIVERGENCE!\nA={snap_a}\nB={snap_b}"
            assert snap_a["open_disputes"] == 1
            assert ("project:quickcart", "database", "PostgreSQL") in snap_a["disputed"]
            assert ("project:quickcart", "database", "MongoDB") in snap_a["disputed"]
            assert ("project:quickcart", "framework", "FastAPI") in snap_a["active"]
            assert len(snap_a["quotes"]) == 4

            # Verify Cloud Web Dashboard /api/overview sees the exact same counts
            ov = client.get("/api/overview", headers={"Authorization": f"Bearer {tok_a['token']}"}).json()
            assert ov["counts"]["events"] == 8
            assert ov["counts"]["disputes"] == 1
            print(f"[PASS 3-4/7] Bidirectional convergence verified: active={snap_a['active']}, disputes={snap_a['disputed']}, quotes={len(snap_a['quotes'])}")

            # 5. Laptop A resolves the dispute -> syncs -> Laptop B syncs -> both converge to 0 disputes!
            mm_a = MemoryMesh(db_path=str(db_a))
            disputes = mm_a.list_disputes()["disputes"]
            claims = disputes[0]["claims"]
            winner = next(c for c in claims if c["value"] == "PostgreSQL")
            losers = [c["fact_id"] for c in claims if c["fact_id"] != winner["fact_id"]]
            mm_a.resolve_dispute(
                winner_claim_id=winner["fact_id"],
                loser_claim_ids=losers,
                reason="Confirmed PostgreSQL in production",
            )
            mm_a.close()

            assert _run_cli(home_a, ["cloud", "sync"]).returncode == 0
            assert _run_cli(home_b, ["cloud", "sync"]).returncode == 0

            snap_a_res = _snapshot(db_a)
            snap_b_res = _snapshot(db_b)
            assert snap_a_res == snap_b_res
            assert snap_a_res["open_disputes"] == 0
            assert ("project:quickcart", "database", "PostgreSQL") in snap_a_res["active"]
            print("[PASS 5/7] Dispute resolution converged across both laptops (0 open disputes, PostgreSQL ACTIVE)")

            # 6. Idempotent re-sync + status check
            idem = _run_cli(home_b, ["cloud", "sync", "--json"])
            assert idem.returncode == 0
            j_idem = json.loads(idem.stdout)
            assert j_idem["pushed"] == 0 and j_idem["pulled"] == 0
            st = _run_cli(home_b, ["cloud", "status"])
            assert st.returncode == 0 and "status: reachable" in st.stdout
            print("[PASS 6/7] Idempotent re-sync (pushed=0, pulled=0) & `cloud status` verified")

            # 7. Token revocation immediately blocks Laptop B, then `cloud logout` removes local creds
            del_r = client.delete(
                f"/api/tokens/{tok_b['id']}",
                headers={"Authorization": "Bearer valid_jwt_user1"},
            )
            assert del_r.status_code == 200
            blocked = _run_cli(home_b, ["cloud", "sync"])
            assert blocked.returncode == 1, f"expected 1 after revoke, got {blocked.returncode}"
            lo = _run_cli(home_b, ["cloud", "logout"])
            assert lo.returncode == 0 and not (home_b / ".memorymesh" / "cloud.json").exists()
            print("[PASS 7/7] Token revocation blocked Laptop B (exit=1) & `cloud logout` cleaned up credentials")
    finally:
        server.should_exit = True
        thread.join(timeout=2)


def test_cloud_explorer_endpoints_and_writeback() -> None:
    """Verify all Explorer UI routes work via api/index.py and persist writes to cloud store."""
    store = _InMemoryCloudStore()
    cloud_api._cloud = store
    client = TestClient(cloud_api.app)
    hdrs = {"Authorization": "Bearer valid_jwt_user1"}

    # Public SPA and /api/mode must work without authentication
    root_res = client.get("/")
    assert root_res.status_code == 200
    assert "MemoryMesh" in root_res.text

    mode_res = client.get("/api/mode")
    assert mode_res.status_code == 200
    assert mode_res.json()["mode"] == "cloud"

    # Unauthenticated access to Explorer routes must return 401
    assert client.get("/api/graph").status_code == 401
    assert client.get("/api/facts").status_code == 401
    assert client.post("/api/remember", json={"subject": "a", "predicate": "b", "value": "c", "quote": "c"}).status_code == 401

    r0 = client.post(
        "/api/remember",
        headers=hdrs,
        json={
            "subject": "auth-service",
            "predicate": "provider",
            "value": "supabase",
            "quote": "Auth service uses supabase.",
            "source_id": "arch-doc",
            "source_class": "AUTHORITATIVE_USER",
            "valid_from": "2026-04-01T09:00:00Z",
            "project": "quickcart",
        },
    )
    assert r0.status_code == 200, r0.text

    # Write two conflicting facts via Cloud UI /api/remember (simulating two sources)
    r1 = client.post(
        "/api/remember",
        headers=hdrs,
        json={
            "subject": "billing-db",
            "predicate": "engine",
            "value": "postgres",
            "quote": "Billing service uses postgres.",
            "source_id": "runbook-1",
            "source_class": "AUTHORITATIVE_USER",
            "valid_from": "2026-04-01T10:00:00Z",
            "project": "quickcart",
        },
    )
    assert r1.status_code == 200, r1.text
    c1_id = r1.json()["claim_id"]

    r2 = client.post(
        "/api/remember",
        headers=hdrs,
        json={
            "subject": "billing-db",
            "predicate": "engine",
            "value": "mysql",
            "quote": "Billing service uses mysql.",
            "source_id": "runbook-2",
            "source_class": "AUTHORITATIVE_USER",
            "valid_from": "2026-04-01T10:00:00Z",
            "project": "quickcart",
        },
    )
    assert r2.status_code == 200, r2.text
    c2_id = r2.json()["claim_id"]

    # Overview derives project list from synced facts
    ov = client.get("/api/overview", headers=hdrs)
    assert ov.status_code == 200
    ov_data = ov.json()
    assert any(p["project_id"] == "quickcart" for p in ov_data["projects"])
    assert ov_data["counts"]["disputes"] == 1

    # Explorer read endpoints
    g = client.get("/api/graph?kind=unified&project=quickcart", headers=hdrs)
    assert g.status_code == 200
    assert g.json()["summary"]["memory_nodes"] > 0

    wiki = client.get("/api/wiki?project=quickcart", headers=hdrs)
    assert wiki.status_code == 200
    assert wiki.json()["total_pages"] >= 1

    facts = client.get("/api/facts?project=quickcart", headers=hdrs)
    assert facts.status_code == 200
    fact_list = facts.json()["facts"]
    assert len(fact_list) >= 2
    assert client.get(f"/api/facts/{fact_list[0]['fact_id']}/explain", headers=hdrs).status_code == 200

    hist = client.get("/api/history?subject=project:quickcart/billing-db&project=quickcart", headers=hdrs)
    assert hist.status_code == 200

    diff = client.get("/api/diff?from_time=2026-01-01T00:00:00Z&to_time=2027-01-01T00:00:00Z&project=quickcart", headers=hdrs)
    assert diff.status_code == 200

    search = client.get("/api/search?q=supabase&project=quickcart", headers=hdrs)
    assert search.status_code == 200
    assert len(search.json()["hits"]) >= 1

    ask = client.post("/api/ask", headers=hdrs, json={"question": "What engine does billing-db use?", "project": "quickcart"})
    assert ask.status_code == 200

    ctx = client.post("/api/context", headers=hdrs, json={"query": "billing-db", "project": "quickcart", "budget_tokens": 800})
    assert ctx.status_code == 200
    assert "MemoryMesh Cloud Context" in ctx.json()["text"]

    act = client.get("/api/activity?project=quickcart", headers=hdrs)
    assert act.status_code == 200
    assert act.json()["total"] >= 4

    ver = client.get("/api/verify?project=quickcart", headers=hdrs)
    assert ver.status_code == 200
    assert ver.json()["open_disputes"] == 1

    cmp_res = client.post("/api/compare", headers=hdrs, json={"question": "What engine does billing-db use?", "project": "quickcart"})
    assert cmp_res.status_code == 200

    vd = client.post("/api/verify-draft", headers=hdrs, json={"draft_text": "Billing service uses postgres."})
    assert vd.status_code == 200

    # Local-only repo connect returns clean 400 in cloud mode
    conn_res = client.post("/api/projects/connect", headers=hdrs, json={"path": "/tmp/does-not-matter"})
    assert conn_res.status_code == 400

    # Resolve dispute via Cloud UI -> persists RESOLUTION event to Supabase store
    disp = client.get("/api/disputes?project=quickcart", headers=hdrs)
    assert disp.status_code == 200
    assert len(disp.json()["disputes"]) == 1

    res = client.post(
        "/api/disputes/resolve",
        headers=hdrs,
        json={"winner_claim_id": c1_id, "loser_claim_ids": [c2_id], "reason": "Verified postgres"},
    )
    assert res.status_code == 200, res.text
    assert client.get("/api/disputes?project=quickcart", headers=hdrs).json()["disputes"] == []
    search_pg = client.get("/api/search?q=postgres&project=quickcart", headers=hdrs)
    assert search_pg.status_code == 200
    assert len(search_pg.json()["hits"]) >= 1

    # Tombstone episode via /api/forget -> persists TOMBSTONE event and removes fact on replay
    ep_id = r1.json()["episode_id"]
    fg = client.post("/api/forget", headers=hdrs, json={"episode_id": ep_id, "reason": "Cleanup test"})
    assert fg.status_code == 200, fg.text
    after_facts = client.get("/api/facts?project=quickcart", headers=hdrs).json()["facts"]
    assert all(f["fact_id"] != c1_id for f in after_facts)


def test_supabase_store_pagination_and_batching(monkeypatch) -> None:
    """Verify SupabaseCloudStore paginates past PostgREST's 1000-row cap and batches upserts."""
    from memorymesh.sync.supabase_store import SupabaseCloudStore

    store = SupabaseCloudStore(url="https://example.supabase.co", service_role_key="srv_key")
    posted_batches: list[int] = []
    fetched_offsets: list[str] = []

    class _FakeResp:
        def __init__(self, data):
            self._data = data
            self.status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return self._data

    def fake_get(url, headers=None, params=None, timeout=None):
        offset = str((params or {}).get("offset", "0"))
        limit = int((params or {}).get("limit", "1000"))
        fetched_offsets.append(offset)
        off_i = int(offset)
        if off_i == 0:
            return _FakeResp([{"event_id": f"e{i}", "kind": "EPISODE", "payload": {}, "recorded_at": "2026-01-01T00:00:00Z"} for i in range(limit)])
        return _FakeResp([{"event_id": "e_last", "kind": "EPISODE", "payload": {}, "recorded_at": "2026-01-01T00:00:01Z"}])

    def fake_post(url, headers=None, json=None, timeout=None):
        posted_batches.append(len(json))
        return _FakeResp(json)

    import httpx
    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)

    rows = store.fetch_events("user-1", page_size=3)
    assert len(rows) == 4
    assert fetched_offsets == ["0", "3"]

    inserted = store.upsert_events(
        "user-1",
        [{"event_id": f"ev-{i}", "kind": "EPISODE", "payload": {}, "recorded_at": "2026-01-01T00:00:00Z"} for i in range(5)],
        batch_size=2,
    )
    assert inserted == 5
    assert posted_batches == [2, 2, 1]


def test_cloud_github_repo_connect_and_llm(monkeypatch) -> None:
    """Verify Cloud GitHub repo zipball scan + quote-verified LLM enrichment + Ask AI synthesis."""
    import io
    import zipfile
    import httpx
    from memorymesh.sync.github_repo import parse_github_repo

    assert parse_github_repo("https://github.com/mujju-212/demo-app") == ("mujju-212", "demo-app")
    assert parse_github_repo("mujju-212/demo-app.git") == ("mujju-212", "demo-app")

    # Build a synthetic dense polyglot GitHub zipball in memory
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("demo-app-main/pyproject.toml", '[project]\nname = "demo-app"\nrequires-python = ">=3.12"\ndependencies = ["fastapi>=0.115"]\n')
        zf.writestr("demo-app-main/README.md", "# Demo App\n\nDemo App uses FastAPI and PostgreSQL for its cloud API.\n")
        zf.writestr(
            "demo-app-main/backend/routes.py",
            'from fastapi import APIRouter\nrouter = APIRouter()\n\n@router.post("/api/docs")\ndef create_doc():\n    return {"ok": True}\n',
        )
        zf.writestr(
            "demo-app-main/frontend/App.jsx",
            'import Dashboard from "./Dashboard";\nexport function App() { return <Dashboard />; }\n',
        )
        zf.writestr(
            "demo-app-main/frontend/Dashboard.jsx",
            'export default function Dashboard() { fetch("/api/docs"); return null; }\n',
        )
        zf.writestr(
            "demo-app-main/contracts/DocRegistry.sol",
            'pragma solidity ^0.8.20;\ncontract DocRegistry {\n  event DocumentAnchored(bytes32 hash);\n  function anchor(bytes32 h) external {}\n}\n',
        )
    zip_bytes = buf.getvalue()

    monkeypatch.setenv("MEMORYMESH_LLM_BASE_URL", "https://llm.mock.local/v1")
    monkeypatch.setenv("MEMORYMESH_LLM_API_KEY", "sk-test-key")
    monkeypatch.setenv("MEMORYMESH_LLM_MODEL", "primary-fail-model")
    monkeypatch.setenv("MEMORYMESH_LLM_FALLBACK_MODELS", "fallback-ok-model")

    class _FakeResp:
        def __init__(self, *, content=b"", data=None, status_code=200):
            self.content = content
            self._data = data
            self.status_code = status_code

        def raise_for_status(self):
            if self.status_code >= 400:
                raise httpx.HTTPStatusError("err", request=None, response=None)

        def json(self):
            return self._data

    def fake_get(url, headers=None, follow_redirects=True, timeout=25.0):
        assert "api.github.com/repos/mujju-212/demo-app/zipball" in url
        return _FakeResp(content=zip_bytes, status_code=200)

    seen_models: list[str] = []

    def fake_post(url, headers=None, json=None, timeout=18.0):
        mdl = (json or {}).get("model")
        seen_models.append(str(mdl))
        if mdl == "primary-fail-model":
            return _FakeResp(status_code=503)
        prompt = ((json or {}).get("messages") or [{}])[0].get("content", "")
        if "Return ONLY a valid JSON array" in prompt:
            content = '[{"subject":"demo-app","predicate":"database","value":"PostgreSQL","quote":"Demo App uses FastAPI and PostgreSQL for its cloud API."}]'
        else:
            content = "Demo App uses FastAPI and PostgreSQL according to the synced README and pyproject.toml."
        return _FakeResp(data={"choices": [{"message": {"content": content}}]}, status_code=200)

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(httpx, "post", fake_post)

    store = _InMemoryCloudStore()
    cloud_api._cloud = store
    client = TestClient(cloud_api.app)
    hdrs = {"Authorization": "Bearer valid_jwt_user1"}

    conn = client.post(
        "/api/projects/connect",
        headers=hdrs,
        json={"repo_url": "https://github.com/mujju-212/demo-app"},
    )
    assert conn.status_code == 200, conn.text
    cdata = conn.json()
    assert cdata["project_id"] == "demo-app"
    assert cdata["files_scanned"] >= 5
    assert cdata["code_claims"] >= 10
    assert cdata["llm_claims"] == 1
    assert cdata["claims_stored"] >= 12
    assert "primary-fail-model" in seen_models and "fallback-ok-model" in seen_models

    # Overview, Wiki (with synthesized Cloud overview + subsystems), and Ask AI reflect deep scan
    ov = client.get("/api/overview", headers=hdrs).json()
    assert any(p["project_id"] == "demo-app" for p in ov["projects"])

    wiki = client.get("/api/wiki?project=demo-app", headers=hdrs).json()
    cats = {p.get("category") for p in wiki["pages"]}
    assert "overview" in cats
    assert "subsystem" in cats

    ask = client.post("/api/ask", headers=hdrs, json={"question": "What routes and smart contracts does demo-app have?", "project": "demo-app"})
    assert ask.status_code == 200
    belief_vals = " ".join(str(b.get("value", "")) for b in (ask.json().get("result") or {}).get("primary_beliefs", []))
    assert "/api/docs" in belief_vals or "DocRegistry" in belief_vals


if __name__ == "__main__":
    test_two_laptop_cli_convergence()
    test_cloud_explorer_endpoints_and_writeback()
    print("\nALL MULTI-MACHINE & CLOUD EXPLORER CHECKS PASSED!")
