"""Tests for incremental Phase 3 updates, pending tasks, CLI, and real MemoryMesh behavior."""
from __future__ import annotations

import hashlib
import os
import subprocess
import time
from pathlib import Path

import pytest

from memorymesh.cli import main as cli_main
from memorymesh.core.engine import MemoryMesh
from memorymesh.registry import ProjectRegistry
from memorymesh.scan import gitinfo, walker
from memorymesh.scan import update as upd
from memorymesh.scan.emit import MemoryMeshGateway
from memorymesh.scan.init import InitOptions, init_project, run_init
from memorymesh.scan.runner import fallback_scrub
from memorymesh.scan.scanners import scanner_set_version
from memorymesh.scan.update import NotInitialised, update_project
from memorymesh.workspace import DEFAULT_IGNORE, Project, init_workspace

T0, T1, T2, T3 = 1_700_000_000, 1_800_000_000, 1_850_000_000, 1_900_000_000
PYPROJECT = (
    '[project]\n'
    'name = "api"\n'
    'requires-python = ">=3.11"\n'
    'dependencies = ["fastapi>=0.110", "uvicorn>=0.28"]\n'
)


class Mesh:
    def __init__(self):
        self.episodes, self.claims, self.retracted, self.calls = {}, [], [], []

    def add_episode(self, raw_text, source_class, agent_id, occurred_at, source_ref=None):
        eid = "ep" + hashlib.sha1((raw_text + occurred_at).encode()).hexdigest()[:8]
        self.episodes[eid] = raw_text
        self.calls.append(("episode", eid))
        return eid

    def remember(
        self,
        subject,
        predicate,
        value,
        quote,
        episode_id,
        agent_id,
        source_class=None,
        valid_from=None,
    ):
        self.claims.append(
            dict(
                subject=subject,
                predicate=predicate,
                value=value,
                quote=quote,
                episode_id=episode_id,
                valid_from=valid_from,
            )
        )
        return {"claim_id": f"c-{len(self.claims)}"}

    def retract_episode(self, episode_id, reason=None, agent_id=None):
        self.retracted.append(episode_id)
        self.calls.append(("retract", episode_id))

    def list_disputes(self):
        return []


class FlakyRetract(Mesh):
    fails = 1

    def retract_episode(self, episode_id, reason=None, agent_id=None):
        if self.fails:
            self.fails -= 1
            raise RuntimeError("boom")
        super().retract_episode(episode_id, reason, agent_id)


def put(path: Path, text: str, mtime: int) -> None:
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))


def make_env(tmp_path: Path, mesh):
    root = tmp_path / "api"
    root.mkdir()
    put(root / "pyproject.toml", PYPROJECT, T0)
    put(root / "README.md", "# API\n", T0)
    reg = ProjectRegistry(tmp_path / "m.db")
    reg.register(Project("api", "API", "api"))
    gw = MemoryMeshGateway(mesh)
    run_init(root, "api", DEFAULT_IGNORE, gateway=gw, registry=reg, scrubber=fallback_scrub)
    return root, reg, mesh, gw


@pytest.fixture
def no_git(monkeypatch):
    monkeypatch.setattr(walker, "_git_listing", lambda root: None)
    monkeypatch.setattr(gitinfo, "head_commit", lambda root: None)
    monkeypatch.setattr(gitinfo, "is_clean", lambda root, exclude=(): None)
    monkeypatch.setattr(gitinfo, "file_commit_time", lambda root, rel: None)
    monkeypatch.setattr(gitinfo, "commit_exists", lambda root, sha: False)


@pytest.fixture
def env(tmp_path: Path, no_git):
    return make_env(tmp_path, Mesh())


def run(env, **kw):
    root, reg, mesh, gw = env
    return update_project(
        root,
        "api",
        DEFAULT_IGNORE,
        gateway=gw,
        registry=reg,
        scrubber=fallback_scrub,
        **kw,
    )


def pyfindings(reg: ProjectRegistry):
    return reg.get_findings("api")[("pyproject.toml", "pyproject")]


