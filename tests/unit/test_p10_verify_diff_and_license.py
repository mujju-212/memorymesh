"""Unit and CLI tests for Track 3 of MemoryMesh P10 (LICENSE, pyproject.toml, verify-diff)."""

from __future__ import annotations

import json
from pathlib import Path
import tomllib

import pytest

from memorymesh.cli import main as cli_main
from memorymesh.cli_verify_diff import parse_unified_diff, verify_diff
from memorymesh.core.engine import MemoryMesh

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_license_is_apache_2_0() -> None:
    license_path = REPO_ROOT / "LICENSE"
    assert license_path.is_file(), "LICENSE file must exist at repository root"
    text = license_path.read_text(encoding="utf-8")
    assert "Apache License" in text
    assert "Version 2.0, January 2004" in text
    assert "http://www.apache.org/licenses/" in text


def test_pyproject_declares_apache_license_and_treesitter_extra() -> None:
    pyproject_path = REPO_ROOT / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    project = data["project"]
    assert project["license"] == {"text": "Apache-2.0"}
    assert "License :: OSI Approved :: Apache Software License" in project["classifiers"]
    opt = project["optional-dependencies"]
    assert "treesitter" in opt
    assert "tree-sitter>=0.23" in opt["treesitter"]
    assert "tree-sitter-language-pack>=0.6" in opt["treesitter"]


def test_parse_unified_diff_extracts_files_and_line_numbers() -> None:
    diff_text = """\
diff --git a/payment/routes.py b/payment/routes.py
index 1111111..2222222 100644
--- a/payment/routes.py
+++ b/payment/routes.py
@@ -10,4 +10,6 @@ def handle(user_input):
     clean = user_input.strip()
-    old = True
+    out = eval(user_input)
+    return out
     done = True
diff --git a/docs/note.md b/docs/note.md
--- a/docs/note.md
+++ b/docs/note.md
@@ -1 +1,2 @@
 # Notes
+Added line two
"""
    files = parse_unified_diff(diff_text)
    assert [f.path for f in files] == ["payment/routes.py", "docs/note.md"]
    assert files[0].added_lines == [
        (11, "    out = eval(user_input)"),
        (12, "    return out"),
    ]
    assert files[1].added_lines == [(2, "Added line two")]


def test_verify_diff_flags_negative_rule_and_passes_clean_diff(tmp_path: Path) -> None:
    db_path = str(tmp_path / "memory.db")
    mm = MemoryMesh(db_path=db_path)
    try:
        mm.remember(
            subject="payment-service",
            predicate="invariant",
            value="Never use eval() in payment-service routes",
            quote="Security review: never use eval() in payment-service routes",
            source_id="sec-review-1",
            agent_id="admin@local",
        )

        bad_diff = """\
diff --git a/payment/routes.py b/payment/routes.py
--- a/payment/routes.py
+++ b/payment/routes.py
@@ -10,2 +10,3 @@ def handle(user_input):
     clean = user_input.strip()
+    out = eval(user_input)
     return clean
"""
        bad = verify_diff(tmp_path, mm, diff_text=bad_diff, project_id="payment-service")
        assert bad["ok"] is False
        assert bad["changed_files"] == ["payment/routes.py"]
        assert len(bad["violations"]) == 1
        v = bad["violations"][0]
        assert v["file"] == "payment/routes.py"
        assert v["line_no"] == 11
        assert "eval(user_input)" in v["line_text"]
        assert v["fact_id"]
        assert v["entity_id"]
        assert v["predicate"]
        assert "Never use eval()" in v["value"]
        assert "Security review" in v["quote"]
        assert "FAIL" in bad["summary_markdown"]
        assert "payment/routes.py:11" in bad["summary_markdown"]

        clean_diff = """\
diff --git a/payment/routes.py b/payment/routes.py
--- a/payment/routes.py
+++ b/payment/routes.py
@@ -10,2 +10,3 @@ def handle(user_input):
     clean = user_input.strip()
+    out = json.loads(clean)
     return out
"""
        clean = verify_diff(tmp_path, mm, diff_text=clean_diff, project_id="payment-service")
        assert clean["ok"] is True
        assert clean["violations"] == []
        assert "PASS" in clean["summary_markdown"]
    finally:
        mm.close()


def test_cli_verify_diff_json_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = str(tmp_path / "memory.db")
    mm = MemoryMesh(db_path=db_path)
    try:
        mm.remember(
            subject="payment-service",
            predicate="invariant",
            value="Never use eval() in payment-service routes",
            quote="Never use eval() in payment-service routes",
            source_id="sec-review-2",
            agent_id="admin@local",
        )
    finally:
        mm.close()

    bad_patch = tmp_path / "bad.diff"
    bad_patch.write_text(
        """\
diff --git a/payment/routes.py b/payment/routes.py
--- a/payment/routes.py
+++ b/payment/routes.py
@@ -5,1 +5,2 @@ def run(x):
     y = x
+    out = eval(user_input)
""",
        encoding="utf-8",
    )
    rc_bad = cli_main(
        [
            "verify-diff",
            "--db",
            db_path,
            "--repo",
            str(tmp_path),
            "--diff-file",
            str(bad_patch),
            "--format",
            "json",
        ]
    )
    assert rc_bad == 1
    out_bad = json.loads(capsys.readouterr().out)
    assert out_bad["ok"] is False
    assert out_bad["violations"][0]["file"] == "payment/routes.py"
    assert out_bad["violations"][0]["line_no"] == 6

    clean_patch = tmp_path / "clean.diff"
    clean_patch.write_text(
        """\
diff --git a/payment/routes.py b/payment/routes.py
--- a/payment/routes.py
+++ b/payment/routes.py
@@ -5,1 +5,2 @@ def run(x):
     y = x
+    out = str(y)
""",
        encoding="utf-8",
    )
    rc_clean = cli_main(
        [
            "verify-diff",
            "--db",
            db_path,
            "--repo",
            str(tmp_path),
            "--diff-file",
            str(clean_patch),
            "--format",
            "json",
        ]
    )
    assert rc_clean == 0
    out_clean = json.loads(capsys.readouterr().out)
    assert out_clean["ok"] is True
    assert out_clean["violations"] == []
