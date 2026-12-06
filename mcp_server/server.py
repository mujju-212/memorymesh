"""MCP server exposing MemoryMesh tools via mcp 2.x MCPServer (PRD §11)."""

from __future__ import annotations

import functools
import os
from pathlib import Path
from typing import Any

import httpx
try:
    from mcp.server.mcpserver import MCPServer as _MCPServerBase
    _MCP_API_VERSION = 2
except ImportError:
    from mcp.server.fastmcp import FastMCP as _MCPServerBase  # type: ignore[no-redef]
    _MCP_API_VERSION = 1

from memorymesh.capture.extractor import ingest_transcript as _ingest_transcript
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, EvidenceBasis, ExtractionLabel, Role, SourceClass
from memorymesh.mcp_server.workspace_tools import register_workspace_tools
from memorymesh.workspace import find_workspace, resolve_db_path


def _structured_errors(fn: Any) -> Any:
    """Convert expected validation/runtime errors from tool bodies into structured error dicts."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except (ValueError, TypeError) as exc:
            return {"error": "invalid_argument", "detail": str(exc)}
        except PermissionError as exc:
            return {"error": "permission_denied", "detail": str(exc)}
        except FileNotFoundError as exc:
            return {"error": "file_not_found", "detail": str(exc)}
        except OSError as exc:
            return {"error": "io_error", "detail": str(exc)}
        except httpx.HTTPError as exc:
            return {"error": "sync_error", "detail": str(exc)}

    return wrapper


def create_mcp_server(
    db_path: str | None = None,
    agent_id: str | None = None,
    hub_url: str | None = None,
) -> tuple[Any, MemoryMesh]:
    ws_root = Path(os.environ.get("MEMORYMESH_ROOT") or os.getcwd())
    resolved_db = db_path or resolve_db_path(None, find_workspace(ws_root), os.environ)
    resolved_agent = agent_id or os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@laptop")
    resolved_hub = hub_url or os.environ.get("MEMORYMESH_HUB_URL")
    resolved_hub_token = os.environ.get("MEMORYMESH_HUB_TOKEN")

    mm = MemoryMesh(db_path=resolved_db)
    if _MCP_API_VERSION == 2:
        server = _MCPServerBase(
            name="memorymesh",
            title="MemoryMesh Conflict-Aware Long-Term Memory",
            instructions="Shared event-sourced, conflict-aware memory for AI agents.",
        )
    else:
        server = _MCPServerBase(
            name="memorymesh",
            instructions="Shared event-sourced, conflict-aware memory for AI agents.",
        )

    @server.tool(description="Commit a structured factual claim and get the deterministic merge decision.")
    @_structured_errors
    def remember(
        subject: str,
        predicate: str,
        value: str,
        quote: str,
        evidence_basis: str = "OBSERVED",
        source_id: str = "eng-alice",
        source_class: str = "AUTHORITATIVE_USER",
        context: dict[str, str] | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        event_type: str = "STATE",
        confidence_label: str = "EXTRACTED",
        depends_on: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        sc = SourceClass(source_class)
        if not mm.trust_engine.is_source_class_allowed(resolved_agent, sc):
            return {
                "error": "source_class_not_allowed",
                "agent_id": resolved_agent,
                "source_class": source_class,
            }
        # Rate limit check on rejected claims per agent (single SQL query)
        rejected_count = mm.store.count_rejected_by_agent(resolved_agent)
        if rejected_count >= mm.cfg.max_rejected_per_agent:
            return {"error": "rate_limit_exceeded", "rejected_count": rejected_count}

        return mm.remember(
            subject=subject,
            predicate=predicate,
            value=value,
            quote=quote,
            source_id=source_id,
            source_class=sc,
            agent_id=resolved_agent,
            role=Role.TOOL_OUTPUT if sc in {SourceClass.SYSTEM_OF_RECORD, SourceClass.VERIFIED_TOOL} else Role.USER,
            context=context,
            valid_from=valid_from,
            valid_to=valid_to,
            event_type=EventType(event_type),
            extraction_label=ExtractionLabel(confidence_label),
            evidence_basis=EvidenceBasis(evidence_basis),
            depends_on=depends_on,
        )

    @server.tool(description="Query memory with intent routing (current, as_of, history, disputes, impact).")
    @_structured_errors
    def recall(
        subject: str | None = None,
        predicate: str | None = None,
        query: str | None = None,
        intent: str = "current",
        as_of: str | None = None,
        known_at: str | None = None,
        context: dict[str, str] | None = None,
        include_rejected: bool = False,
        context_mode: str = "applicable",
    ) -> dict[str, Any]:
        if context_mode not in {"applicable", "filter"}:
            raise ValueError(f"Invalid context_mode: {context_mode!r}")
        return mm.recall(
            subject=subject,
            predicate=predicate,
            query=query,
            intent=intent,
            as_of=as_of,
            known_at=known_at,
            context=context,
            include_rejected=include_rejected,
            agent_id=resolved_agent,
            context_mode=context_mode,
        )

    @server.tool(description="Return the full chronological version chain for an entity and optional predicate.")
    @_structured_errors
    def history(subject: str, predicate: str | None = None) -> dict[str, Any]:
        return mm.history(subject=subject, predicate=predicate)

    @server.tool(description="Explain a fact's episode provenance, evidence, graph edges, and decisions.")
    @_structured_errors
    def explain(fact_id: str) -> dict[str, Any]:
        return mm.explain(fact_id=fact_id)

    @server.tool(description="List open disputes and items in the human review queue.")
    @_structured_errors
    def list_disputes() -> dict[str, Any]:
        return mm.list_disputes()

    @server.tool(description="Admin-only: resolve an open dispute by selecting winner and loser claims.")
    @_structured_errors
    def resolve_dispute(winner_claim_id: str, loser_claim_ids: list[str], reason: str) -> dict[str, Any]:
        return mm.resolve_dispute(
            winner_claim_id=winner_claim_id,
            loser_claim_ids=loser_claim_ids,
            reason=reason,
            resolver_agent_id=resolved_agent,
        )

    @server.tool(description="Admin-only: retract an episode and replay to remove its influence.")
    @_structured_errors
    def retract_episode(episode_id: str, reason: str) -> dict[str, Any]:
        return mm.retract_episode(episode_id=episode_id, reason=reason, retracted_by=resolved_agent)

    @server.tool(description="Admin-only: tombstone an episode (redact raw text while preserving audit hash).")
    @_structured_errors
    def forget_episode(episode_id: str, reason: str) -> dict[str, Any]:
        return mm.forget_episode(episode_id=episode_id, reason=reason, redacted_by=resolved_agent)

    @server.tool(description="Push local events to and pull remote events from the MemoryMesh hub.")
    @_structured_errors
    def sync() -> dict[str, Any]:
        if not resolved_hub:
            return {"status": "disabled", "reason": "MEMORYMESH_HUB_URL not set"}
        from memorymesh.sync.client import SyncClient

        client = SyncClient(mm, hub_url=resolved_hub, agent_id=resolved_agent, token=resolved_hub_token)
        try:
            return client.sync()
        finally:
            client.close()

    @server.tool(description="Ingest a JSON/JSONL session transcript file into MemoryMesh.")
    @_structured_errors
    def ingest_transcript(path: str) -> dict[str, Any]:
        return _ingest_transcript(mm, path, agent_id=resolved_agent)

    @server.tool(description="Compare belief states between two timestamps (from_time -> to_time).")
    @_structured_errors
    def diff_beliefs(from_time: str, to_time: str, subject: str | None = None) -> dict[str, Any]:
        return mm.diff(from_time=from_time, to_time=to_time, subject=subject)

    @server.tool(description="Export the derived memory graph as json, mermaid, graphml, or interactive html.")
    @_structured_errors
    def export_graph(
        fmt: str = "json",
        subject: str | None = None,
        as_of: str | None = None,
        include_historical: bool = False,
        layer: str = "all",
        output_path: str | None = None,
    ) -> dict[str, Any]:
        content = mm.export_graph(
            fmt=fmt,
            subject=subject,
            as_of=as_of,
            include_historical=include_historical,
            layer=layer,
        )
        if output_path:
            cwd = Path.cwd().resolve()
            dest = (cwd / output_path).resolve() if not Path(output_path).is_absolute() else Path(output_path).resolve()
            if not dest.is_relative_to(cwd):
                raise PermissionError(f"output_path must stay inside working directory {cwd}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8")
            return {"format": fmt, "output_path": str(dest), "bytes": len(content.encode("utf-8"))}
        return {"format": fmt, "content": content}

    @server.tool(description="Initialize or incrementally index a codebase into bi-temporal memory.")
    @_structured_errors
    def index_codebase(
        path: str = ".",
        update_only: bool = True,
        include_docs: bool = True,
        git_history: int = 0,
        exclude: list[str] | None = None,
    ) -> dict[str, Any]:
        if update_only and mm.store.list_code_manifest(include_deleted=False):
            return mm.update_codebase(path, include_docs=include_docs, exclude=exclude)
        return mm.init_codebase(path, include_docs=include_docs, exclude=exclude, git_history=git_history)

    @server.tool(description="Analyze graph communities, god nodes, code-chat bridges, and k-hop neighborhood.")
    @_structured_errors
    def graph_insights(
        subject: str | None = None,
        layer: str = "all",
        as_of: str | None = None,
        hops: int = 2,
        include_historical: bool = False,
    ) -> dict[str, Any]:
        return mm.analyze_graph(
            as_of=as_of,
            layer=layer,
            include_historical=include_historical,
            subject=subject,
            hops=hops,
        )

    @server.tool(description="Ask a natural-language question against bi-temporal context-aware memory.")
    @_structured_errors
    def ask(question: str) -> dict[str, Any]:
        return mm.ask(question=question, agent_id=resolved_agent)

    @server.tool(description="Admin-only: promote an unmapped predicate into the active schema.")
    @_structured_errors
    def promote_predicate(
        name: str,
        cardinality: str = "single",
        value_type: str = "string",
        aliases: list[str] | None = None,
        half_life_days: float | None = None,
    ) -> dict[str, Any]:
        return mm.promote_predicate(
            name=name,
            cardinality=cardinality,
            value_type=value_type,
            aliases=aliases,
            half_life_days=half_life_days,
            admin_agent_id=resolved_agent,
        )

    @server.tool(description="Admin-only: bind a new alias to a canonical entity.")
    @_structured_errors
    def register_alias(canonical_entity: str, alias: str, entity_type: str = "Unknown") -> dict[str, Any]:
        return mm.register_alias(
            canonical_entity=canonical_entity,
            alias=alias,
            entity_type=entity_type,
            admin_agent_id=resolved_agent,
        )

    register_workspace_tools(server)
    return server, mm


def main() -> None:
    transport = os.environ.get("MEMORYMESH_MCP_TRANSPORT", "stdio")
    server, _ = create_mcp_server()
    server.run(transport=transport)  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
