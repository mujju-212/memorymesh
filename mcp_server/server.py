"""MCP server exposing MemoryMesh tools via mcp 2.x MCPServer (PRD §11)."""

from __future__ import annotations

import functools
import inspect
import os
import re
import sqlite3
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
from memorymesh.capture.scrub import scrub_secrets
from memorymesh.cli_cloud import read_hub_url
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, EvidenceBasis, ExtractionLabel, Role, SourceClass
from memorymesh.mcp_server.workspace_tools import register_workspace_tools
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.injection import detect_injections
from memorymesh.scan.runner import load_scrubber
from memorymesh.scope import LEVELS, ScopeContext, normalize_scope, parse_subject, qualify_subject
from memorymesh.workspace import Workspace, current_project, find_workspace, resolve_runtime_db_path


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
        except (RuntimeError, KeyError, sqlite3.Error) as exc:
            return {"error": "internal_error", "detail": str(exc)}

    return wrapper


SERVER_INSTRUCTIONS = (
    "Call get_context at task start for non-trivial project work (skip trivial single-line edits).\n"
    "Call impact(file_path=...) before editing shared or architectural files.\n"
    "Never resolve DISPUTED facts yourself; present both sides with source, timestamp, and quote.\n"
    "Use remember_note for high-salience decisions and conventions (especially on harnesses without Stop hooks).\n"
    "Never store secrets, credentials, API keys, or tokens in MemoryMesh."
)

CORE_MCP_TOOLS: frozenset[str] = frozenset({
    "get_context",
    "ask",
    "recall",
    "remember",
    "remember_note",
    "history",
    "explain",
    "list_disputes",
    "init_project",
    "update_project",
    "impact",
    "verify_project",
    "retract_claim",
})


def _normalize_predicate(raw: str) -> str:
    cleaned = re.sub(r"[\s\-]+", "_", (raw or "").strip().lower()).strip("_")
    return cleaned or raw
MCP_PROFILES: frozenset[str] = frozenset({"core", "full"})

_UNREGISTERED_ALLOWED_CLASSES: frozenset[SourceClass] = frozenset({
    SourceClass.UNVERIFIED_CHAT,
    SourceClass.AGENT_INFERRED,
    SourceClass.EXTERNAL_UNTRUSTED,
})


