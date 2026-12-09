"""Tests for memorymesh.scan.model and predicate catalogue."""
from __future__ import annotations

from pathlib import Path

import yaml

from memorymesh.scan.model import (
    Finding,
    Out,
    canon_name,
    dep_subject,
    first_quote,
    locate,
    locate_key,
    locate_section,
    locate_str,
    parse_requirement,
)
from memorymesh.scan.predicates import MULTI_VALUED, PREDICATES, catalogue_lines


def test_canon_name():
    assert canon_name("FastAPI") == "fastapi"
    assert canon_name("pydantic_settings") == "pydantic-settings"
    assert canon_name("zope.interface") == "zope-interface"
    assert canon_name("foo__bar..baz") == "foo-bar-baz"


def test_parse_requirement_variants():
    assert parse_requirement("FastAPI[standard]>=0.110,<1.0 ; python_version >= '3.10' # web") == (
        "fastapi",
        ">=0.110,<1.0",
    )
    assert parse_requirement("uvicorn (~=0.28)") == ("uvicorn", "~=0.28")
    assert parse_requirement("pytest") == ("pytest", "*")
    assert parse_requirement("pkg @ git+https://user:s3cr3t@github.com/org/repo.git") == (
        "pkg",
        "direct-reference",
    )
    assert parse_requirement("-r base.txt") is None
    assert parse_requirement("-e .") is None
    assert parse_requirement("https://example.com/pkg.whl") is None
    assert parse_requirement("   # comment") is None


def test_dep_subject_and_out_skips_incomplete():
    assert dep_subject("main", "fastapi") == "dep.main:fastapi"
    out = Out()
    out.add("", "project_name", "", (1, 'name = ""'))
    out.add("", "project_name", "app", None)
    out.add("", "project_name", "app", (3, 'name = "app"'))
    assert out == [Finding("", "project_name", "app", 'name = "app"', 3)]


def test_quote_locators():
    toml = (
        '[project]\n'
        'name = "demo"\n'
        'version = "1.2.3"\n'
        '\n'
        '[project.optional-dependencies]\n'
        'dev = ["pytest>=8.0"]\n'
        '\n'
        '[tool.ruff]\n'
        'line-length = 100\n'
    )
    assert locate_key(toml, "project", "name") == (2, 'name = "demo"')
    assert locate_key(toml, "project.optional-dependencies", "name") is None
    assert locate_section(toml, "tool.ruff") == (8, "[tool.ruff]")
    assert locate_str(toml, "pytest>=8.0") == (6, 'dev = ["pytest>=8.0"]')
    assert locate(toml, "line-length") == (9, "line-length = 100")
    assert first_quote(None, (4, "x"), (5, "y")) == (4, "x")
    assert first_quote(None, None) is None


def test_predicates_catalogue_matches_config():
    repo_root = Path(__file__).resolve().parents[1]
    cfg_path = repo_root / "memorymesh" / "config" / "predicates.yaml"
    if not cfg_path.is_file():
        cfg_path = repo_root / "config" / "predicates.yaml"
    cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    by_name = cfg["predicates"]

    for name, (card, _meaning) in PREDICATES.items():
        assert name in by_name, f"{name} missing from config/predicates.yaml"
        assert by_name[name]["cardinality"] == card

    assert MULTI_VALUED == frozenset({"exposes_port", "publishes_port"})
    assert len(catalogue_lines()) == len(PREDICATES)
