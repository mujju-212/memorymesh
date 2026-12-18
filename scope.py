"""Subject qualification and scope filtering. Pure functions, no I/O."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

SCOPES = ("project", "workspace", "all")
LEVELS = ("project", "workspace")

_SUBJECT_RE = re.compile(r"^(workspace|project):([a-z0-9][a-z0-9_-]{0,62})(?:/(.*))?$", re.S)
_RESULT_LIST_KEYS = (
    "primary_beliefs", "disputes", "cascade_warnings", "stale_warnings", "provenance",
)
_SUBJECT_KEYS = ("subject", "subject_id", "entity", "entity_id")
_NESTED_KEYS = ("claim", "fact", "belief")


class ScopeError(ValueError):
    pass


@dataclass(frozen=True)
class ParsedSubject:
    kind: str  # "workspace" | "project"
    owner_id: str
    local: str


@dataclass(frozen=True)
class ScopeContext:
    workspace_id: str
    project_id: Optional[str]
    scope: str  # one of SCOPES

    def matches(self, subject: str) -> bool:
        return in_scope(
            subject,
            workspace_id=self.workspace_id,
            project_id=self.project_id,
            scope=self.scope,
        )


def normalize_scope(scope: str) -> str:
    if scope not in SCOPES:
        raise ScopeError(f"scope must be one of {SCOPES}, got {scope!r}")
    return scope


def parse_subject(subject: str) -> Optional[ParsedSubject]:
    m = _SUBJECT_RE.match(subject.strip())
    if not m:
        return None
    return ParsedSubject(kind=m.group(1), owner_id=m.group(2), local=m.group(3) or "")


def qualify(kind: str, owner_id: str, local: str) -> str:
    if kind not in LEVELS:
        raise ScopeError(f"kind must be one of {LEVELS}, got {kind!r}")
    local = local.strip().lstrip("/")
    return f"{kind}:{owner_id}/{local}" if local else f"{kind}:{owner_id}"


def qualify_subject(
    subject: str,
    *,
    level: str,
    workspace_id: str,
    project_id: Optional[str] = None,
    canonicalize: Optional[Callable[[str], str]] = None,
) -> str:
    """Prefix a bare subject with its owner.

    Already-qualified subjects are returned untouched. `canonicalize` (e.g. the entity
    alias resolver) is applied to the bare name BEFORE prefixing, so that aliases like
    'postgres' and 'PostgreSQL' still collapse to one entity inside the owner namespace.
    """
    if parse_subject(subject) is not None:
        return subject.strip()
    local = canonicalize(subject) if canonicalize else subject
    if level == "workspace":
        return qualify("workspace", workspace_id, local)
    if level == "project":
        if not project_id:
            raise ScopeError("project-level subject needs a project id")
        return qualify("project", project_id, local)
    raise ScopeError(f"level must be one of {LEVELS}, got {level!r}")


def in_scope(
    subject: str,
    *,
    workspace_id: str,
    project_id: Optional[str],
    scope: str,
    include_unscoped: bool = True,
) -> bool:
    """scope=project   -> this project + this workspace's shared facts
       scope=workspace -> only workspace-level facts
       scope=all       -> everything
       Unqualified (legacy) subjects stay visible so old data never silently disappears."""
    scope = normalize_scope(scope)
    if scope == "all":
        return True
    s = subject.strip()
    parsed = parse_subject(s)
    if parsed is None:
        s_low = s.lower()
        for kind in LEVELS:
            prefix = f"{kind}:"
            if s_low.startswith(prefix):
                owner = s[len(prefix):].split("/", 1)[0]
                if kind == "workspace":
                    return owner == workspace_id
                return scope == "project" and project_id is not None and owner == project_id
        return include_unscoped
    if parsed.kind == "workspace":
        return parsed.owner_id == workspace_id
    return scope == "project" and project_id is not None and parsed.owner_id == project_id


def subject_of(item: Any) -> Optional[str]:
    """Best-effort subject extraction from a result item (dict or object)."""
    if isinstance(item, dict):
        for key in _SUBJECT_KEYS:
            value = item.get(key)
            if isinstance(value, str) and value:
                return value
        for key in _NESTED_KEYS:
            inner = item.get(key)
            if isinstance(inner, dict):
                found = subject_of(inner)
                if found:
                    return found
        claims = item.get("claims")
        if isinstance(claims, list) and claims:
            found = subject_of(claims[0])
            if found:
                return found
        return None
    for key in _SUBJECT_KEYS:
        value = getattr(item, key, None)
        if isinstance(value, str) and value:
            return value
    return None


def _collect_fact_ids(item: Any, out_ids: set[str]) -> None:
    if isinstance(item, dict):
        fid = item.get("fact_id")
        if isinstance(fid, str) and fid:
            out_ids.add(fid)
        claims = item.get("claims")
        if isinstance(claims, list):
            for c in claims:
                _collect_fact_ids(c, out_ids)


def filter_items(items: Iterable[Any], ctx: ScopeContext) -> list[Any]:
    """Keep items in scope. Items whose subject can't be determined are kept."""
    if ctx.scope == "all":
        return list(items)
    kept = []
    for item in items:
        subject = subject_of(item)
        if subject is None or ctx.matches(subject):
            kept.append(item)
    return kept


def filter_recall_result(result: Any, ctx: ScopeContext) -> Any:
    """Post-filter a recall() result dict. Non-dict results are returned unchanged."""
    if ctx.scope == "all" or not isinstance(result, dict):
        return result
    out = dict(result)
    hidden = 0
    had_beliefs = bool(out.get("primary_beliefs"))
    removed_fact_ids: set[str] = set()
    for key in _RESULT_LIST_KEYS:
        items = out.get(key)
        if not isinstance(items, list):
            continue
        if key == "provenance":
            kept = []
            for item in items:
                subject = subject_of(item)
                if subject is not None:
                    if ctx.matches(subject):
                        kept.append(item)
                elif isinstance(item, dict) and item.get("fact_id") in removed_fact_ids:
                    continue
                else:
                    kept.append(item)
        else:
            kept = []
            for item in items:
                subject = subject_of(item)
                if subject is None or ctx.matches(subject):
                    kept.append(item)
                else:
                    _collect_fact_ids(item, removed_fact_ids)
        hidden += len(items) - len(kept)
        out[key] = kept
    if had_beliefs and not out.get("primary_beliefs") and "abstain" in out:
        out["abstain"] = True  # everything relevant was out of scope
    out["scope_info"] = {
        "scope": ctx.scope,
        "workspace_id": ctx.workspace_id,
        "project_id": ctx.project_id,
        "hidden_by_scope": hidden,
    }
    return out
