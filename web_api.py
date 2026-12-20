"""Web UI JSON API & static SPA mount for MemoryMesh.

Routes are organized into modular FastAPI routers under ``memorymesh.routes``:
- ``routes/graph.py``  — overview, projects, graph, codegraph, wiki, compare, traverse
- ``routes/facts.py``  — facts, history, diff, search, disputes, remember/retract/forget, ask, context, aliases, verify-draft
- ``routes/sync.py``   — verify, update, ingest, activity, mode, tokens
- ``routes/github.py`` — connect/disconnect GitHub & local projects
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.staticfiles import StaticFiles

from memorymesh.core.engine import MemoryMesh
from memorymesh.routes import (
    WebContext,
    build_facts_router,
    build_github_router,
    build_graph_router,
    build_sync_router,
)
from memorymesh.routes.common import (
    AskRequest,
    ConnectProjectRequest,
    ContextRequest,
    EpisodeActionRequest,
    IngestRequest,
    MergeAliasRequest,
    ProjectActionRequest,
    PromotePredicateRequest,
    RememberRequest,
    ResolveDisputeRequest,
    TokenCreateRequest,
    VerifyDraftRequest,
    _classify_workspace_layer,
    _cluster_for_path,
    _is_file_db,
    _is_global_home_ws,
    _match_project,
    _resolve_workspace,
    _safe_error_detail,
    _scope_for,
    derive_memory_projects,
)


def create_web_router(
    mm: MemoryMesh,
    db_path: str | Path,
    *,
    auth_guard: Callable[[str | None, str | None], str] | None = None,
) -> APIRouter:
    """Create `/api/*` endpoints composed from modular FastAPI routers."""

    def _require_auth(
        request: Request,
        authorization: str | None = Header(default=None),
        x_agent_id: str | None = Header(default=None),
    ) -> str | None:
        if auth_guard is None:
            return None
        path = request.url.path.rstrip("/")
        if path in {"/api/mode", "/api/health", "/api/overview"}:
            return None
        return auth_guard(authorization, x_agent_id)

    ctx = WebContext(mm=mm, db_path=db_path, auth_guard=auth_guard)
    router = APIRouter(prefix="/api", tags=["web-ui"], dependencies=[Depends(_require_auth)])
    router.include_router(build_graph_router(ctx))
    router.include_router(build_facts_router(ctx))
    router.include_router(build_sync_router(ctx))
    router.include_router(build_github_router(ctx))
    return router


def mount_web_ui(
    app: FastAPI,
    mm: MemoryMesh,
    db_path: str | Path,
    *,
    auth_guard: Callable[[str | None, str | None], str] | None = None,
    static_dir: Path | None = None,
) -> None:
    """Attach REST API routes, local CORS middleware, and built SPA static assets onto a FastAPI app."""
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://127.0.0.1:5173",
            "http://localhost:5173",
            "http://127.0.0.1:8787",
            "http://localhost:8787",
        ],
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(create_web_router(mm, db_path, auth_guard=auth_guard))
    from memorymesh.routes.mcp_http import register_mcp_http_routes

    register_mcp_http_routes(app, mm=mm, db_path=db_path, auth_guard=auth_guard)

    dist = static_dir or (Path(__file__).resolve().parent / "web_static")
    index_html = dist / "index.html"
    assets_dir = dist / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="web-assets")
    docs_assets_dir = dist / "docs-assets"
    if docs_assets_dir.is_dir():
        app.mount("/docs-assets", StaticFiles(directory=str(docs_assets_dir)), name="web-docs-assets")

    _FAVICON_SVG = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'>"
        "<rect width='32' height='32' rx='8' fill='#0f172a'/>"
        "<g stroke='#e2e8f0' stroke-width='2' stroke-linecap='round'>"
        "<line x1='16' y1='8' x2='8.5' y2='22'/>"
        "<line x1='16' y1='8' x2='23.5' y2='22'/>"
        "<line x1='8.5' y1='22' x2='23.5' y2='22'/>"
        "</g>"
        "<circle cx='16' cy='8' r='3.2' fill='#818cf8'/>"
        "<circle cx='8.5' cy='22' r='3' fill='#f8fafc'/>"
        "<circle cx='23.5' cy='22' r='3' fill='#f8fafc'/>"
        "</svg>"
    )

    @app.get("/favicon.ico", include_in_schema=False)
    def serve_favicon() -> Response:
        return Response(
            content=_FAVICON_SVG,
            media_type="image/svg+xml",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @app.get("/", include_in_schema=False)
    def serve_index() -> Any:
        if index_html.is_file():
            return FileResponse(
                str(index_html),
                headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
            )
        return HTMLResponse(
            "<html><body style='font-family:sans-serif;padding:2rem;color:#00171f'>"
            "<h2>MemoryMesh API is running</h2>"
            "<p>Open <a href='/docs'>/docs</a> for the API explorer, or build <code>memorymesh/web_ui</code> to serve the UI here.</p>"
            "</body></html>"
        )
