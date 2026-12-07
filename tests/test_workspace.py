import pytest

from memorymesh.workspace import (
    Project, WorkspaceError, add_project, current_project, discover_projects,
    find_workspace, init_workspace, resolve_db_path, resolve_project_path, slugify,
)


def test_slugify():
    assert slugify("My API!") == "my-api"
    assert slugify("###") == "project"


def test_init_and_find_from_nested(tmp_path):
    ws = init_workspace(tmp_path, "work")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_workspace(nested) == ws


def test_init_twice_fails_and_exist_ok_loads(tmp_path):
    ws = init_workspace(tmp_path, "work")
    with pytest.raises(WorkspaceError):
        init_workspace(tmp_path)
    assert init_workspace(tmp_path, exist_ok=True) == ws


def test_init_writes_gitignore_for_db(tmp_path):
    init_workspace(tmp_path, "work")
    assert "*.db" in (tmp_path / ".memorymesh" / ".gitignore").read_text()


def test_invalid_workspace_id(tmp_path):
    with pytest.raises(WorkspaceError):
        init_workspace(tmp_path, "Bad Id!")


def test_add_project_uses_relative_path(tmp_path):
    ws = init_workspace(tmp_path, "w")
    (tmp_path / "api").mkdir()
    p = add_project(ws, tmp_path / "api")
    assert (p.project_id, p.rel_path) == ("api", "api")
    assert (tmp_path / "api" / ".memorymesh" / "project.toml").is_file()


def test_add_project_keeps_existing_id(tmp_path):
    ws = init_workspace(tmp_path, "w")
    (tmp_path / "api").mkdir()
    first = add_project(ws, tmp_path / "api", project_id="svc-api")
    again = add_project(ws, tmp_path / "api")
    assert again.project_id == first.project_id == "svc-api"
    with pytest.raises(WorkspaceError):
        add_project(ws, tmp_path / "api", project_id="other")


def test_project_outside_workspace_rejected(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (tmp_path / "other").mkdir()
    ws = init_workspace(root, "w")
    with pytest.raises(WorkspaceError):
        add_project(ws, tmp_path / "other")


def test_workspace_survives_move(tmp_path):
    old = tmp_path / "one"
    old.mkdir()
    ws = init_workspace(old, "w")
    (old / "api").mkdir()
    add_project(ws, old / "api")
    new = tmp_path / "two"
    old.rename(new)
    ws2 = find_workspace(new / "api")
    assert ws2.root == new.resolve()
    p = add_project(ws2, new / "api")
    assert p.rel_path == "api"
    assert p.abs_path(ws2) == (new / "api").resolve()


def test_current_project_deepest_wins(tmp_path):
    ws = init_workspace(tmp_path, "w")
    (tmp_path / "outer" / "inner" / "src").mkdir(parents=True)
    outer = add_project(ws, tmp_path / "outer")
    inner = add_project(ws, tmp_path / "outer" / "inner")
    both = [outer, inner]
    assert current_project(ws, tmp_path / "outer" / "inner" / "src", both).project_id == "inner"
    assert current_project(ws, tmp_path / "outer", both).project_id == "outer"
    assert current_project(ws, tmp_path, both) is None


def test_path_escape_rejected(tmp_path):
    ws = init_workspace(tmp_path, "w")
    with pytest.raises(WorkspaceError):
        resolve_project_path(ws, "../evil")
    assert current_project(ws, tmp_path, [Project("x", "x", "../evil")]) is None


def test_discover_skips_ignored_dirs_and_reports_malformed(tmp_path):
    ws = init_workspace(tmp_path, "w")
    for name in ("a", "b", "node_modules/x", "c"):
        (tmp_path / name).mkdir(parents=True)
    add_project(ws, tmp_path / "a")
    add_project(ws, tmp_path / "b")
    add_project(ws, tmp_path / "node_modules" / "x")
    (tmp_path / "c" / ".memorymesh").mkdir()
    (tmp_path / "c" / ".memorymesh" / "project.toml").write_text("not [valid toml")
    projects, errors = discover_projects(ws)
    assert [p.project_id for p in projects] == ["a", "b"]
    assert len(errors) == 1


def test_resolve_db_path_precedence(tmp_path):
    ws = init_workspace(tmp_path, "w")
    env = {"MEMORYMESH_DB": "e.db"}
    assert resolve_db_path("x.db", ws, env=env) == "x.db"
    assert resolve_db_path(None, ws, env=env) == "e.db"
    assert resolve_db_path(None, ws, env={}) == str(ws.db_path)
    assert resolve_db_path(None, None, env={}) == "memorymesh.db"
