"""Unit tests for MemoryMesh P5 Track 1 audit fixes."""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from memorymesh.codegraph.polyglot import (
    extract_rust_targets,
    load_ts_path_aliases,
    resolve_go_targets,
    resolve_js_target,
)
from memorymesh.core.engine import MemoryMesh
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.model import ScanCtx
from memorymesh.scan.scanners.cargo_toml import is_cargo_toml, scan_cargo_toml
from memorymesh.scan.scanners.go_mod import is_go_mod, scan_go_mod
from memorymesh.scan.verify import verify_project
from memorymesh.web_api import mount_web_ui


def test_web_api_fallback_returns_html_without_name_error(tmp_path: Path) -> None:
    empty_static = tmp_path / "missing_static"
    app = FastAPI()
    mm = MemoryMesh(db_path=":memory:")
    try:
        mount_web_ui(app, mm, ":memory:", static_dir=empty_static)
        tc = TestClient(app)
        resp = tc.get("/")
        assert resp.status_code == 200
        assert "text/html" in resp.headers.get("content-type", "")
        assert "MemoryMesh API is running" in resp.text
    finally:
        mm.close()


def test_verify_go_and_rust_zero_untracked_drift(tmp_path: Path) -> None:
    go_repo = tmp_path / "go_repo"
    go_repo.mkdir()
    (go_repo / "go.mod").write_text(
        "module github.com/acme/demo\n\ngo 1.22\ntoolchain go1.22.1\n\n"
        "require ( github.com/pkg/errors v0.9.1 )\n",
        encoding="utf-8",
    )
    go_db = tmp_path / "go.db"
    init_project(InitOptions(path=go_repo, project_id="gorepo", init_workspace_if_missing=True, db_path=go_db))
    mm_go = MemoryMesh(db_path=str(go_db))
    try:
        report = verify_project(go_repo, "gorepo", mm_go)
        untracked = [d for d in report.drifts if d.kind == "UNTRACKED"]
        assert untracked == [], f"Unexpected Go UNTRACKED drift: {untracked}"
    finally:
        mm_go.close()

    rust_repo = tmp_path / "rust_repo"
    rust_repo.mkdir()
    (rust_repo / "Cargo.toml").write_text(
        '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\nrust-version = "1.75"\n\n'
        '[dependencies]\nserde = "1.0"\n',
        encoding="utf-8",
    )
    rust_db = tmp_path / "rust.db"
    init_project(InitOptions(path=rust_repo, project_id="rustrepo", init_workspace_if_missing=True, db_path=rust_db))
    mm_rs = MemoryMesh(db_path=str(rust_db))
    try:
        report = verify_project(rust_repo, "rustrepo", mm_rs)
        untracked = [d for d in report.drifts if d.kind == "UNTRACKED"]
        assert untracked == [], f"Unexpected Rust UNTRACKED drift: {untracked}"
    finally:
        mm_rs.close()


def test_go_mod_and_cargo_toml_depth3_and_single_line_require() -> None:
    assert is_go_mod("services/api/go.mod") is True
    assert is_go_mod("a/b/c/go.mod") is False
    assert is_cargo_toml("crates/core/Cargo.toml") is True
    assert is_cargo_toml("a/b/c/Cargo.toml") is False

    go_findings = scan_go_mod(
        "module example.com/api\ngo 1.22\nrequire ( github.com/foo/bar v1.2.3 )\n",
        ScanCtx(relpath="services/api/go.mod", project_id="mono"),
    )
    dep_vals = [(f.local, f.predicate, f.value) for f in go_findings if f.predicate == "dependency_spec"]
    assert any(v == "v1.2.3" and "services-api-go" in loc for loc, _, v in dep_vals)

    cargo_findings = scan_cargo_toml(
        '[package]\nname = "core"\nedition = "2021"\nrust-version = "1.78"\n\n[dependencies]\ntokio = "1"\n',
        ScanCtx(relpath="crates/core/Cargo.toml", project_id="mono"),
    )
    assert any(f.predicate == "rust_edition" and f.value == "2021" for f in cargo_findings)
    assert any(f.predicate == "rust_requires" and f.value == "1.78" for f in cargo_findings)
    assert any(f.predicate == "dependency_spec" and "crates-core-cargo" in f.local for f in cargo_findings)