def test_no_change_emits_nothing_and_is_repeatable(env):
    root, reg, mesh, _ = env
    n_claims, n_eps = len(mesh.claims), len(mesh.episodes)
    for _ in range(2):
        r = run(env)
        assert (r.facts_added, r.facts_updated, r.facts_removed) == (0, 0, 0)
        assert not r.files_added and not r.files_changed and not r.files_deleted
    assert (len(mesh.claims), len(mesh.episodes), mesh.retracted) == (n_claims, n_eps, [])


def test_changed_value_supersedes_without_retraction(env):
    root, reg, mesh, _ = env
    old_vf = next(c["valid_from"] for c in mesh.claims if c["predicate"] == "python_requires")
    before = len(mesh.claims)
    put(root / "pyproject.toml", PYPROJECT.replace(">=3.11", ">=3.12"), T1)
    r = run(env)
    assert (r.facts_added, r.facts_updated, r.facts_removed) == (0, 1, 0)
    new = mesh.claims[before:]
    assert [(c["predicate"], c["value"]) for c in new] == [("python_requires", ">=3.12")]
    assert new[0]["valid_from"] != old_vf and mesh.retracted == []
    assert new[0]["quote"] in mesh.episodes[new[0]["episode_id"]]
    assert [x.value for x in pyfindings(reg) if x.predicate == "python_requires"] == [">=3.12"]


def test_removed_dependency_moves_survivors_then_retracts(env):
    root, reg, mesh, _ = env
    old_ep = pyfindings(reg)[0].episode_id
    orig_vf = {(c["subject"], c["predicate"]): c["valid_from"] for c in mesh.claims}
    before = len(mesh.claims)
    put(root / "pyproject.toml", PYPROJECT.replace(', "uvicorn>=0.28"', ""), T1)
    r = run(env)
    assert r.facts_removed == 1 and mesh.retracted == [old_ep]
    assert mesh.calls[-1] == ("retract", old_ep)
    reemitted = mesh.claims[before:]
    assert reemitted
    assert all(c["valid_from"] == orig_vf[(c["subject"], c["predicate"])] for c in reemitted)
    rows = pyfindings(reg)
    assert not any("uvicorn" in x.subject_local for x in rows)
    assert {x.episode_id for x in rows} == {reemitted[0]["episode_id"]}


def test_deleted_file_is_retracted_and_marked(env):
    root, reg, mesh, _ = env
    (root / "pyproject.toml").unlink()
    r = run(env)
    assert r.files_deleted and mesh.retracted
    assert ("pyproject.toml", "pyproject") not in reg.get_findings("api")
    assert [f.status for f in reg.list_files("api") if f.path == "pyproject.toml"] == ["deleted"]


def test_broken_file_keeps_old_state(env):
    root, reg, mesh, _ = env
    put(root / "pyproject.toml", "not [valid", T1)
    r = run(env)
    assert mesh.retracted == [] and not r.files_deleted
    assert any("invalid TOML" in i.message for i in r.issues)
    assert pyfindings(reg)


def test_failed_retract_is_retried_next_run(tmp_path: Path, no_git):
    env = make_env(tmp_path, FlakyRetract())
    root, reg, mesh, _ = env
    ep = pyfindings(reg)[0].episode_id
    (root / "pyproject.toml").unlink()
    r1 = run(env)
    assert r1.errors and reg.get_findings("api")[("pyproject.toml", "pyproject")]
    r2 = run(env)
    assert not r2.errors and mesh.retracted == [ep]
    assert ("pyproject.toml", "pyproject") not in reg.get_findings("api")


def test_plan_writes_nothing(env):
    root, reg, mesh, _ = env
    put(root / "pyproject.toml", PYPROJECT.replace(">=3.11", ">=3.12"), T1)
    snap = (
        len(mesh.claims),
        len(mesh.episodes),
        reg.get_findings("api"),
        [(f.path, f.sha256) for f in reg.list_files("api")],
    )
    r = update_project(
        root,
        "api",
        DEFAULT_IGNORE,
        gateway=None,
        registry=reg,
        plan=True,
        scrubber=fallback_scrub,
    )
    assert r.plan and r.facts_updated == 1
    assert snap == (
        len(mesh.claims),
        len(mesh.episodes),
        reg.get_findings("api"),
        [(f.path, f.sha256) for f in reg.list_files("api")],
    )
    assert reg.list_pending("api") == []


