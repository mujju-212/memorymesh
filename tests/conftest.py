"""Shared fixtures for MemoryMesh tests.

The repo root *is* the ``memorymesh`` package (``package-dir = {memorymesh = "."}``),
so tests insert the parent of the repo root onto ``sys.path`` to allow
``import memorymesh`` without an editable install. CI installs the package
properly, in which case this is a no-op.

Tests also use an isolated MEMORYMESH_HOME to avoid touching the user's database.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PARENT = str(_REPO_ROOT.parent)
if _PARENT not in sys.path:
    sys.path.insert(0, _PARENT)


@pytest.fixture(autouse=True)
def _isolate_memorymesh_home(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Point MEMORYMESH_HOME at an ephemeral isolated .memorymesh dir for every test."""
    mm_home = tmp_path_factory.mktemp("mm_home_root") / ".memorymesh"
    monkeypatch.setenv("MEMORYMESH_HOME", str(mm_home))


@pytest.fixture
def mm():
    from memorymesh.core.engine import MemoryMesh

    mesh = MemoryMesh(":memory:")
    yield mesh
    mesh.close()


@pytest.fixture
def remember(mm):
    """Helper: remember with sensible defaults."""

    def _remember(subject="CampusConnect", predicate="framework", value="FastAPI", **kw):
        defaults = {
            "quote": f"{subject} {predicate} {value}",
            "source_id": "test-doc",
            "source_class": "DOCUMENT",
            "agent_id": "admin@local",
        }
        defaults.update(kw)
        return mm.remember(subject=subject, predicate=predicate, value=value, **defaults)

    return _remember