def test_polyglot_ts_exact_alias_rust_braced_and_go_cap(tmp_path: Path) -> None:
    (tmp_path / "tsconfig.json").write_text(
        '{"compilerOptions": {"baseUrl": ".", "paths": {"@utils": ["src/utils.ts"]}}}',
        encoding="utf-8",
    )
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "utils.ts").write_text("export const x = 1;\n", encoding="utf-8")
    (tmp_path / "src" / "utils-extra.ts").write_text("export const y = 2;\n", encoding="utf-8")
    rel_set = {"tsconfig.json", "src/utils.ts", "src/utils-extra.ts", "src/app.ts"}
    ts_configs = load_ts_path_aliases(tmp_path, sorted(rel_set))

    assert resolve_js_target("src/app.ts", "@utils", rel_set, ts_configs) == "src/utils.ts"
    assert resolve_js_target("src/app.ts", "@utils-extra", rel_set, ts_configs) is None

    rust_rel_set = {"src/lib.rs", "src/foo/a.rs", "src/foo/b.rs", "src/foo/mod.rs"}
    rust_targets = extract_rust_targets("src/lib.rs", "use crate::foo::{a, b};\n", rust_rel_set)
    assert "src/foo/a.rs" in rust_targets
    assert "src/foo/b.rs" in rust_targets

    many_go = [f"pkg/big/f{i:02d}.go" for i in range(15)] + ["pkg/big/big.go"]
    go_targets = resolve_go_targets(
        "example.com/app/pkg/big",
        [("", "example.com/app")],
        {"pkg/big": many_go},
    )
    assert len(go_targets) == 8
    assert go_targets[0] == "pkg/big/big.go"


def test_init_project_include_codebase_runs_when_already_initialized(tmp_path: Path) -> None:
    repo = tmp_path / "reinit_repo"
    repo.mkdir()
    (repo / "app.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    (repo / "pyproject.toml").write_text('[project]\nname = "reinit"\nversion = "0.1.0"\n', encoding="utf-8")
    db_path = tmp_path / "memory.db"

    first = init_project(
        InitOptions(
            path=repo,
            project_id="reinit",
            init_workspace_if_missing=True,
            db_path=db_path,
            include_codebase=False,
        )
    )
    assert first.already_initialized is False
    assert first.codebase_summary is None

    second = init_project(
        InitOptions(
            path=repo,
            project_id="reinit",
            db_path=db_path,
            include_codebase=True,
            force=False,
        )
    )
    assert second.already_initialized is False
    assert second.codebase_summary is not None
    assert second.codebase_summary.get("files_added", 0) >= 1


def test_cloud_api_push_pull_alignment() -> None:
    import memorymesh.api.index as cloud_api
    from memorymesh.core.config_loader import load_policy_config
    from memorymesh.core.engine import SourceClass
    from memorymesh.core.events import iso_utc
    from tests.test_cloud_sync_e2e import _InMemoryCloudStore

    store = _InMemoryCloudStore()
    prev_cloud = cloud_api._cloud
    cloud_api._cloud = store
    mm = MemoryMesh(db_path=":memory:")
    try:
        tc = TestClient(cloud_api.app)
        tok = tc.post(
            "/api/tokens",
            json={"label": "Test"},
            headers={"Authorization": "Bearer valid_jwt_user1"},
        ).json()["token"]
        hdrs = {"Authorization": f"Bearer {tok}"}

        raw = "Hello cloud sync!"
        sc = list(SourceClass)[0].value
        mm.add_episode(source_id="s1", source_class=sc, raw_text=raw, agent_id="laptop-a")
        ev_obj = mm.store.get_events()[0]
        c_sha = ev_obj.payload["content_sha256"]
        ev_id = ev_obj.event_id
        ev = {
            "event_id": ev_id,
            "kind": ev_obj.kind.value,
            "payload": ev_obj.payload,
            "agent_id": ev_obj.agent_id,
            "recorded_at": iso_utc(ev_obj.recorded_at),
            "blobs": {c_sha: raw},
        }
        p1 = tc.post("/v1/push", json={"events": [ev]}, headers=hdrs).json()
        assert p1["ok"] is True
        assert p1["accepted"] == 1
        assert p1["accepted_ids"] == [ev_id]
        assert p1["duplicate_ids"] == []

        p2 = tc.post("/v1/push", json={"events": [ev]}, headers=hdrs).json()
        assert p2["accepted"] == 0
        assert p2["accepted_ids"] == []
        assert p2["duplicate_ids"] == [ev_id]

        pull = tc.get("/v1/pull", params={"since": "0"}, headers=hdrs).json()
        assert pull["count"] == 1
        assert pull["policy_version"] == load_policy_config().policy_version
        assert pull["blobs"].get(c_sha) == raw
        assert isinstance(pull["latest_seq"], int)
    finally:
        mm.close()
        cloud_api._cloud = prev_cloud