def test_doc_changes_become_pending_until_acked(env):
    root, reg, mesh, _ = env
    put(root / "README.md", "# API v2\n", T1)
    (root / "docs").mkdir()
    put(root / "docs" / "arch.md", "x", T1)
    run(env)
    got = {(i.kind, i.ref, i.payload["action"]) for i in reg.list_pending("api")}
    assert got == {("doc", "README.md", "re-read"), ("doc", "docs/arch.md", "read")}
    assert reg.ack_pending("api", refs=["README.md"]) == 1
    run(env)
    assert {i.ref for i in reg.list_pending("api")} == {"docs/arch.md"}


def test_decision_candidates_are_queued(env, monkeypatch):
    root, reg, mesh, _ = env
    reg.set_meta("mined:api", "h1")
    monkeypatch.setattr(gitinfo, "head_commit", lambda r: "h2")
    monkeypatch.setattr(gitinfo, "commit_exists", lambda r, s: True)
    monkeypatch.setattr(
        upd,
        "mine",
        lambda r, since, scrub: [
            {
                "sha": "abc123",
                "date": "2025-01-01",
                "subject": "switch to uv",
                "reason": "switch to",
            }
        ],
    )
    run(env)
    assert [(i.kind, i.ref) for i in reg.list_pending("api")] == [("decision", "abc123")]
    assert reg.get_meta("mined:api") == "h2"


def test_up_to_date_fast_path_skips_scanning(env, monkeypatch):
    root, reg, mesh, _ = env
    monkeypatch.setattr(gitinfo, "head_commit", lambda r: "abc")
    monkeypatch.setattr(gitinfo, "is_clean", lambda r, exclude=(): True)
    reg.mark_scanned("api", commit="abc", scanner_version=scanner_set_version())
    monkeypatch.setattr(upd, "scan_project", lambda *a, **k: pytest.fail("scanned"))
    assert run(env).up_to_date


def test_not_initialised(tmp_path: Path, no_git):
    root = tmp_path / "api"
    root.mkdir()
    reg = ProjectRegistry(tmp_path / "m.db")
    reg.register(Project("api", "API", "api"))
    with pytest.raises(NotInitialised):
        update_project(
            root, "api", DEFAULT_IGNORE, gateway=MemoryMeshGateway(Mesh()), registry=reg
        )


