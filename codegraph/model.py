"""Data models for the derived code graph (pure, no I/O)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

NodeKind = Literal["file", "module", "class", "function", "package"]
EdgeKind = Literal["imports", "defines", "calls", "tests"]


@dataclass(frozen=True)
class CodeNode:
    project_id: str
    node_id: str
    kind: NodeKind
    path: str
    name: str
    sha: str
    lang: str = "python"


@dataclass(frozen=True)
class CodeEdge:
    project_id: str
    src: str
    dst: str
    kind: EdgeKind


@dataclass(frozen=True)
class ClaimRef:
    project_id: str
    fact_id: str
    node_id: str
    reason: str = "path_match"


@dataclass(frozen=True)
class ImpactReport:
    project_id: str
    target_path: str
    target_node_id: str
    direct_importers: tuple[str, ...] = ()
    transitive_importers: tuple[str, ...] = ()
    related_tests: tuple[str, ...] = ()
    linked_facts: tuple[dict, ...] = ()
    defines: tuple[str, ...] = ()
