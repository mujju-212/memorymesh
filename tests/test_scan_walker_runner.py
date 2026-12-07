"""Tests for walker sensitivity filters and deterministic scanner runner."""
from __future__ import annotations

import subprocess
from pathlib import Path

from memorymesh.scan.model import Finding, ScanError, Scanner
from memorymesh.scan.runner import load_scrubber, scan_project
from memorymesh.scan.walker import MAX_FILE_BYTES, is_sensitive, list_project_files
from memorymesh.workspace import DEFAULT_IGNORE, MM_DIRNAME, PROJECT_FILE


def test_is_sensitive_blocks_secrets_and_allows_examples():
    assert is_sensitive(".env")
    assert is_sensitive(".env.local")
    assert is_sensitive("config/.env.production")
    assert is_sensitive("certs/dev.pem")
    assert is_sensitive("secrets.yaml")
    assert is_sensitive("id_rsa")
    assert not is_sensitive(".env.example")
    assert not is_sensitive("config/.env.sample")


def test_walker_excludes_secrets_ignored_dirs_and_nested_projects(tmp_path: Path):
    (tmp_path / ".env").write_text("SECRET=super-secret-value\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text("DATABASE_URL=\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "root"\n', encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "requirements.txt").write_text("bad==1.0\n", encoding="utf-8")

    nested = tmp_path / "packages" / "subproj"
    (nested / MM_DIRNAME).mkdir(parents=True)
    (nested / MM_DIRNAME / PROJECT_FILE).write_text('[project]\nid = "sub"\n', encoding="utf-8")
    (nested / "requirements.txt").write_text("subpkg==1.0\n", encoding="utf-8")

    files = list_project_files(tmp_path, DEFAULT_IGNORE)
    assert files == [".env.example", "pyproject.toml"]


def test_walker_respects_gitignore_when_in_git_repo(tmp_path: Path):
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q"], check=True)
    (tmp_path / ".gitignore").write_text("ignored.txt\nbuild/\n", encoding="utf-8")
    (tmp_path / "ignored.txt").write_text("x\n", encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build" / "requirements.txt").write_text("a==1\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("fastapi==0.110\n", encoding="utf-8")

    files = list_project_files(tmp_path, DEFAULT_IGNORE)
    assert ".gitignore" in files
    assert "requirements.txt" in files
    assert "ignored.txt" not in files
    assert "build/requirements.txt" not in files


def test_runner_scans_handles_oversize_errors_and_blocks_secrets(tmp_path: Path):
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "svc"\nrequires-python = ">=3.12"\n',
        encoding="utf-8",
    )
    (tmp_path / "Makefile").write_text(
        "test:\n\tpytest -q --token ghp_12345678901234567890123456\n",
        encoding="utf-8",
    )
    (tmp_path / "docker-compose.yml").write_text("services: [bad\n", encoding="utf-8")
    (tmp_path / "requirements.txt").write_text("x" * (MAX_FILE_BYTES + 10), encoding="utf-8")

    res = scan_project(tmp_path, "svc")
    assert res.files_considered == 4
    assert res.files_skipped == 1

    # Secret token in Makefile command must be blocked, invalid YAML isolated, large file skipped.
    assert len(res.files) == 1
    py = res.files[0]
    assert py.relpath == "pyproject.toml"
    assert py.episode_text.startswith("# pyproject.toml\n")
    for f in py.findings:
        assert f.quote in py.episode_text

    issue_msgs = " | ".join(f"{i.path}:{i.message}" for i in res.issues)
    assert "Makefile" in issue_msgs and "secret" in issue_msgs
    assert "docker-compose.yml" in issue_msgs
    assert "requirements.txt" in issue_msgs
    assert "ghp_" not in str(res)


def test_load_scrubber_uses_repo_scrub_secrets_plus_fallback():
    scrub = load_scrubber()
    assert "sk-" not in scrub("key=sk-abcdefghijklmnop123456")
    assert "secretpass" not in scrub("https://alice:secretpass@db.internal/app")


def test_runner_max_files_and_custom_error_isolation(tmp_path: Path):
    (tmp_path / "a.cfg").write_text("a=1\n", encoding="utf-8")
    (tmp_path / "b.cfg").write_text("b=2\n", encoding="utf-8")

    def boom(text, ctx):
        raise ScanError("bad")

    scanners = (
        Scanner("cfg", "1", "VERIFIED_TOOL", lambda rp: rp.endswith(".cfg"), boom),
        Scanner("dedupe", "1", "VERIFIED_TOOL", lambda rp: rp == "a.cfg", lambda t, c: [
            Finding("", "project_name", "a", "a=1", 1),
            Finding("", "project_name", "a", "a=1", 1),
        ]),
    )
    res_limited = scan_project(tmp_path, "p", scanners=scanners, max_files=1)
    assert res_limited.files_considered == 1
    assert len(res_limited.files) == 1
    assert len(res_limited.files[0].findings) == 1
    assert len(res_limited.issues) == 1
