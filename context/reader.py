"""Read-side seam adapting MemoryMesh.recall / brief / list_disputes and test doubles."""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any

from memorymesh.scope import ScopeContext


class ReadMismatch(Exception):
    pass


RECALL_ALIASES = {
    "query": ("query", "q", "text", "question"),
    "limit": ("limit", "top_k", "k", "max_results"),
    "scope_filter": ("scope_filter",),
}
BRIEF_ALIASES = {
    "limit": ("limit", "max_items", "top_k", "k"),
    "scope_filter": ("scope_filter",),
}


def get(obj: Any, *names: str, default: Any = None) -> Any:
    for n in names:
        if isinstance(obj, dict):
            if obj.get(n) is not None:
                return obj[n]
        else:
            v = getattr(obj, n, None)
            if v is not None:
                return v
    return default


def bind(fn: Any, values: dict, aliases: dict, required: tuple = ()) -> dict:
    params = inspect.signature(fn).parameters
    out = {}
    for key, value in values.items():
        if value is None:
            continue
        for alias in aliases.get(key, (key,)):
            if alias in params:
                out[alias] = value
                break
        else:
            if key in required:
                raise ReadMismatch(
                    f"{getattr(fn, '__qualname__', fn)}{inspect.signature(fn)} "
                    f"has none of {aliases[key]} for '{key}'"
                )
    return out


def _apply_scope_param(fn: Any, kwargs: dict, scope_filter: tuple | None) -> None:
    if scope_filter is None:
        return
    params = inspect.signature(fn).parameters
    if "scope_ctx" in params and "scope_ctx" not in kwargs:
        wid, pid, sc = scope_filter
        kwargs["scope_ctx"] = ScopeContext(workspace_id=wid, project_id=pid, scope=sc)
    elif "scope_filter" in params and "scope_filter" not in kwargs:
        kwargs["scope_filter"] = scope_filter


@dataclass(frozen=True)
class Fact:
    subject: str
    predicate: str
    value: str
    confidence: float = 0.0
    valid_from: str | None = None
    context: dict | None = None
    status: str | None = None
    claim_id: str | None = None


@dataclass(frozen=True)
class Dispute:
    subject: str
    predicate: str
    options: tuple[str, ...]
    dispute_id: str | None = None


def _float(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _items(result: Any, *keys: str) -> list:
    if result is None:
        return []
    if isinstance(result, (list, tuple)):
        return list(result)
    for k in keys:
        v = get(result, k)
        if isinstance(v, (list, tuple)):
            return list(v)
    return []


def normalize_beliefs(result: Any) -> list[Fact]:
    facts = []
    for b in _items(result, "primary_beliefs", "beliefs", "facts", "items", "results"):
        src = get(b, "claim")
        src = src if isinstance(src, dict) else b
        facts.append(
            Fact(
                subject=str(get(src, "subject", "entity", default="")),
                predicate=str(get(src, "predicate", "relation", default="")),
                value=str(get(src, "value", "object", default="")),
                confidence=_float(
                    get(b, "confidence", "score", default=get(src, "confidence", default=0.0))
                ),
                valid_from=get(src, "valid_from", "occurred_at"),
                status=get(src, "status"),
                claim_id=get(src, "claim_id", "fact_id", "id"),
                context=get(src, "context") if isinstance(get(src, "context"), dict) else None,
            )
        )
    return facts


def _option(o: Any) -> str:
    return o if isinstance(o, str) else str(get(o, "value", "object", default=o))


def normalize_disputes(result: Any) -> list[Dispute]:
    out = []
    for d in _items(result, "disputes", "items", "results"):
        opts = _items(d, "claims", "candidates", "values", "options")
        first = opts[0] if opts and isinstance(opts[0], dict) else (opts[0] if opts else None)
        subj = get(d, "subject", "entity")
        if not subj and first is not None:
            subj = get(first, "subject", "entity", default="")
        pred = get(d, "predicate")
        if not pred and first is not None:
            pred = get(first, "predicate", default="")
        out.append(
            Dispute(
                subject=str(subj or ""),
                predicate=str(pred or ""),
                options=tuple(_option(o) for o in opts),
                dispute_id=get(d, "dispute_id", "id"),
            )
        )
    return out


def recall(
    mesh: Any, query: str | None, limit: int = 30, scope_filter: tuple | None = None
) -> Any:
    values: dict[str, Any] = {"limit": limit, "scope_filter": scope_filter}
    req: tuple[str, ...] = ()
    if query is not None:
        values["query"] = query
        req = ("query",)
    kwargs = bind(mesh.recall, values, RECALL_ALIASES, required=req)
    params = inspect.signature(mesh.recall).parameters
    if "log_recall" in params:
        kwargs.setdefault("log_recall", False)
    _apply_scope_param(mesh.recall, kwargs, scope_filter)
    return mesh.recall(**kwargs)


def list_disputes(mesh: Any) -> list[Dispute]:
    return normalize_disputes(mesh.list_disputes())


def _brief_needs_subjects(fn: Any) -> bool:
    p = inspect.signature(fn).parameters.get("subjects")
    return p is not None and p.default is inspect.Parameter.empty


def brief_raw(mesh: Any, scope_filter: tuple | None = None) -> Any:
    brief_fn = getattr(mesh, "brief", None)
    if callable(brief_fn) and not _brief_needs_subjects(brief_fn):
        kwargs = bind(brief_fn, {"scope_filter": scope_filter}, BRIEF_ALIASES)
        _apply_scope_param(brief_fn, kwargs, scope_filter)
        return brief_fn(**kwargs)
    # Real MemoryMesh.brief requires an explicit subject list; query all active scoped facts via recall().
    params = inspect.signature(mesh.recall).parameters
    kwargs: dict[str, Any] = {}
    if "intent" in params:
        kwargs["intent"] = "current"
    if "log_recall" in params:
        kwargs["log_recall"] = False
    _apply_scope_param(mesh.recall, kwargs, scope_filter)
    return mesh.recall(**kwargs)


def brief(mesh: Any, scope_filter: tuple | None = None) -> tuple[str | None, list[Fact]]:
    raw = brief_raw(mesh, scope_filter)
    if isinstance(raw, str):
        return raw, []
    text = get(raw, "text", "markdown", "brief", "summary")
    return (text if isinstance(text, str) else None), normalize_beliefs(raw)
