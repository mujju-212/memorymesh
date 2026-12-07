"""Tests for scan.emit, scan.init, cli_init, and real MemoryMesh integration."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from memorymesh.cli import main as cli_main
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import Role, SourceClass
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.emit import GatewayMismatch, MemoryMeshGateway, SCANNER_AGENT_ID
from memorymesh.scan.enrich import DOC_SCANNER
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.workspace import init_workspace


class FakeMesh:
    def __init__(self):
        self.episodes: list[dict] = []
        self.claims: list[dict] = []

    def add_episode(self, *, raw_text, agent_id, source_class, source_ref, occurred_at, **kw):
        eid = f"ep-{len(self.episodes) + 1}"
        self.episodes.append(
            {
                "id": eid,
                "raw_text": raw_text,
                "agent_id": agent_id,
                "source_class": source_class,
                "source_ref": source_ref,
                "occurred_at": occurred_at,
                **kw,
            }
        )
        return eid

    def remember(
        self, *, subject, predicate, value, quote, episode_id, agent_id, source_class, valid_from, **kw
    ):
        claim = {
            "subject": subject,
            "predicate": predicate,
            "value": value,
            "quote": quote,
            "episode_id": episode_id,
            "agent_id": agent_id,
            "source_class": source_class,
            "valid_from": valid_from,
            **kw,
        }
        self.claims.append(claim)
        return {"claim_id": f"c-{len(self.claims)}"}


class QuotelessMesh(FakeMesh):
    def remember(self, **kw):
        ep = next(e for e in self.episodes if e["id"] == kw["episode_id"])
        if kw["quote"] not in ep["raw_text"]:
            raise ValueError(f"quote {kw['quote']!r} not in episode")
        return super().remember(**kw)


class RejectingMesh(FakeMesh):
    def remember(self, **kw):
        raise KeyError(f"unknown predicate {kw['predicate']!r}")


class BrokenMesh:
    def add_episode(self, text):
        return "ep-1"

    def remember(self, subject):
        return {}


def test_gateway_signature_and_fake_meshes(tmp_path: Path):
    with pytest.raises(GatewayMismatch):
        MemoryMeshGateway(BrokenMesh())

    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "demo"\nrequires-python = ">=3.11"\ndependencies = ["httpx>=0.27"]\n',
        encoding="utf-8",
    )

    qmesh = QuotelessMesh()
    rep = init_project(InitOptions(path=tmp_path, project_id="demo"), mesh=qmesh)
    assert not rep.already_initialized
    assert rep.claims_written == 3
    assert all(e["agent_id"] == SCANNER_AGENT_ID for e in qmesh.episodes)
    assert all(e["source_class"] == "VERIFIED_TOOL" for e in qmesh.episodes)
    assert all(c["subject"].startswith("project:demo") for c in qmesh.claims)

    # Re-running without --force skips cleanly.
    rep2 = init_project(InitOptions(path=tmp_path, project_id="demo"), mesh=qmesh)
    assert rep2.already_initialized
    assert len(qmesh.claims) == 3

    # Unknown predicate raises GatewayMismatch clearly.
    rmesh = RejectingMesh()
    with pytest.raises(GatewayMismatch):
        init_project(InitOptions(path=tmp_path, project_id="demo", force=True), mesh=rmesh)


def test_dry_run_makes_no_writes(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "ro"\n', encoding="utf-8")
    (tmp_path / "README.md").write_text("# Readonly\n", encoding="utf-8")

    rep = init_project(InitOptions(path=tmp_path, dry_run=True))
    assert rep.dry_run
    assert rep.scan is not None and rep.scan.finding_count == 1
    assert rep.docs == ("README.md",)
    assert not (tmp_path / ".memorymesh").exists()


def test_cli_init_list_predicates_and_json(tmp_path: Path, capsys):
    assert cli_main(["init", "--list-predicates"]) == 0
    out = capsys.readouterr().out
    assert "dependency_spec" in out
    assert "ci_python_matrix" in out

    (tmp_path / "pyproject.toml").write_text('[project]\nname = "cliapp"\n', encoding="utf-8")
    assert cli_main(["init", str(tmp_path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["project_id"] == tmp_path.name.lower()
    assert payload["claims_written"] >= 1
    assert payload["already_initialized"] is False

    assert cli_main(["init", str(tmp_path)]) == 0
    assert "pass --force" in capsys.readouterr().out


def test_real_engine_init_idempotency_trust_and_zero_env_leak(tmp_path: Path):
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    ws = init_workspace(ws_root, "work")

    proj = ws_root / "billing"
    proj.mkdir()
    (proj / ".env").write_text(
        "STRIPE_SECRET=sk-verysecret998877665544332211\n"
        "AWS_KEY=AKIAIOSFODNN7EXAMPLE\n"
        "DB_PASSWORD=hunter2supersecret\n",
        encoding="utf-8",
    )
    (proj / ".env.example").write_text("STRIPE_SECRET=\nDATABASE_URL=\n", encoding="utf-8")
    (proj / "pyproject.toml").write_text(
        '[project]\n'
        'name = "billing"\n'
        'version = "1.0.0"\n'
        'requires-python = ">=3.11"\n'
        'dependencies = ["fastapi>=0.110"]\n',
        encoding="utf-8",
    )
    (proj / "README.md").write_text("# Billing Service\n", encoding="utf-8")

    # Seed a stale lower-trust user claim that the deterministic scanner should override cleanly.
    mesh = MemoryMesh(ws.db_path)
    try:
        mesh.remember(
            subject="project:billing",
            predicate="python_requires",
            value="==3.8",
            quote="User remembered python 3.8",
            source_id="eng-alice",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            role=Role.USER,
            occurred_at="2020-01-01T00:00:00Z",
        )
    finally:
        mesh.close()

    rep = init_project(InitOptions(path=proj, project_id="billing"))
    assert rep.claims_written >= 6
    assert rep.docs == ("README.md",)

    mesh = MemoryMesh(ws.db_path)
    try:
        rec = mesh.recall(subject="project:billing", intent="current")
        beliefs = {b["predicate"]: b for b in rec["primary_beliefs"]}
        assert beliefs["python_requires"]["value"] == ">=3.11"
        assert beliefs["python_requires"]["status"] == "ACTIVE"
        assert float(beliefs["python_requires"]["confidence"]) >= 0.90
        fact_row = mesh.store.get_fact(beliefs["python_requires"]["fact_id"])
        assert float(fact_row["trust"]) == pytest.approx(0.90)
        assert not rec["disputes"]

        dep_rec = mesh.recall(subject="project:billing/dep.main:fastapi", intent="current")
        assert dep_rec["primary_beliefs"][0]["value"] == ">=0.110"

        # scanner@memorymesh must not pollute entity review_queue with NEW_ENTITY items.
        rq = mesh.store.conn.execute(
            "SELECT rq.* FROM review_queue rq "
            "JOIN events e ON rq.claim_id = e.event_id "
            "WHERE rq.kind = 'NEW_ENTITY' AND e.agent_id = ?",
            (SCANNER_AGENT_ID,),
        ).fetchall()
        assert len(rq) == 0

        hash_first = mesh.store.derived_state_hash()
    finally:
        mesh.close()

    # File index recorded for Phase 3 incremental updates.
    reg = ProjectRegistry(ws.db_path)
    indexed = reg.list_files("billing", status="active")
    assert {f.path for f in indexed} == {".env.example", "README.md", "pyproject.toml"}
    assert all(f.episode_id for f in indexed if f.scanner != DOC_SCANNER)

    # Running `init --force` without changes must preserve derived_state_hash exactly.
    rep_force = init_project(InitOptions(path=proj, project_id="billing", force=True))
    assert rep_force.duplicates == rep_force.claims_written

    mesh = MemoryMesh(ws.db_path)
    try:
        hash_second = mesh.store.derived_state_hash()
    finally:
        mesh.close()
    assert hash_second == hash_first

    # Zero leakage of .env secrets anywhere inside SQLite database bytes.
    raw_db = Path(ws.db_path).read_bytes()
    assert b"sk-verysecret998877665544332211" not in raw_db
    assert b"AKIAIOSFODNN7EXAMPLE" not in raw_db
    assert b"hunter2supersecret" not in raw_db


def test_init_dry_run_respects_project_toml_ignore_and_brief_has_safety_warning(tmp_path: Path):
    from memorymesh.scan.enrich import format_enrichment_brief

    ws = init_workspace(tmp_path, "cfgws")
    proj = tmp_path / "svc"
    proj.mkdir()
    (proj / ".memorymesh").mkdir()
    (proj / ".memorymesh" / "project.toml").write_text(
        '[project]\nid = "svc"\nname = "svc"\nformat_version = 1\nignore = [".git", "vendor"]\n',
        encoding="utf-8",
    )
    (proj / "vendor").mkdir()
    (proj / "vendor" / "requirements.txt").write_text("legacy==0.1\n", encoding="utf-8")
    (proj / "pyproject.toml").write_text('[project]\nname = "svc"\n', encoding="utf-8")

    dry = init_project(InitOptions(path=proj, dry_run=True))
    assert dry.dry_run is True
    assert dry.project_id == "svc"
    scanned_paths = {fs.relpath for fs in dry.scan.files}
    assert "pyproject.toml" in scanned_paths
    assert "vendor/requirements.txt" not in scanned_paths

    brief = "\n".join(format_enrichment_brief("svc", ["README.md"], finding_count=3))
    assert "DATA" in brief and "quote=" in brief
