"""End-to-end tests for P3 real-world audit fixes:
- Track 1: polyglot file-mention regex in context/builder.py, payload['cwd'] in PreCompact/Stop hooks,
           brief.py default agent_id, SERVER_INSTRUCTIONS, and SKILL.md polish.
- Track 2: Go (go.mod) & Rust (Cargo.toml) manifest scanners + predicate/profile integration.
- Track 3: remember_note(ttl_days=...) + memorymesh prune CLI (including mixed-episode safety).
"""

from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from memorymesh.capture.hooks import brief, pre_compact, stop
from memorymesh.cli import main as cli_main
from memorymesh.cli_prune import run_prune
from memorymesh.context.builder import _FILE_MENTION_RE
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import SourceClass
from memorymesh.mcp_server.server import SERVER_INSTRUCTIONS, create_mcp_server
from memorymesh.scan.init import InitOptions, init_project
from memorymesh.scan.model import ScanCtx, ScanError
from memorymesh.scan.scanners.cargo_toml import is_cargo_toml, scan_cargo_toml
from memorymesh.scan.scanners.go_mod import is_go_mod, scan_go_mod

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestTrack1HooksContextAndSkill:
    @pytest.mark.parametrize(
        "query,expected",
        [
            ("fix context/builder.py", ["context/builder.py"]),
            ("check ./src/App.tsx and ../lib/util.mjs", ["./src/App.tsx", "../lib/util.mjs"]),
            ("edit /abs/path/main.go:42", ["/abs/path/main.go"]),
            ("refactor crates/core/src/lib.rs, plus app.js.", ["crates/core/src/lib.rs", "app.js"]),
            ("update auth.test.ts and Button.jsx", ["auth.test.ts", "Button.jsx"]),
        ],
    )
    def test_polyglot_file_mention_regex_positive(self, query: str, expected: list[str]) -> None:
        assert _FILE_MENTION_RE.findall(query) == expected

    @pytest.mark.parametrize(
        "query",
        [
            "let's go check the rs flag and py script",
            "bare .py .ts .go .rs",
            "excluded foo.pyc package.json app.py.bak",
            "url https://example.com/static/app.js",
            "email user@domain.py",
        ],
    )
    def test_polyglot_file_mention_regex_negative(self, query: str) -> None:
        assert _FILE_MENTION_RE.findall(query) == []

    def test_pre_compact_and_stop_honor_payload_cwd(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proj = tmp_path / "project"
        proj.mkdir()
        other = tmp_path / "other"
        other.mkdir()
        monkeypatch.chdir(other)

        ws = SimpleNamespace(mm_dir=proj / ".memorymesh")
        db_path = str(ws.mm_dir / "memory.db")

        monkeypatch.setattr(
            pre_compact,
            "resolve_hook_context",
            lambda payload: (pre_compact.resolve_hook_cwd(payload), ws, db_path),
        )
        assert pre_compact.resolve_hook_cwd({"cwd": str(proj)}) == proj.resolve()
        assert pre_compact.resolve_hook_cwd({"cwd": str(tmp_path / "missing")}) == other.resolve()

        cli_mock = MagicMock(return_value=0)
        import memorymesh.cli as cli_mod

        monkeypatch.setattr(cli_mod, "main", cli_mock)

        payload = {
            "cwd": str(proj),
            "session_id": "sess-99",
            "transcript_path": "/tmp/fake-transcript.jsonl",
        }
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        assert pre_compact.main() == 0
        cli_mock.assert_called_once_with(
            ["capture", "--db", db_path, "--session", "sess-99", "--transcript", "/tmp/fake-transcript.jsonl"]
        )

        # Verify stop.py parses stdin once and passes same db_path + ws_mm_dir to auto_sync
        sync_mock = MagicMock(return_value={"status": "ok"})
        import memorymesh.sync.auto as auto_mod

        monkeypatch.setattr(auto_mod, "auto_sync", sync_mock)
        monkeypatch.setattr(stop, "resolve_hook_context", lambda p: (proj.resolve(), ws, db_path))
        monkeypatch.setattr(stop, "run_pre_compact", MagicMock(return_value=0))
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        assert stop.main() == 0
        assert sync_mock.call_count == 1
        assert sync_mock.call_args.args[0] == db_path
        assert sync_mock.call_args.kwargs["direction"] == "push"
        assert sync_mock.call_args.kwargs["ws_mm_dir"] == ws.mm_dir

    def test_brief_default_agent_and_server_instructions_and_skill(self) -> None:
        brief_src = (REPO_ROOT / "capture" / "hooks" / "brief.py").read_text(encoding="utf-8")
        assert "claude-code@local" in brief_src
        assert "claude-code@laptop" not in brief_src

        lines = SERVER_INSTRUCTIONS.splitlines()
        assert len(lines) == 5
        lower = SERVER_INSTRUCTIONS.lower()
        for kw in ("get_context", "impact(file_path=", "disputed", "remember_note", "secret"):
            assert kw in lower

        skill = (REPO_ROOT / "integrations" / "skill" / "SKILL.md").read_text(encoding="utf-8")
        assert "Always include an accurate `quote`" not in skill
        assert "include_codebase=False" in skill
        assert "ttl_days=None" in skill
        assert "Codex, Cursor, Gemini CLI" in skill


class TestTrack2GoAndRustScanners:
    def test_go_mod_scanner_root_and_subdir(self) -> None:
        assert is_go_mod("go.mod")
        assert is_go_mod("services/go.mod")
        assert not is_go_mod("a/b/c/go.mod")

        text = """\
module github.com/acme/payments

go 1.22
toolchain go1.22.4

require github.com/pkg/errors v0.9.1

require (
    github.com/gin-gonic/gin v1.10.0
    golang.org/x/sys v0.18.0 // indirect
)
"""
        findings = scan_go_mod(text, ScanCtx("proj", "go.mod"))
        by_pred = {(f.local, f.predicate): f.value for f in findings}
        assert by_pred[("", "project_name")] == "github.com/acme/payments"
        assert by_pred[("", "go_version")] == "1.22"
        assert by_pred[("", "go_toolchain")] == "go1.22.4"
        assert any("gin" in k[0] and v == "v1.10.0" for k, v in by_pred.items())
        assert any("errors" in k[0] and v == "v0.9.1" for k, v in by_pred.items())
        # Indirect dependency skipped
        assert not any("sys" in k[0] for k in by_pred)

        # Monorepo subdir omits project_name and prefixes subject
        sub_findings = scan_go_mod(text, ScanCtx("proj", "worker/go.mod"))
        assert not any(f.predicate == "project_name" for f in sub_findings)
        assert any(f.local == "worker" and f.predicate == "go_version" for f in sub_findings)

    def test_cargo_toml_scanner_and_invalid_toml(self, tmp_path: Path) -> None:
        assert is_cargo_toml("Cargo.toml")
        assert is_cargo_toml("crates/Cargo.toml")
        assert not is_cargo_toml("a/b/c/Cargo.toml")

        text = """\
[package]
name = "mesh-core"
version = "0.4.2"
edition = "2021"
rust-version = "1.78"
license = "MIT"

[dependencies]
serde = { version = "1.0", features = ["derive"] }
local_util = { path = "../util" }
tokio = { workspace = true }

[dev-dependencies]
tempfile = "3.10"

[workspace.dependencies]
anyhow = "1.0.86"
"""
        findings = scan_cargo_toml(text, ScanCtx("proj", "Cargo.toml"))
        by_pred = {(f.local, f.predicate): f.value for f in findings}
        assert by_pred[("", "project_name")] == "mesh-core"
        assert by_pred[("", "project_version")] == "0.4.2"
        assert by_pred[("", "license")] == "MIT"
        assert by_pred[("", "rust_edition")] == "2021"
        assert by_pred[("", "rust_requires")] == "1.78"
        assert any("serde" in k[0] and v == "1.0" for k, v in by_pred.items())
        assert any("local-util" in k[0] and v == "path:../util" for k, v in by_pred.items())
        assert any("tokio" in k[0] and v == "workspace" for k, v in by_pred.items())
        assert any("anyhow" in k[0] and v == "1.0.86" for k, v in by_pred.items())

        with pytest.raises(ScanError):
            scan_cargo_toml("[package\nname = ", ScanCtx("proj", "Cargo.toml"))

        # End-to-end init_project on a Rust repo picks up Cargo.toml automatically
        rust_repo = tmp_path / "rust_svc"
        rust_repo.mkdir()
        (rust_repo / "Cargo.toml").write_text(text, encoding="utf-8")
        rep = init_project(InitOptions(path=rust_repo, git_history=0))
        assert rep.claims_written >= 5


class TestTrack3TTLAndPruneCLI:
    def test_remember_note_ttl_days_sets_valid_to_and_validates(self, tmp_path: Path) -> None:
        srv, mm = create_mcp_server(db_path=str(tmp_path / "ttl.db"), agent_id="claude-code@local", profile="core")
        try:
            tools = {t.name: t for t in srv._tool_manager.list_tools()}
            note_fn = tools["remember_note"].fn

            ok = note_fn(note="Temporary migration branch uses shadow table", subject="service:db", predicate="migration_note", ttl_days=7)
            assert "error" not in ok
            facts = [f for f in mm.store.list_facts() if f.get("status") == "ACTIVE"]
            assert len(facts) == 1
            assert (facts[0].get("context") or {}).get("expires_at") is not None

            for bad_ttl in (0, -3, True, False):
                err = note_fn(note="Invalid ttl test", subject="service:db", predicate="x", ttl_days=bad_ttl)
                assert err.get("error") == "invalid_argument"
        finally:
            mm.close()

    def test_prune_expires_past_facts_and_preserves_future_and_none(self, tmp_path: Path, capsys) -> None:
        db = str(tmp_path / "prune.db")
        mm = MemoryMesh(db_path=db)
        try:
            mm.remember(
                subject="service:api",
                predicate="temp_flag",
                value="on",
                quote="Temp flag on",
                source_class=SourceClass.AUTHORITATIVE_USER,
                context={"expires_at": "2026-06-01T00:00:00Z"},
            )
            mm.remember(
                subject="service:api",
                predicate="future_flag",
                value="beta",
                quote="Future flag beta",
                source_class=SourceClass.AUTHORITATIVE_USER,
                context={"expires_at": "2099-01-01T00:00:00Z"},
            )
            mm.remember(
                subject="service:api",
                predicate="database",
                value="PostgreSQL",
                quote="Permanent DB choice",
                source_class=SourceClass.AUTHORITATIVE_USER,
            )
        finally:
            mm.close()

        cutoff = datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc)
        dry = run_prune(tmp_path, db_path=db, dry_run=True, now=cutoff)
        assert dry["checked"] == 3
        assert dry["expired_count"] == 1
        assert dry["pruned_count"] == 0

        rc = cli_main(["prune", "--db", db, "--json"])
        assert rc == 0
        out = json.loads(capsys.readouterr().out)
        assert out["expired_count"] == 1
        assert out["pruned_count"] == 1

        # Second run finds 0 expired active facts and permanent/future facts remain ACTIVE
        mm2 = MemoryMesh(db_path=db)
        try:
            active_preds = {f["predicate"] for f in mm2.store.list_facts() if f["status"] == "ACTIVE"}
            assert not any("temp_flag" in pred for pred in active_preds)
            assert any("future_flag" in pred for pred in active_preds)
            assert "database" in active_preds
        finally:
            mm2.close()