def test_real_engine_supersede_retract_revert_idempotency_and_pending(tmp_path: Path):
    now = int(time.time())
    t0, t1, t2, t3 = now - 300, now - 200, now - 100, now - 10

    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    ws = init_workspace(ws_root, "work")
    proj = ws_root / "api"
    proj.mkdir()
    put(proj / "pyproject.toml", PYPROJECT, t0)
    put(proj / "README.md", "# API v1\n", t0)

    init_project(InitOptions(path=proj, project_id="api"))
    reg = ProjectRegistry(ws.db_path)

    mesh = MemoryMesh(ws.db_path)
    try:
        gw = MemoryMeshGateway(mesh)
        # 1. No-op plan and update
        assert not update_project(proj, "api", DEFAULT_IGNORE, gateway=None, registry=reg, plan=True).files_changed
        r_noop = update_project(proj, "api", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert (r_noop.facts_added, r_noop.facts_updated, r_noop.facts_removed) == (0, 0, 0)

        # 2. Version bump: new ACTIVE, old HISTORICAL, 0 disputes
        put(proj / "pyproject.toml", PYPROJECT.replace(">=3.11", ">=3.12"), t1)
        r_bump = update_project(proj, "api", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert (r_bump.facts_updated, r_bump.facts_removed) == (1, 0)
        assert r_bump.new_disputes == 0

        cur = mesh.recall(subject="project:api", predicate="python_requires", intent="current")
        assert [b["value"] for b in cur["primary_beliefs"]] == [">=3.12"]
        hist = mesh.history(subject="project:api", predicate="python_requires")
        statuses = {b["value"]: b["status"] for b in hist["primary_beliefs"]}
        assert statuses == {">=3.11": "HISTORICAL", ">=3.12": "ACTIVE"}

        # 3. Revert A -> B -> A: >=3.11 returns cleanly to ACTIVE
        put(proj / "pyproject.toml", PYPROJECT, t2)
        r_rev = update_project(proj, "api", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert r_rev.facts_updated == 1 and r_rev.new_disputes == 0
        cur_rev = mesh.recall(subject="project:api", predicate="python_requires", intent="current")
        assert [b["value"] for b in cur_rev["primary_beliefs"]] == [">=3.11"]

        # 4. Drop dependency from mixed episode -> survivor keeps valid_from, uvicorn gone from current
        put(proj / "pyproject.toml", PYPROJECT.replace(', "uvicorn>=0.28"', ""), t3)
        put(proj / "README.md", "# API v2\n", t3)
        r_drop = update_project(proj, "api", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert r_drop.facts_removed == 1 and not r_drop.errors

        assert mesh.recall(subject="project:api/dep.main:uvicorn", intent="current")["primary_beliefs"] == []
        uv_hist = mesh.history(subject="project:api/dep.main:uvicorn", predicate="dependency_spec")
        assert uv_hist["primary_beliefs"][0]["status"] == "RETRACTED"
        fa_cur = mesh.recall(subject="project:api/dep.main:fastapi", intent="current")
        assert len(fa_cur["primary_beliefs"]) == 1
        assert fa_cur["primary_beliefs"][0]["status"] == "ACTIVE"

        # 5. Idempotence and rebuild() state hash parity
        h1 = mesh.store.derived_state_hash()
        r_again = update_project(proj, "api", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert (r_again.facts_added, r_again.facts_updated, r_again.facts_removed) == (0, 0, 0)
        h2 = mesh.store.derived_state_hash()
        mesh.rebuild()
        h3 = mesh.store.derived_state_hash()
        assert h1 == h2 == h3

        # 6. Pending doc change persists until acknowledged
        assert [(i.kind, i.ref, i.payload["action"]) for i in reg.list_pending("api")] == [
            ("doc", "README.md", "re-read")
        ]
    finally:
        mesh.close()


def test_real_git_fast_path_hooks_and_cli(tmp_path: Path, monkeypatch):
    proj = tmp_path / "app"
    proj.mkdir()
    subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(proj), "config", "user.name", "Tester"], check=True)
    (proj / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (proj / "README.md").write_text("# App\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(proj), "add", "pyproject.toml", "README.md"], check=True)
    subprocess.run(["git", "-C", str(proj), "commit", "-q", "-m", "chore: initial files"], check=True)

    monkeypatch.chdir(proj)
    assert cli_main(["init"]) == 0
    assert cli_main(["update", "--plan", "--json"]) == 0

    reg = ProjectRegistry(proj / ".memorymesh" / "memory.db")
    entry = reg.get("app")
    assert entry is not None and entry.last_commit is not None
    # Clean git tree + matching commit -> fast path
    gw_dummy = MemoryMeshGateway(Mesh())
    fast = update_project(proj, "app", DEFAULT_IGNORE, gateway=gw_dummy, registry=reg)
    assert fast.up_to_date

    # Decision commit triggers pending candidate on update
    (proj / "README.md").write_text("# App v2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(proj), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(proj), "commit", "-q", "-m", "chore: switch to uv for packaging"],
        check=True,
    )
    assert cli_main(["update"]) == 0
    items = reg.list_pending("app")
    assert {i.kind for i in items} == {"doc", "decision"}
    assert cli_main(["pending", "--ack-all"]) == 0
    assert reg.list_pending("app") == []

    # Hooks CLI install / status / uninstall
    assert cli_main(["hooks", "install"]) == 0
    assert cli_main(["hooks", "status"]) == 0
    assert cli_main(["hooks", "uninstall"]) == 0


def test_crash_recovery_mid_update_preserves_final_state(tmp_path: Path):
    """Killing update mid-way between files and re-running converges to identical state."""
    now = int(time.time())
    t0, t1 = now - 200, now - 50

    def setup(name: str):
        ws_root = tmp_path / name
        ws_root.mkdir()
        ws = init_workspace(ws_root, name)
        proj = ws_root / "app"
        proj.mkdir()
        put(proj / "pyproject.toml", PYPROJECT, t0)
        put(proj / "Dockerfile", "FROM python:3.11-slim\nEXPOSE 8000\n", t0)
        init_project(InitOptions(path=proj, project_id="app"))
        put(proj / "pyproject.toml", PYPROJECT.replace(">=3.11", ">=3.12"), t1)
        put(proj / "Dockerfile", "FROM python:3.12-slim\nEXPOSE 9000\n", t1)
        return ws, proj, ProjectRegistry(ws.db_path)

    # Clean uninterrupted run
    ws_clean, proj_clean, reg_clean = setup("clean")
    mesh_clean = MemoryMesh(ws_clean.db_path)
    try:
        r = update_project(proj_clean, "app", DEFAULT_IGNORE, gateway=MemoryMeshGateway(mesh_clean), registry=reg_clean)
        assert not r.errors
        snap_clean = {
            b["predicate"]: b["value"]
            for s in ("project:app", "project:app/dockerfile:Dockerfile")
            for b in mesh_clean.recall(subject=s, intent="current")["primary_beliefs"]
        }
    finally:
        mesh_clean.close()

    # Simulated crash after first file inside update_project
    ws_crash, proj_crash, reg_crash = setup("crash")
    mesh_crash = MemoryMesh(ws_crash.db_path)
    try:
        real_gw = MemoryMeshGateway(mesh_crash)

        class CrashOnSecondFile:
            def __init__(self):
                self.files_seen = 0

            def emit_file(self, project_id, fs):
                return real_gw.emit_file(project_id, fs)

            def emit_items(self, **kw):
                self.files_seen += 1
                if self.files_seen == 2:
                    raise KeyboardInterrupt("simulated Ctrl-C")
                return real_gw.emit_items(**kw)

            def retract(self, **kw):
                return real_gw.retract(**kw)

            def dispute_count(self):
                return real_gw.dispute_count()

        with pytest.raises(KeyboardInterrupt):
            update_project(proj_crash, "app", DEFAULT_IGNORE, gateway=CrashOnSecondFile(), registry=reg_crash)

        # Resume after crash
        r2 = update_project(proj_crash, "app", DEFAULT_IGNORE, gateway=real_gw, registry=reg_crash)
        assert not r2.errors
        snap_crash = {
            b["predicate"]: b["value"]
            for s in ("project:app", "project:app/dockerfile:Dockerfile")
            for b in mesh_crash.recall(subject=s, intent="current")["primary_beliefs"]
        }
        assert snap_crash == snap_clean
        assert reg_crash.get_findings("app") != {}
    finally:
        mesh_crash.close()


def test_emptied_file_retracts_claims_and_recovers_on_readd(tmp_path: Path):
    now = int(time.time())
    t0, t1, t2 = now - 300, now - 200, now - 100
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    ws = init_workspace(ws_root, "work")
    proj = ws_root / "app"
    proj.mkdir()
    req = proj / "requirements.txt"
    put(req, "flask>=3.0\n", t0)

    init_project(InitOptions(path=proj, project_id="app"))
    reg = ProjectRegistry(ws.db_path)
    mesh = MemoryMesh(ws.db_path)
    try:
        gw = MemoryMeshGateway(mesh)
        assert mesh.recall(subject="project:app/dep.main:flask", intent="current")["primary_beliefs"]

        # Emptying file cleanly must plan and then retract prior facts
        put(req, "# emptied\n", t1)
        plan_rep = update_project(proj, "app", DEFAULT_IGNORE, gateway=None, registry=reg, plan=True)
        assert "requirements.txt [requirements]" in plan_rep.files_changed
        assert plan_rep.facts_removed == 1

        rep = update_project(proj, "app", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert rep.facts_removed == 1
        assert "requirements.txt [requirements]" in rep.files_changed
        assert mesh.recall(subject="project:app/dep.main:flask", intent="current")["primary_beliefs"] == []

        # Subsequent unchanged update is a no-op
        rep2 = update_project(proj, "app", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert (rep2.facts_added, rep2.facts_updated, rep2.facts_removed) == (0, 0, 0)
        assert not rep2.files_changed
        assert rep2.up_to_date is True

        # Adding a new dep after emptying works cleanly
        put(req, "fastapi>=0.110\n", t2)
        rep3 = update_project(proj, "app", DEFAULT_IGNORE, gateway=gw, registry=reg)
        assert rep3.facts_added == 1
        assert mesh.recall(subject="project:app/dep.main:fastapi", intent="current")["primary_beliefs"][0]["value"] == ">=0.110"
    finally:
        mesh.close()
