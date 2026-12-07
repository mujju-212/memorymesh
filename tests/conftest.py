"""Shared pytest fixtures ensuring tests never pollute the user's ~/.memorymesh DB."""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_memorymesh_home(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Point MEMORYMESH_HOME at an ephemeral isolated .memorymesh dir for every test."""
    mm_home: Path = tmp_path_factory.mktemp("mm_home_root") / ".memorymesh"
    monkeypatch.setenv("MEMORYMESH_HOME", str(mm_home))
