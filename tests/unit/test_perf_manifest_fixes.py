"""Regression tests for graph analytics O(N) token matching, manifest extraction, and git-history summary."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.graph_analytics import analyze_graph


def test_graph_analytics_cross_entity_matching_and_speed() -> None:
    mm = MemoryMesh(":memory:")
    # Create 400 entities and 1,200 facts referencing both single-word and hyphenated entities
    mm.remember("auth-service", "framework", "FastAPI", quote="auth-service runs on FastAPI")
    mm.remember("billing_engine", "database", "PostgreSQL 17", quote="billing_engine calls auth-service")
    for i in range(400):
        ent = f"module_{i:04d}"
        mm.remember(ent, "owner", f"team_{i % 10}", quote=f"{ent} depends on billing_engine and auth-service")

    t0 = time.perf_counter()
    bundle = analyze_graph(mm.store, layer="all", include_historical=False, entity_resolver=mm._entity_resolver)
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0, f"analyze_graph took too long: {elapsed:.2f}s"

    edges = bundle.get("_edges", [])
    ref_pairs = {(e["source"], e["target"]) for e in edges if e["type"] == "REFERENCES"}
    assert ("billing_engine", "auth-service") in ref_pairs
    assert ("module_0000", "billing_engine") in ref_pairs
    assert ("module_0000", "auth-service") in ref_pairs
    mm.close()


def test_manifest_and_config_extraction(tmp_path: Path) -> None:
    # Create realistic manifests & config files modeled after NexLab & Docu-Chain
    (tmp_path / "package.json").write_text(
        '{"name": "frontend", "version": "1.0.0", "dependencies": {"next": "15.0.0", "react": "19.0.0"}}',
        encoding="utf-8",
    )
    (tmp_path / "requirements.txt").write_text(
        "# Core deps\nflask==2.3.3\ngunicorn==21.2.0\n",
        encoding="utf-8",
    )
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  db:\n    image: postgres:17-alpine\n  cache:\n    image: redis:7\n",
        encoding="utf-8",
    )
    (tmp_path / "hardhat.config.js").write_text(
        'module.exports = { solidity: "0.8.20", networks: { sepolia: { chainId: "11155111" } } };\n',
        encoding="utf-8",
    )
    (tmp_path / "config.py").write_text(
        'import os\n'
        'class Config:\n'
        '    CHAIN_ID = int(os.getenv("CHAIN_ID", "11155111"))\n'
        '    SECRET_KEY = "super-secret-must-not-extract"\n'
        'SPECS = {"python": {"image": "nexlab/python:3.12"}}\n',
        encoding="utf-8",
    )

    mm = MemoryMesh(str(tmp_path / "mm.db"))
    rep = mm.init_codebase(tmp_path)
    assert rep["files_added"] == 5
    assert rep["claims_emitted"] > 10

    facts = mm.store.list_facts()
    values_and_quotes = " ".join(f"{f['predicate']}={f['value']}" for f in facts)
    assert "next@15.0.0" in values_and_quotes
    assert "react@19.0.0" in values_and_quotes
    assert "flask==2.3.3" in values_and_quotes
    assert "db=postgres:17-alpine" in values_and_quotes
    assert "solidity=0.8.20" in values_and_quotes
    assert "Config.CHAIN_ID=11155111" in values_and_quotes
    assert "SPECS.python.image=nexlab/python:3.12" in values_and_quotes
    assert "super-secret-must-not-extract" not in values_and_quotes
    mm.close()


def test_init_codebase_git_history_aggregates_counts(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    (repo / "app.py").write_text('def hello() -> str:\n    return "v1"\n', encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    mm = MemoryMesh(str(tmp_path / "mm.db"))
    rep = mm.init_codebase(repo, git_history=5)
    assert rep["commits_replayed"] == 1
    assert rep["files_added"] >= 1
    assert rep["claims_emitted"] >= 1
    mm.close()
