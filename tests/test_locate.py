"""Tests for memorymesh.locate."""
from __future__ import annotations

from pathlib import Path

import pytest

from memorymesh.locate import NoProject, NoWorkspace, locate
from memorymesh.registry import ProjectRegistry
from memorymesh.workspace import add_project, init_workspace


@pytest.fixture
def ws(tmp_path: Path):
    w = init_workspace(tmp_path, "demo")
    (tmp_path / "api").mkdir()
    (tmp_path / "web").mkdir()
    reg = ProjectRegistry(w.db_path)
    for name in ("api", "web"):
        reg.register(add_project(w, tmp_path / name))
    return tmp_path


def test_locates_project_from_subdir(ws: Path):
    (ws / "api" / "src").mkdir()
    loc = locate(path=ws / "api" / "src", env={})
    assert loc.project_id == "api" and loc.ws.workspace_id == "demo"


def test_env_project_and_root(ws: Path):
    loc = locate(env={"MEMORYMESH_ROOT": str(ws), "MEMORYMESH_PROJECT": "web"})
    assert loc.project_id == "web"


def test_root_single_project_relpath_dot(tmp_path: Path):
    w = init_workspace(tmp_path, "solo")
    p = add_project(w, tmp_path)
    assert p.rel_path == "."
    ProjectRegistry(w.db_path).register(p)
    sub = tmp_path / "src"
    sub.mkdir()
    loc = locate(path=sub, env={})
    assert loc.project_id == tmp_path.name.lower()
    assert loc.project_dir == tmp_path.resolve()


def test_ambiguous_and_missing(ws: Path, tmp_path_factory):
    with pytest.raises(NoProject):
        locate(path=ws, env={})
    with pytest.raises(NoWorkspace):
        locate(path=tmp_path_factory.mktemp("elsewhere"), env={})
