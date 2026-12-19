"""Modular FastAPI routers for MemoryMesh Web UI & API."""

from memorymesh.routes.common import WebContext
from memorymesh.routes.facts import build_facts_router
from memorymesh.routes.github import build_github_router
from memorymesh.routes.graph import build_graph_router
from memorymesh.routes.sync import build_sync_router

__all__ = [
    "WebContext",
    "build_facts_router",
    "build_github_router",
    "build_graph_router",
    "build_sync_router",
]