def create_mcp_server(
    db_path: str | None = None,
    agent_id: str | None = None,
    hub_url: str | None = None,
    profile: str | None = None,
) -> tuple[Any, MemoryMesh]:
    ws_root = Path(os.environ.get("MEMORYMESH_ROOT") or os.getcwd())
    explicit_db = db_path is not None or bool(os.environ.get("MEMORYMESH_DB"))
    resolved_db = db_path or resolve_runtime_db_path(None, find_workspace(ws_root), os.environ)
    resolved_agent = agent_id or os.environ.get("MEMORYMESH_AGENT_ID", "claude-code@laptop")
    resolved_hub = hub_url or os.environ.get("MEMORYMESH_HUB_URL")
    resolved_hub_token = os.environ.get("MEMORYMESH_HUB_TOKEN")
    resolved_profile = (profile or os.environ.get("MEMORYMESH_MCP_PROFILE", "full")).strip().lower()
    if resolved_profile not in MCP_PROFILES:
        raise ValueError(f"Invalid MCP profile {resolved_profile!r}; expected one of {sorted(MCP_PROFILES)}")

    mm = MemoryMesh(db_path=resolved_db)
    db_cache: dict[str, MemoryMesh] = {}
    active_ws_root: list[Path | None] = [None]
    active_project_dir: list[Path | None] = [None]

    orig_close = mm.close

    @functools.wraps(orig_close)
    def _close_all() -> None:
        try:
            orig_close()
        finally:
            for extra in list(db_cache.values()):
                if extra is not mm:
                    extra.close()
            db_cache.clear()

    mm.close = _close_all  # type: ignore[method-assign]

    def _on_workspace(root_path: Path, project_dir: Path | None = None) -> None:
        if not explicit_db:
            resolved_root = Path(root_path).resolve()
            if active_ws_root[0] != resolved_root:
                active_ws_root[0] = resolved_root
                active_project_dir[0] = Path(project_dir).resolve() if project_dir is not None else None
            elif project_dir is not None:
                active_project_dir[0] = Path(project_dir).resolve()

    def _open_mm(target_db: str) -> MemoryMesh:
        if resolved_db != ":memory:":
            try:
                if Path(target_db).resolve() == Path(resolved_db).resolve():
                    return mm
            except OSError:
                pass
        key = str(Path(target_db).resolve())
        cached = db_cache.get(key)
        if cached is None:
            cached = MemoryMesh(db_path=key)
            db_cache[key] = cached
        return cached

    def _resolve_target(
        path: str | None = None,
        *,
        require_ws_if_missing: bool = False,
    ) -> tuple[MemoryMesh, Workspace | None, Path | None]:
        if path is not None:
            start = Path(path).expanduser().resolve()
            if start.is_file():
                start = start.parent
            ws = find_workspace(start)
            if ws is None:
                raise FileNotFoundError(
                    f"no MemoryMesh workspace at or above {start}; "
                    f"call init_project(path={str(start)!r}, create_workspace=True) first"
                )
            _on_workspace(ws.root, start if start != ws.root else None)
            target_db = resolve_runtime_db_path(None, ws, os.environ)
            return _open_mm(target_db), ws, start

        if explicit_db and not require_ws_if_missing:
            return mm, None, None

        cur_root = Path(os.environ.get("MEMORYMESH_ROOT") or os.getcwd()).expanduser().resolve()
        if cur_root.is_file():
            cur_root = cur_root.parent
        ws = find_workspace(cur_root)
        if ws is not None:
            if cur_root != ws.root.resolve():
                _on_workspace(ws.root, cur_root)
                eff_dir: Path | None = cur_root
            elif active_ws_root[0] == ws.root.resolve() and active_project_dir[0] is not None:
                eff_dir = active_project_dir[0]
            else:
                _on_workspace(ws.root, None)
                eff_dir = cur_root
            target_mm = mm if explicit_db else _open_mm(resolve_runtime_db_path(None, ws, os.environ))
            return target_mm, ws, eff_dir

        if not explicit_db and active_ws_root[0] is not None:
            ws = find_workspace(active_ws_root[0])
            if ws is not None:
                sticky_dir = active_project_dir[0] if active_project_dir[0] is not None else ws.root
                return _open_mm(resolve_runtime_db_path(None, ws, os.environ)), ws, sticky_dir

        if require_ws_if_missing:
            raise FileNotFoundError(
                "no MemoryMesh workspace found for project/scope routing; pass `path` or run init_project"
            )
        return mm, None, None

    def _resolve_project_id(
        ws: Workspace,
        target_mm: MemoryMesh,
        start_dir: Path | None,
        project: str | None,
    ) -> str | None:
        entries = ProjectRegistry(str(target_mm.store.db_path)).list_projects()
        if project:
            if not any(e.project_id == project for e in entries):
                known = ", ".join(e.project_id for e in entries) or "none"
                raise ValueError(f"unknown project {project!r} (known: {known})")
            return project
        cur = current_project(ws, start_dir, entries) if start_dir is not None else None
        if cur is not None:
            return cur.project_id
        if len(entries) == 1:
            return entries[0].project_id
        return None

    def _resolve_scope(
        ws: Workspace | None,
        target_mm: MemoryMesh,
        start_dir: Path | None,
        project: str | None,
        scope: str | None,
    ) -> ScopeContext | None:
        if scope is not None:
            normalize_scope(scope)
        if ws is None:
            return None
        proj_id = _resolve_project_id(ws, target_mm, start_dir, project)
        eff_scope = scope or ("project" if proj_id else "all")
        if eff_scope == "project" and not proj_id:
            raise ValueError(
                "scope='project' needs a project: pass `path` inside a project directory or explicit `project`"
            )
        return ScopeContext(workspace_id=ws.workspace_id, project_id=proj_id, scope=eff_scope)

    def _qualify_subject(
        subject: str,
        ws: Workspace | None,
        target_mm: MemoryMesh,
        start_dir: Path | None,
        *,
        project: str | None,
        level: str | None,
    ) -> str:
        if level is not None and level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
        if ws is None:
            return subject
        if parse_subject(subject) is not None:
            return subject.strip()
        lvl = level or "project"
        proj_id: str | None = None
        if lvl == "project":
            proj_id = _resolve_project_id(ws, target_mm, start_dir, project)
            if proj_id is None:
                raise ValueError(
                    "not inside a registered project for bare subject; pass `path` inside a project, "
                    "`project`, `level='workspace'`, or qualify as `project:<id>/<subject>`"
                )
        return qualify_subject(
            subject,
            level=lvl,
            workspace_id=ws.workspace_id,
            project_id=proj_id,
            canonicalize=lambda s: target_mm._entity_resolver.resolve(s).entity_id,
        )

    if _MCP_API_VERSION == 2:
        server = _MCPServerBase(
            name="memorymesh",
            title="MemoryMesh Conflict-Aware Long-Term Memory",
            instructions=SERVER_INSTRUCTIONS,
        )
    else:
        server = _MCPServerBase(
            name="memorymesh",
            instructions=SERVER_INSTRUCTIONS,
        )

    _orig_server_tool = server.tool

    def _filtered_tool(*t_args: Any, **t_kwargs: Any):
        def _decorator(fn: Any) -> Any:
            tool_name = t_kwargs.get("name") or fn.__name__
            if resolved_profile == "full" or tool_name in CORE_MCP_TOOLS:
                return _orig_server_tool(*t_args, **t_kwargs)(fn)
            return fn
        return _decorator

    server.tool = _filtered_tool  # type: ignore[method-assign]

    @server.tool(description="Commit a structured factual claim and get the deterministic merge decision.")
    @_structured_errors
    def remember(
        subject: str,
        predicate: str,
        value: str,
        quote: str | None = None,
        evidence_basis: str = "OBSERVED",
        source_id: str | None = None,
        source_class: str = "AUTHORITATIVE_USER",
        context: dict[str, str] | None = None,
        valid_from: str | None = None,
        valid_to: str | None = None,
        event_type: str = "STATE",
        confidence_label: str = "EXTRACTED",
        depends_on: list[dict[str, Any]] | None = None,
        polarity: bool = True,
        path: str | None = None,
        project: str | None = None,
        level: str | None = None,
    ) -> dict[str, Any]:
        if level is not None and level not in LEVELS:
            raise ValueError(f"level must be one of {LEVELS}, got {level!r}")
        sc = SourceClass(source_class)
        ev_type = EventType(event_type)
        ext_label = ExtractionLabel(confidence_label)
        ev_basis = EvidenceBasis(evidence_basis)

        require_ws = bool(project is not None or level is not None)
        target_mm, ws, start_dir = _resolve_target(path, require_ws_if_missing=require_ws)
        norm_predicate = _normalize_predicate(predicate)
        raw_quote = quote if quote is not None else f"{subject} {norm_predicate}: {value}"
        suspicious_hits = detect_injections(f"{raw_quote}\n{value}\n{subject}")
        if suspicious_hits:
            sc = SourceClass.EXTERNAL_UNTRUSTED
        is_registered = resolved_agent in target_mm.trust_engine._agents_cfg
        if not is_registered and sc not in _UNREGISTERED_ALLOWED_CLASSES:
            return {
                "error": "source_class_not_allowed",
                "agent_id": resolved_agent,
                "source_class": sc.value,
                "detail": "Unregistered agent_id cannot write authoritative or verified source classes",
            }
        if not target_mm.trust_engine.is_source_class_allowed(resolved_agent, sc):
            return {
                "error": "source_class_not_allowed",
                "agent_id": resolved_agent,
                "source_class": sc.value,
            }
        # Rate limit check on rejected claims per agent (single SQL query)
        rejected_count = target_mm.store.count_rejected_by_agent(resolved_agent)
        if rejected_count >= target_mm.cfg.max_rejected_per_agent:
            return {"error": "rate_limit_exceeded", "rejected_count": rejected_count}

        qualified_subject = (
            _qualify_subject(
                subject,
                ws,
                target_mm,
                start_dir,
                project=project,
                level=level,
            )
            if (ws is not None and (not explicit_db or path is not None or require_ws))
            else subject
        )

        role = (
            Role.WEB
            if sc == SourceClass.EXTERNAL_UNTRUSTED
            else (
                Role.TOOL_OUTPUT
                if sc in {SourceClass.SYSTEM_OF_RECORD, SourceClass.VERIFIED_TOOL}
                else Role.USER
            )
        )
        scrubber = load_scrubber()
        clean_quote = scrub_secrets(scrubber(raw_quote))
        clean_value = scrub_secrets(scrubber(value))
        return target_mm.remember(
            subject=qualified_subject,
            predicate=norm_predicate,
            value=clean_value,
            quote=clean_quote,
            source_id=source_id or resolved_agent,
            source_class=sc,
            agent_id=resolved_agent,
            role=role,
            context=context,
            valid_from=valid_from,
            valid_to=valid_to,
            valid_from_explicit=(valid_from is not None),
            event_type=ev_type,
            extraction_label=ext_label,
            evidence_basis=ev_basis,
            depends_on=depends_on,
            polarity=bool(polarity),
        )

    @server.tool(
        description=(
            "Low-friction write: save a concise natural-language decision, convention, or preference "
            "with automatic secret scrubbing, predicate normalization, and rule extraction."
        )
    )
    @_structured_errors
    def remember_note(
        note: str,
        subject: str | None = None,
        predicate: str | None = None,
        context: dict[str, str] | None = None,
        event_type: str = "STATE",
        source_class: str = "AUTHORITATIVE_USER",
        path: str | None = None,
        project: str | None = None,
        level: str | None = None,
        ttl_days: int | None = None,
    ) -> dict[str, Any]:
        text = (note or "").strip()
        if not text:
            raise ValueError("note must be non-empty")

        scrubber = load_scrubber()
        clean_note = scrub_secrets(scrubber(text))
        eff_context = dict(context) if context else None
        if ttl_days is not None:
            if isinstance(ttl_days, bool) or not isinstance(ttl_days, int) or ttl_days <= 0:
                raise ValueError("ttl_days must be a positive integer")
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            try:
                expires_at = (_dt.now(_tz.utc) + _td(days=int(ttl_days))).strftime("%Y-%m-%dT%H:%M:%SZ")
            except OverflowError as exc:
                raise ValueError("ttl_days exceeds supported date range") from exc
            eff_context = dict(eff_context or {})
            eff_context["expires_at"] = expires_at

        # Resolve a sensible default subject if omitted
        target_mm = None
        proj_id: str | None = None
        eff_subject = (subject or "").strip()
        if not eff_subject:
            require_ws = bool(project is not None or level is not None)
            target_mm, ws, start_dir = _resolve_target(path, require_ws_if_missing=require_ws)
            if ws is not None:
                try:
                    proj_id = _resolve_project_id(ws, target_mm, start_dir, project)
                except Exception:
                    proj_id = None
            if proj_id:
                eff_subject = f"project:{proj_id}"
            elif ws is not None:
                eff_subject = f"workspace:{ws.workspace_id}"
            else:
                eff_subject = "general"

        def _refresh_summary() -> None:
            try:
                from memorymesh.context.summary import write_summary_file
                smm = target_mm
                if smm is None:
                    smm, _, _ = _resolve_target(path, require_ws_if_missing=False)
                db_p = getattr(smm, "_db_path_str", None)
                if db_p and db_p != ":memory:" and Path(db_p).parent.name == ".memorymesh":
                    write_summary_file(smm, Path(db_p).parent.parent, project_id=proj_id, create_dir=False)
            except Exception:
                pass

        # Try deterministic rule extraction when caller didn't specify a predicate
        if predicate is None:
            from datetime import datetime, timezone
            from memorymesh.capture.rule_extractor import extract_claims_rule_based

            extracted = extract_claims_rule_based(
                clean_note,
                occurred_at=datetime.now(timezone.utc),
                role=Role.USER,
                known_subjects=[eff_subject] if eff_subject else None,
            )
            if extracted:
                results = []
                for c in extracted[:5]:
                    c_subj = subject.strip() if (subject and subject.strip()) else (c.get("subject") or eff_subject)
                    c_pred = _normalize_predicate(c.get("predicate") or "decision_note")
                    c_val = str(c.get("value") or clean_note)
                    c_ctx = {**(c.get("context") or {}), **(eff_context or {})} or None
                    c_ev = c.get("event_type") or event_type
                    r = remember(
                        subject=c_subj,
                        predicate=c_pred,
                        value=c_val,
                        quote=clean_note,
                        source_class=source_class,
                        context=c_ctx,
                        event_type=c_ev if isinstance(c_ev, str) else c_ev.value,
                        path=path,
                        project=project,
                        level=level,
                    )
                    results.append(r)
                saved = sum(1 for r in results if not (isinstance(r, dict) and "error" in r))
                errors = [r for r in results if isinstance(r, dict) and "error" in r]
                if saved > 0:
                    _refresh_summary()
                return {
                    "mode": "extracted",
                    "saved": saved,
                    "failed": len(errors),
                    "errors": errors,
                    "scrubbed_note": clean_note,
                    "results": results,
                }

        res = remember(
            subject=eff_subject,
            predicate=_normalize_predicate(predicate or "decision_note"),
            value=clean_note,
            quote=clean_note,
            source_class=source_class,
            context=eff_context,
            event_type=event_type,
            path=path,
            project=project,
            level=level,
        )
        if isinstance(res, dict) and "error" in res:
            return res
        _refresh_summary()
        return {
            "mode": "note",
            "saved": 1,
            "scrubbed_note": clean_note,
            "result": res,
        }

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
        path: str | None = None,
        project: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        if context_mode not in {"applicable", "filter"}:
            raise ValueError(f"Invalid context_mode: {context_mode!r}")
        require_ws = bool(project is not None or scope is not None)
        target_mm, ws, start_dir = _resolve_target(path, require_ws_if_missing=require_ws)
        scope_ctx = (
            _resolve_scope(ws, target_mm, start_dir, project, scope)
            if (ws is not None and (not explicit_db or path is not None or require_ws))
            else None
        )
        return target_mm.recall(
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
            scope_ctx=scope_ctx,
        )

    @server.tool(description="Return the full chronological version chain for an entity and optional predicate.")
    @_structured_errors
    def history(
        subject: str,
        predicate: str | None = None,
        path: str | None = None,
        project: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        require_ws = bool(project is not None or scope is not None)
        target_mm, ws, start_dir = _resolve_target(path, require_ws_if_missing=require_ws)
        scope_ctx = (
            _resolve_scope(ws, target_mm, start_dir, project, scope)
            if (ws is not None and (not explicit_db or path is not None or require_ws))
            else None
        )
        return target_mm.history(subject=subject, predicate=predicate, scope_ctx=scope_ctx)

    @server.tool(description="Explain a fact's episode provenance, evidence, graph edges, and decisions.")
    @_structured_errors
    def explain(fact_id: str, path: str | None = None) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        return target_mm.explain(fact_id=fact_id)

    @server.tool(description="List open disputes and items in the human review queue.")
    @_structured_errors
    def list_disputes(
        path: str | None = None,
        project: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        require_ws = bool(project is not None or scope is not None)
        target_mm, ws, start_dir = _resolve_target(path, require_ws_if_missing=require_ws)
        scope_ctx = (
            _resolve_scope(ws, target_mm, start_dir, project, scope)
            if (ws is not None and (not explicit_db or path is not None or require_ws))
            else None
        )
        if scope_ctx is not None and "scope_ctx" in inspect.signature(target_mm.list_disputes).parameters:
            return target_mm.list_disputes(scope_ctx=scope_ctx)
        return target_mm.list_disputes()

    @server.tool(description="Admin-only: resolve an open dispute by selecting winner and loser claims.")
    @_structured_errors
    def resolve_dispute(
        winner_claim_id: str,
        loser_claim_ids: list[str],
        reason: str,
        path: str | None = None,
    ) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        return target_mm.resolve_dispute(
            winner_claim_id=winner_claim_id,
            loser_claim_ids=loser_claim_ids,
            reason=reason,
            resolver_agent_id=resolved_agent,
        )

    @server.tool(description="Admin-only: retract an episode and replay to remove its influence.")
    @_structured_errors
    def retract_episode(episode_id: str, reason: str, path: str | None = None) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        return target_mm.retract_episode(episode_id=episode_id, reason=reason, retracted_by=resolved_agent)

    @server.tool(description="Retract a single claim by claim_id without affecting other claims in the same episode.")
    @_structured_errors
    def retract_claim(claim_id: str, reason: str, path: str | None = None) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        res = target_mm.retract_claim(claim_id=claim_id, reason=reason, retracted_by=resolved_agent)
        try:
            from memorymesh.context.summary import write_summary_file

            db_p = getattr(target_mm, "_db_path_str", None)
            if db_p and db_p != ":memory:" and Path(db_p).parent.name == ".memorymesh":
                write_summary_file(target_mm, Path(db_p).parent.parent, create_dir=False)
        except Exception:
            pass
        return res

    @server.tool(description="Admin-only: tombstone an episode (redact raw text while preserving audit hash).")
    @_structured_errors
    def forget_episode(episode_id: str, reason: str, path: str | None = None) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        return target_mm.forget_episode(episode_id=episode_id, reason=reason, redacted_by=resolved_agent)

    @server.tool(description="Push local events to and pull remote events from the MemoryMesh hub.")
    @_structured_errors
    def sync(path: str | None = None) -> dict[str, Any]:
        target_mm, ws, _ = _resolve_target(path)
        hub = (
            resolved_hub
            or os.environ.get("MEMORYMESH_HUB_URL")
            or (read_hub_url(ws.mm_dir) if ws is not None else None)
        )
        if not hub:
            return {"status": "disabled", "reason": "MEMORYMESH_HUB_URL not set"}
        from memorymesh.sync.client import SyncClient

        token = resolved_hub_token if resolved_hub_token is not None else os.environ.get("MEMORYMESH_HUB_TOKEN")
        client = SyncClient(target_mm, hub_url=hub, agent_id=resolved_agent, token=token)
        try:
            return client.sync()
        finally:
            client.close()

    @server.tool(description="Ingest a JSON/JSONL session transcript file into MemoryMesh.")
    @_structured_errors
    def ingest_transcript(path: str, workspace_path: str | None = None) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(workspace_path)
        return _ingest_transcript(target_mm, path, agent_id=resolved_agent)

    @server.tool(description="Compare belief states between two timestamps (from_time -> to_time).")
    @_structured_errors
    def diff_beliefs(
        from_time: str,
        to_time: str,
        subject: str | None = None,
        path: str | None = None,
    ) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        return target_mm.diff(from_time=from_time, to_time=to_time, subject=subject)

    @server.tool(description="Export the derived memory graph as json, mermaid, graphml, or interactive html.")
    @_structured_errors
    def export_graph(
        fmt: str = "json",
        subject: str | None = None,
        as_of: str | None = None,
        include_historical: bool = False,
        layer: str = "all",
        output_path: str | None = None,
        path: str | None = None,
    ) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        content = target_mm.export_graph(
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

    @server.tool(description="Analyze graph communities, god nodes, code-chat bridges, and k-hop neighborhood.")
    @_structured_errors
    def graph_insights(
        subject: str | None = None,
        layer: str = "all",
        as_of: str | None = None,
        hops: int = 2,
        include_historical: bool = False,
        path: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        target_mm, ws, start_dir = _resolve_target(path)
        proj_id: str | None = project
        if proj_id is None and ws is not None:
            try:
                proj_id = _resolve_project_id(ws, target_mm, start_dir, project)
            except Exception:
                proj_id = None
        return target_mm.analyze_graph(
            as_of=as_of,
            layer=layer,
            include_historical=include_historical,
            subject=subject,
            hops=hops,
            project_id=proj_id,
        )

    @server.tool(description="Ask a natural-language question against bi-temporal context-aware memory.")
    @_structured_errors
    def ask(
        question: str,
        path: str | None = None,
        project: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        require_ws = bool(project is not None or scope is not None)
        target_mm, ws, start_dir = _resolve_target(path, require_ws_if_missing=require_ws)
        scope_ctx = (
            _resolve_scope(ws, target_mm, start_dir, project, scope)
            if (ws is not None and (not explicit_db or path is not None or require_ws))
            else None
        )
        return target_mm.ask(question=question, agent_id=resolved_agent, scope_ctx=scope_ctx)

    @server.tool(description="Verify an LLM draft against ACTIVE, negated, and historical memory beliefs.")
    @_structured_errors
    def verify_draft(
        draft_text: str,
        subject: str | None = None,
        project: str | None = None,
        path: str | None = None,
        scope: str | None = None,
    ) -> dict[str, Any]:
        require_ws = bool(project is not None or scope is not None)
        target_mm, ws, start_dir = _resolve_target(path, require_ws_if_missing=require_ws)
        scope_ctx = (
            _resolve_scope(ws, target_mm, start_dir, project, scope)
            if (ws is not None and (not explicit_db or path is not None or require_ws))
            else None
        )
        eff_project = project or (scope_ctx.project_id if scope_ctx is not None else None)
        if scope_ctx is not None and "scope_ctx" in inspect.signature(target_mm.verify_draft).parameters:
            return target_mm.verify_draft(
                draft_text=draft_text,
                subject=subject,
                project=eff_project,
                scope_ctx=scope_ctx,
            )
        return target_mm.verify_draft(draft_text=draft_text, subject=subject, project=eff_project)

    @server.tool(description="Admin-only: promote an unmapped predicate into the active schema.")
    @_structured_errors
    def promote_predicate(
        name: str,
        cardinality: str = "single",
        value_type: str = "string",
        aliases: list[str] | None = None,
        half_life_days: float | None = None,
        path: str | None = None,
    ) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        return target_mm.promote_predicate(
            name=name,
            cardinality=cardinality,
            value_type=value_type,
            aliases=aliases,
            half_life_days=half_life_days,
            admin_agent_id=resolved_agent,
        )

    @server.tool(description="Admin-only: bind a new alias to a canonical entity.")
    @_structured_errors
    def register_alias(
        canonical_entity: str,
        alias: str,
        entity_type: str = "Unknown",
        path: str | None = None,
    ) -> dict[str, Any]:
        target_mm, _, _ = _resolve_target(path)
        return target_mm.register_alias(
            canonical_entity=canonical_entity,
            alias=alias,
            entity_type=entity_type,
            admin_agent_id=resolved_agent,
        )

    register_workspace_tools(
        server,
        on_workspace=_on_workspace,
        allowed_tools=CORE_MCP_TOOLS if resolved_profile == "core" else None,
    )
    return server, mm


def main() -> None:
    transport = os.environ.get("MEMORYMESH_MCP_TRANSPORT", "stdio")
    server, _ = create_mcp_server()
    server.run(transport=transport)  # type: ignore[arg-type]


if __name__ == "__main__":
    main()
