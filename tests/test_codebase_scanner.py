"""Tests for CodebaseScanner discovery, exclusions, secret protection, and incremental hashing."""

from __future__ import annotations

from pathlib import Path

from memorymesh.codebase.scanner import CodebaseScanner


def test_scanner_excludes_sensitive_ignored_and_default_dirs(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("def hello():\n    return 'ok'\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\nSome docs\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]\nname='demo'\nversion='0.1.0'\n", encoding="utf-8")

    # Sensitive files that must never be indexed
    (tmp_path / ".env").write_text("API_KEY=supersecret\n", encoding="utf-8")
    (tmp_path / ".env.prod").write_text("DB_PASS=secret\n", encoding="utf-8")
    (tmp_path / "app" / "server.pem").write_text("PEM DATA", encoding="utf-8")
    (tmp_path / "app" / "credentials_prod.py").write_text("TOKEN='abc'\n", encoding="utf-8")

    # Default excluded directories (like research/raw and testcase in repo)
    (tmp_path / "research" / "raw").mkdir(parents=True)
    (tmp_path / "research" / "raw" / "paper_notes.md").write_text("# Ignore me\n", encoding="utf-8")
    (tmp_path / "testcase").mkdir()
    (tmp_path / "testcase" / "sample.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / ".venv" / "lib").mkdir(parents=True)
    (tmp_path / ".venv" / "lib" / "dep.py").write_text("y = 2\n", encoding="utf-8")

    # Custom .memorymeshignore pattern
    (tmp_path / ".memorymeshignore").write_text("*.generated.py\ngenerated_dir/\n", encoding="utf-8")
    (tmp_path / "app" / "schema.generated.py").write_text("z = 3\n", encoding="utf-8")
    (tmp_path / "generated_dir").mkdir()
    (tmp_path / "generated_dir" / "out.py").write_text("k = 4\n", encoding="utf-8")

    # Binary file containing null bytes
    (tmp_path / "app" / "bin.py").write_bytes(b"abc\x00\x01\x02def")

    scanner = CodebaseScanner()
    res = scanner.scan(tmp_path)

    added_paths = {sf.rel_path for sf in res.added}
    assert added_paths == {"README.md", "app/main.py", "pyproject.toml"}
    assert ".env" in res.skipped_sensitive
    assert ".env.prod" in res.skipped_sensitive
    assert "app/server.pem" in res.skipped_sensitive
    assert "app/credentials_prod.py" in res.skipped_sensitive
    assert "app/bin.py" in res.skipped_oversized_or_binary


def test_scanner_incremental_added_unchanged_modified_deleted(tmp_path: Path) -> None:
    f1 = tmp_path / "a.py"
    f2 = tmp_path / "b.py"
    f1.write_text("def a(): return 1\n", encoding="utf-8")
    f2.write_text("def b(): return 2\n", encoding="utf-8")

    scanner = CodebaseScanner()
    first = scanner.scan(tmp_path)
    assert {sf.rel_path for sf in first.added} == {"a.py", "b.py"}

    manifest = [
        {
            "rel_path": sf.rel_path,
            "file_sha256": sf.sha256,
            "mtime_ns": sf.mtime_ns,
            "size_bytes": sf.size_bytes,
            "status": "active",
        }
        for sf in first.added
    ]

    # Modify a.py, remove b.py, add c.py
    f1.write_text("def a(): return 100\n", encoding="utf-8")
    f2.unlink()
    f3 = tmp_path / "c.py"
    f3.write_text("def c(): return 3\n", encoding="utf-8")

    second = scanner.scan(tmp_path, manifest_rows=manifest)
    assert [sf.rel_path for sf in second.added] == ["c.py"]
    assert [sf.rel_path for sf in second.modified] == ["a.py"]
    assert second.deleted == ["b.py"]
