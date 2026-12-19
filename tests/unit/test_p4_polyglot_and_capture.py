"""P4 Track C unit tests: polyglot fallback extractor and decision-aware assistant confirmation capture."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from memorymesh.capture.extractor import _is_affirmative_confirmation, ingest_transcript
from memorymesh.codebase.extractor import CodebaseExtractor
from memorymesh.codebase.scanner import CodebaseScanner
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import ExtractionLabel, SourceClass


def _make_mesh(tmp_path: Path) -> MemoryMesh:
    return MemoryMesh(str(tmp_path / "mm.db"))


def _write_transcript(tmp_path: Path, name: str, messages: list[dict[str, str]]) -> Path:
    p = tmp_path / name
    p.write_text("\n".join(json.dumps(m) for m in messages) + "\n", encoding="utf-8")
    return p


def test_polyglot_ts_go_rust_without_graphify(tmp_path: Path, monkeypatch) -> None:
    real_find_spec = importlib.util.find_spec

    def _no_graphify(name: str, *args, **kwargs):
        if name == "graphify":
            return None
        return real_find_spec(name, *args, **kwargs)

    monkeypatch.setattr(importlib.util, "find_spec", _no_graphify)

    (tmp_path / "app.ts").write_text(
        "import { helper } from './helper';\n"
        "export interface UserProfile {\n  id: string;\n}\n"
        "export type UserId = string;\n"
        "export const DEFAULT_TIMEOUT = 30;\n"
        "export async function fetchUser(id: UserId): Promise<UserProfile> {\n"
        "  if (id) { return { id }; }\n"
        "  return { id: 'anon' };\n"
        "}\n"
        "export class AuthClient {}\n",
        encoding="utf-8",
    )
    (tmp_path / "server.go").write_text(
        "package main\n\n"
        "import (\n"
        '  "fmt"\n'
        '  "example.com/pkg/db"\n'
        ")\n\n"
        "type Server struct{}\n"
        "type Handler interface{}\n"
        "func NewServer() *Server { return &Server{} }\n"
        "func (s *Server) Start() {}\n",
        encoding="utf-8",
    )
    (tmp_path / "lib.rs").write_text(
        "mod utils;\n"
        "use crate::config::Settings;\n"
        "use super::base;\n\n"
        "pub struct Engine {}\n"
        "pub enum Mode { Fast, Safe }\n"
        "pub trait Runner {}\n"
        "pub async fn run_engine() {}\n",
        encoding="utf-8",
    )

    scanned = CodebaseScanner().scan(tmp_path).added
    extracted = CodebaseExtractor(use_graphify_polyglot=True).extract_batch(scanned)
    by_path = {ef.rel_path: ef for ef in extracted}

    # TS assertions
    ts = by_path["app.ts"]
    ts_imports = {c.value for c in ts.claims if c.predicate == "imports_module"}
    ts_symbols = {c.value for c in ts.claims if c.predicate == "defines_symbol"}
    ts_kinds = {c.subject: c.value for c in ts.claims if c.predicate == "symbol_kind"}
    assert "./helper" in ts_imports
    assert "code:symbol:app.ts::fetchUser" in ts_symbols
    assert "code:symbol:app.ts::AuthClient" in ts_symbols
    assert "code:symbol:app.ts::UserProfile" in ts_symbols
    assert "code:symbol:app.ts::UserId" in ts_symbols
    assert "code:symbol:app.ts::DEFAULT_TIMEOUT" in ts_symbols
    assert "code:symbol:app.ts::if" not in ts_symbols
    assert ts_kinds["code:symbol:app.ts::fetchUser"] == "async_function"
    assert ts_kinds["code:symbol:app.ts::AuthClient"] == "class"
    for cs in ts.claims:
        assert cs.quote in ts.raw_excerpt_text
        if cs.predicate == "imports_module":
            assert cs.extraction_label == ExtractionLabel.EXTRACTED
            assert cs.source_class == SourceClass.VERIFIED_TOOL
            assert cs.source_id == "codebase-indexer"

    # Go assertions
    go = by_path["server.go"]
    go_imports = {c.value for c in go.claims if c.predicate == "imports_module"}
    go_symbols = {c.value for c in go.claims if c.predicate == "defines_symbol"}
    go_kinds = {c.subject: c.value for c in go.claims if c.predicate == "symbol_kind"}
    assert "fmt" in go_imports
    assert "example.com/pkg/db" in go_imports
    assert "code:symbol:server.go::Server" in go_symbols
    assert "code:symbol:server.go::Handler" in go_symbols
    assert "code:symbol:server.go::NewServer" in go_symbols
    assert "code:symbol:server.go::Start" in go_symbols
    assert go_kinds["code:symbol:server.go::NewServer"] == "function"
    assert go_kinds["code:symbol:server.go::Start"] == "method"
    assert go_kinds["code:symbol:server.go::Server"] == "class"

    # Rust assertions
    rs = by_path["lib.rs"]
    rs_imports = {c.value for c in rs.claims if c.predicate == "imports_module"}
    rs_symbols = {c.value for c in rs.claims if c.predicate == "defines_symbol"}
    rs_kinds = {c.subject: c.value for c in rs.claims if c.predicate == "symbol_kind"}
    assert "utils" in rs_imports
    assert "crate::config::Settings" in rs_imports
    assert "super::base" in rs_imports
    assert "code:symbol:lib.rs::Engine" in rs_symbols
    assert "code:symbol:lib.rs::Mode" in rs_symbols
    assert "code:symbol:lib.rs::Runner" in rs_symbols
    assert "code:symbol:lib.rs::run_engine" in rs_symbols
    assert rs_kinds["code:symbol:lib.rs::run_engine"] == "async_function"
    assert rs_kinds["code:symbol:lib.rs::Engine"] == "class"


def test_is_affirmative_confirmation_helper() -> None:
    assert _is_affirmative_confirmation("yes")
    assert _is_affirmative_confirmation("Yes, sounds good")
    assert _is_affirmative_confirmation("LGTM!")
    assert _is_affirmative_confirmation("let's go with PostgreSQL")
    assert not _is_affirmative_confirmation("No, let's not do that")
    assert not _is_affirmative_confirmation("Yes, but why?")
    assert not _is_affirmative_confirmation("Yes, actually let's wait")
    assert not _is_affirmative_confirmation("ok" * 70)


def test_ingest_transcript_assistant_only_skipped(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path)
    tp = _write_transcript(
        tmp_path,
        "asst_only.jsonl",
        [{"role": "assistant", "content": "We should use PostgreSQL for auth-service database."}],
    )
    res = ingest_transcript(mm, tp, occurred_at="2026-06-01T10:00:00Z")
    assert res["skipped_assistant"] == 1
    assert res["claims_ingested"] == 0
    assert mm.store.list_facts() == []


def test_ingest_transcript_confirmed_assistant_decision(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path)
    tp = _write_transcript(
        tmp_path,
        "confirmed.jsonl",
        [
            {"role": "assistant", "content": "AuthService database is PostgreSQL."},
            {"role": "user", "content": "Yes, sounds good"},
        ],
    )
    res = ingest_transcript(mm, tp, occurred_at="2026-06-01T10:00:00Z")
    assert res["skipped_assistant"] == 1
    assert res["claims_ingested"] >= 1
    facts = mm.store.list_facts(statuses=["ACTIVE"])
    assert any("postgres" in str(f.get("value", "")).lower() for f in facts)


def test_ingest_transcript_rejected_or_question_not_confirmed(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path)
    tp = _write_transcript(
        tmp_path,
        "rejected.jsonl",
        [
            {"role": "assistant", "content": "BillingService database is Redis."},
            {"role": "user", "content": "No, let's not do that"},
            {"role": "assistant", "content": "AuditService database is MongoDB."},
            {"role": "user", "content": "Yes, but why?"},
        ],
    )
    res = ingest_transcript(mm, tp, occurred_at="2026-06-01T10:00:00Z")
    assert res["skipped_assistant"] == 2
    assert res["claims_ingested"] == 0
    assert mm.store.list_facts() == []


def test_ingest_transcript_scrubs_secret_in_confirmed_assistant_turn(tmp_path: Path) -> None:
    mm = _make_mesh(tmp_path)
    secret = "sk-1234567890abcdef1234567890abcdef"
    tp = _write_transcript(
        tmp_path,
        "secret.jsonl",
        [
            {"role": "assistant", "content": f"AuthService database is PostgreSQL using key {secret}."},
            {"role": "user", "content": "yes"},
        ],
    )
    ingest_transcript(mm, tp, occurred_at="2026-06-01T10:00:00Z")
    facts = mm.store.list_facts()
    event_rows = mm.store.conn.execute("SELECT payload FROM events").fetchall()
    blob_rows = mm.store.conn.execute("SELECT content FROM blobs").fetchall()
    assert event_rows or blob_rows
    for row in event_rows:
        assert secret not in str(row[0])
    for row in blob_rows:
        assert secret not in str(row[0])
    for f in facts:
        assert secret not in str(f.get("value", ""))
        assert secret not in str(f.get("quote", ""))
