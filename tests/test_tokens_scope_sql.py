"""Tests for memorymesh.tokens and memorymesh.scope_sql."""
from __future__ import annotations

import sqlite3

import pytest

from memorymesh.scope_sql import scope_sql, subject_visible
from memorymesh.tokens import estimate_tokens, truncate_to_tokens

SUBJECTS = [
    "project:a_b",
    "project:a_b/x",
    "project:a_b/y",
    "project:axb",
    "project:axb/x",
    "project:other/x",
    "workspace:ws",
    "workspace:ws/shared",
    "workspace:wsx",
    "workspace:wsx/shared",
    "legacy:thing",
    "plain",
]


def test_estimate_and_truncate():
    assert estimate_tokens("") == 0
    assert estimate_tokens("a" * 40) == 10
    t = truncate_to_tokens("line\n" * 500, 50)
    assert estimate_tokens(t) <= 50 and t.endswith("[truncated]")
    assert truncate_to_tokens("short", 50) == "short"


@pytest.mark.parametrize("scope", ["project", "workspace", "all"])
def test_sql_and_python_agree(scope):
    conn = sqlite3.connect(":memory:")
    conn.execute("create table c(subject text)")
    conn.executemany("insert into c values (?)", [(s,) for s in SUBJECTS])
    frag, params = scope_sql("ws", "a_b", scope, column="subject")
    sql_set = {r[0] for r in conn.execute(f"select subject from c where {frag}", params)}
    py_set = {s for s in SUBJECTS if subject_visible(s, "ws", "a_b", scope)}
    assert sql_set == py_set


def test_underscore_is_not_a_wildcard_and_root_subjects_visible():
    assert subject_visible("project:a_b", "ws", "a_b")
    assert subject_visible("project:a_b/x", "ws", "a_b")
    assert not subject_visible("project:axb", "ws", "a_b")
    assert not subject_visible("project:axb/x", "ws", "a_b")
    assert subject_visible("workspace:ws", "ws", "a_b", "workspace")
    assert not subject_visible("workspace:wsx", "ws", "a_b", "workspace")
    assert subject_visible("plain", "ws", "a_b", "workspace")
    assert not subject_visible("project:a_b/x", "ws", "a_b", "workspace")


def test_validation():
    with pytest.raises(ValueError):
        scope_sql("ws", "p", "bogus")
    with pytest.raises(ValueError):
        scope_sql("ws", None, "project")
    with pytest.raises(ValueError):
        scope_sql("ws", "p", "project", column="x; drop table y")
