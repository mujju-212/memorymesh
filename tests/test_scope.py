import pytest

from memorymesh.scope import (
    ScopeContext, ScopeError, filter_recall_result, in_scope, parse_subject,
    qualify_subject,
)


def test_parse_subject():
    p = parse_subject("project:api/python")
    assert (p.kind, p.owner_id, p.local) == ("project", "api", "python")
    assert parse_subject("python") is None
    assert parse_subject("project:API/x") is None  # ids are lowercase


def test_qualify_project_and_workspace():
    assert qualify_subject("python", level="project", workspace_id="w", project_id="api") == "project:api/python"
    assert qualify_subject("style", level="workspace", workspace_id="w") == "workspace:w/style"


def test_qualified_subject_untouched():
    s = "project:web/node"
    assert qualify_subject(s, level="project", workspace_id="w", project_id="api") == s


def test_canonicalizer_runs_before_prefix():
    out = qualify_subject(
        "postgres", level="project", workspace_id="w", project_id="api",
        canonicalize=lambda s: {"postgres": "PostgreSQL"}.get(s, s),
    )
    assert out == "project:api/PostgreSQL"


def test_project_level_requires_project_id():
    with pytest.raises(ScopeError):
        qualify_subject("x", level="project", workspace_id="w")


@pytest.mark.parametrize("subject,scope,expected", [
    ("project:a/x", "project", True),
    ("project:b/x", "project", False),
    ("workspace:w/x", "project", True),
    ("workspace:other/x", "project", False),
    ("workspace:w/x", "workspace", True),
    ("project:a/x", "workspace", False),
    ("loose", "project", True),
    ("loose", "workspace", True),
    ("project:b/x", "all", True),
])
def test_in_scope_matrix(subject, scope, expected):
    assert in_scope(subject, workspace_id="w", project_id="a", scope=scope) is expected


def _ctx(scope="project"):
    return ScopeContext("w", "a", scope)


def test_filter_hides_other_projects():
    result = {
        "primary_beliefs": [
            {"subject": "project:a/py", "value": "3.12"},
            {"subject": "project:b/py", "value": "3.9"},
            {"subject": "workspace:w/style"},
        ],
        "disputes": [{"claim": {"subject": "project:b/db"}}],
        "abstain": False,
        "notes": [],
    }
    out = filter_recall_result(result, _ctx())
    assert [b["subject"] for b in out["primary_beliefs"]] == ["project:a/py", "workspace:w/style"]
    assert out["disputes"] == []
    assert out["scope_info"]["hidden_by_scope"] == 2
    assert out["abstain"] is False
    assert len(result["primary_beliefs"]) == 3  # input not mutated


def test_filter_sets_abstain_when_everything_hidden():
    result = {"primary_beliefs": [{"subject": "project:b/py"}], "abstain": False}
    assert filter_recall_result(result, _ctx())["abstain"] is True


def test_scope_all_returns_same_object():
    result = {"primary_beliefs": [{"subject": "project:b/py"}]}
    assert filter_recall_result(result, _ctx("all")) is result
