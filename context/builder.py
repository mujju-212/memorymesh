"""get_context: gather (impure, tolerant) -> render (pure, budgeted)."""
from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from memorymesh.context import reader
from memorymesh.context.reader import Dispute, Fact
from memorymesh.locate import Located, project_row
from memorymesh.scan.injection import is_suspicious
from memorymesh.scan.predicates import PREDICATES
from memorymesh.scope_sql import subject_visible
from memorymesh.tokens import estimate_tokens, truncate_to_tokens

SCANNER_PREDICATES = frozenset(PREDICATES.keys())
DEAD_STATUSES = {
    "HISTORICAL",
    "RETRACTED",
    "REJECTED",
    "QUARANTINED",
    "INVALIDATED_BY_CASCADE",
}
MORE_COST = 10
_FILE_MENTION_RE = re.compile(
    r"(?<![\w./@-])(?:(?:\.\.?/)+|/)?(?:[\w-]+/)*[\w-]+(?:\.[\w-]+)*\.(?:py|tsx|ts|jsx|js|mjs|cjs|go|rs)\b(?!\.\w)"
)

_PROFILE = [
    ("project_name", "name", "v"),
    ("project_version", "version", "v"),
    ("python_requires", "python", "v"),
    ("python_version_pin", "python pin", "v"),
    ("go_version", "go", "v"),
    ("go_toolchain", "go toolchain", "v"),
    ("rust_edition", "rust edition", "v"),
    ("rust_requires", "rust msrv", "v"),
    ("build_backend", "build", "v"),
    ("license", "license", "v"),
    ("entrypoint", "entrypoints", "lv"),
    ("tool_configured", "tools", "l"),
    ("dependency_spec", "deps", "lv"),
    ("requirements_spec", "python deps", "lv"),
    ("docker_base_image", "docker base", "v"),
    ("compose_image", "compose images", "lv"),
    ("exposes_port", "exposes", "v"),
    ("publishes_port", "publishes", "v"),
    ("ci_configured", "ci", "l"),
    ("ci_python_matrix", "ci python", "v"),
    ("ci_test_command", "ci test", "v"),
    ("make_target_command", "make", "lv"),
    ("env_var_declared", "env vars", "l"),
]


@dataclass
class Inputs:
    project_id: str
    workspace_id: str
    initialised: bool = True
    last_scan_at: str | None = None
    last_commit: str | None = None
    head: str | None = None
    query: str | None = None
    scope: str = "project"
    findings: list = field(default_factory=list)
    pending: list = field(default_factory=list)
    disputes: list = field(default_factory=list)
    cascade_warnings: list = field(default_factory=list)
    facts: list = field(default_factory=list)
    brief_text: str | None = None
    enrich_text: str | None = None
    diagnostics: list = field(default_factory=list)


@dataclass
class Section:
    key: str
    title: str
    lines: list[str]
    share: float


@dataclass
class ContextResult:
    text: str
    tokens: int
    budget: int
    project_id: str
    included: list[str]
    omitted: dict[str, int]
    diagnostics: list[str]

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


def short_subject(subject: str) -> str:
    m = re.match(r"(?:project|workspace):[^/]+/(.*)$", subject)
    if m:
        return m.group(1)
    if re.match(r"^(?:project|workspace):[^/]+$", subject):
        return "<root>"
    return subject


def _clip(s: object, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _short(local: object) -> str:
    return re.split(r"[:/]", str(local))[-1] if local else ""


def _item(mode: str, f: dict) -> str:
    value = "" if f.get("value") is None else str(f["value"]).strip()
    if value.lower() == "true":
        value = ""
    local = f.get("local") if f.get("local") is not None else f.get("subject_local")
    name = _short(local)
    if mode == "v":
        return value or name
    if mode == "l":
        return name or value
    if not name:
        return value
    if not value:
        return name
    return f"{name}{value}" if value[0] in "<>=!~^" else f"{name} {value}"


def profile_lines(findings: list, max_items: int = 12) -> list[str]:
    by_pred: dict[str, list] = {}
    for f in findings:
        by_pred.setdefault(str(f.get("predicate")), []).append(f)
    lines = []
    for pred, label, mode in _PROFILE:
        items: list[str] = []
        for f in by_pred.get(pred, ()):
            it = _clip(_item(mode, f), 60)
            if it and it not in items:
                items.append(it)
        if not items:
            continue
        shown, extra = items[:max_items], len(items) - max_items
        lines.append(
            f"- {label}: {', '.join(shown)}" + (f" (+{extra} more)" if extra > 0 else "")
        )
    return lines


def _recency(valid_from, now: datetime) -> float:
    try:
        dt = datetime.fromisoformat(str(valid_from).replace("Z", "+00:00"))
    except ValueError:
        return 0.5
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return 0.5 ** (max(0.0, (now - dt).total_seconds() / 86400) / 90.0)


_PINNED_RULE_PREDICATES: frozenset[str] = frozenset({
    "invariant",
    "security_policy",
    "constraint",
    "forbidden_tool",
    "convention",
})


def rank_facts(facts: list, now: datetime | None = None) -> list:
    now = now or datetime.now(timezone.utc)
    def _score(f) -> float:
        pred = str(getattr(f, "predicate", "") or "").removeprefix("unmapped:").lower()
        pin = 0.55 if pred in _PINNED_RULE_PREDICATES else 0.0
        return pin + 0.65 * f.confidence + 0.35 * _recency(f.valid_from, now)
    return sorted(facts, key=lambda f: -_score(f))


def _fact_line(f: Fact) -> str:
    bits = []
    ctx = getattr(f, "context", None)
    if isinstance(ctx, dict) and ctx:
        ctx_s = ",".join(f"{k}={v}" for k, v in sorted(ctx.items()) if v)
        if ctx_s:
            bits.append(ctx_s)
    if f.confidence:
        bits.append(f"conf {f.confidence:.2f}")
    if f.valid_from:
        bits.append(str(f.valid_from)[:10])
    meta = f"  ({', '.join(bits)})" if bits else ""
    return f"- {short_subject(f.subject)} · {f.predicate}: {_clip(f.value, 200)}{meta}"


def _dispute_line(d: Dispute) -> str:
    opts = " vs ".join(_clip(o, 80) for o in d.options) or "(values unavailable)"
    ref = f" [{d.dispute_id}]" if d.dispute_id else ""
    return f"- {short_subject(d.subject)} · {d.predicate}: {opts}{ref}"


def _to_dict(obj) -> dict:
    if isinstance(obj, dict):
        return obj
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if hasattr(obj, "_asdict"):
        return obj._asdict()
    if hasattr(obj, "keys"):
        try:
            return dict(obj)
        except Exception:
            pass
    return dict(vars(obj)) if hasattr(obj, "__dict__") else {"text": str(obj)}


def _flatten(raw):
    if raw is None:
        return
    if isinstance(raw, dict):
        if "predicate" in raw:
            yield raw
        else:
            for v in raw.values():
                yield from _flatten(v)
    elif isinstance(raw, (list, tuple)):
        for x in raw:
            yield from _flatten(x)
    else:
        yield raw


def _pending_line(item) -> str:
    d = _to_dict(item)
    ref = d.get("ref") or d.get("id") or d.get("key")
    payload = d.get("payload") if isinstance(d.get("payload"), dict) else d
    text = None
    if isinstance(payload, dict) and payload.get("action") and payload.get("path"):
        text = f"{payload['action']} {payload['path']}"
    elif isinstance(payload, dict) and payload.get("subject"):
        text = payload["subject"]
    if not text:
        text = next(
            (
                d[k]
                for k in ("summary", "message", "text", "title", "description", "kind")
                if d.get(k)
            ),
            None,
        )
    if text is None:
        text = json.dumps(d, default=str)[:160]
    return f"- [{ref}] {_clip(text, 200)}" if ref else f"- {_clip(text, 200)}"


def _read_findings(reg, pid: str, diag: list[str]) -> list[dict]:
    try:
        raw = reg.get_findings(pid)
    except TypeError:
        try:
            raw = [
                reg.get_findings(pid, reader.get(fe, "path"))
                for fe in reg.list_files(pid, status="active")
            ]
        except Exception as e:
            diag.append(f"findings unavailable: {e}")
            return []
    except Exception as e:
        diag.append(f"findings unavailable: {e}")
        return []
    return [_to_dict(x) for x in _flatten(raw)]


def _read_pending(reg, pid: str, diag: list[str]) -> list[str]:
    try:
        try:
            raw = reg.list_pending(pid)
        except TypeError:
            raw = [
                p
                for p in reg.list_pending()
                if reader.get(p, "project_id", default=pid) == pid
            ]
        return [_pending_line(p) for p in raw]
    except Exception as e:
        diag.append(f"pending unavailable: {e}")
        return []


def gather(
    loc: Located,
    *,
    query: str | None = None,
    scope: str = "project",
    mesh=None,
    fact_limit: int = 30,
    now: datetime | None = None,
) -> Inputs:
    pid, wid = loc.project_id, loc.ws.workspace_id
    diag: list[str] = []
    row = project_row(loc.db_path, pid) or {}
    inp = Inputs(
        project_id=pid,
        workspace_id=wid,
        initialised=bool(row.get("last_scan_at")),
        last_scan_at=row.get("last_scan_at"),
        last_commit=row.get("last_commit"),
        query=query,
        scope=scope,
    )
    try:
        from memorymesh.scan.gitinfo import head_commit

        inp.head = head_commit(loc.project_dir)
    except Exception:
        pass

    try:
        reg = loc.registry()
        if inp.initialised:
            inp.findings = _read_findings(reg, pid, diag)
        inp.pending = _read_pending(reg, pid, diag)
    except Exception as e:
        diag.append(f"registry: {e}")

    enrich = loc.ws.mm_dir / f"init-brief-{pid}.md"
    if enrich.is_file():
        try:
            inp.enrich_text = enrich.read_text("utf-8", errors="replace")[:20000]
        except OSError:
            pass

    visible = lambda s: subject_visible(s or "", wid, pid, scope)
    sf = (wid, pid, scope)
    opened = False
    try:
        if mesh is None:
            from memorymesh.scan.emit import open_engine

            mesh, opened = open_engine(loc.db_path), True
    except Exception as e:
        diag.append(f"engine unavailable: {e}")
        mesh = None
    try:
        if mesh is not None:
            try:
                inp.disputes = [
                    d
                    for d in reader.list_disputes(mesh)
                    if visible(d.subject)
                    and not is_suspicious(d.subject)
                    and not any(is_suspicious(o) for o in d.options)
                ]
            except Exception as e:
                diag.append(f"disputes: {e}")
            try:
                if hasattr(mesh, "store") and hasattr(mesh.store, "list_facts"):
                    from memorymesh.core.retrieval import is_fact_expired as _is_fact_expired

                    ref_now = now or datetime.now(timezone.utc)
                    raw_casc = mesh.store.list_facts(statuses=["INVALIDATED_BY_CASCADE"])
                    inp.cascade_warnings = [
                        f
                        for f in raw_casc
                        if isinstance(f, dict)
                        and visible(str(f.get("entity_id") or ""))
                        and not _is_fact_expired(f, ref_now)
                        and not is_suspicious(str(f.get("entity_id") or ""))
                        and not is_suspicious(str(f.get("value") or ""))
                    ]
            except Exception as e:
                diag.append(f"cascade_warnings: {e}")
            facts: list[Fact] = []
            try:
                if query:
                    facts = reader.normalize_beliefs(
                        reader.recall(mesh, query, fact_limit * 3, sf)
                    )
                    if hasattr(mesh, "store") and hasattr(mesh.store, "search_fts") and hasattr(mesh.store, "list_facts"):
                        try:
                            from memorymesh.codegraph.store import CodeGraphStore
                            from memorymesh.search.hybrid import VectorIndex, hybrid_search

                            file_mentions = _FILE_MENTION_RE.findall(query)
                            nearby = CodeGraphStore(loc.db_path).nearby_fact_ids(pid, file_mentions) if file_mentions else []
                            vi = VectorIndex(loc.db_path)
                            if hasattr(vi, "has_vectors"):
                                has_vec = bool(vi.has_vectors())
                            else:
                                try:
                                    import sqlite3

                                    with sqlite3.connect(str(loc.db_path), timeout=5.0) as _conn:
                                        has_vec = (
                                            _conn.execute("SELECT 1 FROM ws_claim_vec LIMIT 1").fetchone()
                                            is not None
                                        )
                                except Exception:
                                    has_vec = False
                            if has_vec:
                                hyb = hybrid_search(
                                    mesh,
                                    vi,
                                    query,
                                    limit=fact_limit * 2,
                                    scope_filter=sf,
                                    extra_fact_ids=nearby,
                                )
                            else:
                                hyb = []
                            hyb_facts = [
                                Fact(
                                    subject=str(f["entity_id"]),
                                    predicate=str(f["predicate"]),
                                    value=str(f["value"]),
                                    confidence=float(f.get("confidence", 0.0)),
                                    valid_from=f.get("valid_from"),
                                    status=f.get("status"),
                                    claim_id=f.get("fact_id"),
                                )
                                for f in hyb
                            ]
                            seen_keys = {
                                (hf.claim_id or f"{hf.subject}|{hf.predicate}|{hf.value}")
                                for hf in hyb_facts
                            }
                            merged = list(hyb_facts)
                            for bf in facts:
                                key = bf.claim_id or f"{bf.subject}|{bf.predicate}|{bf.value}"
                                if key not in seen_keys:
                                    seen_keys.add(key)
                                    merged.append(bf)
                            facts = merged
                        except Exception as e:
                            diag.append(f"hybrid_search fallback: {e}")
                else:
                    text, facts = reader.brief(mesh, sf)
                    if text and not facts and len(loc.projects) <= 1:
                        inp.brief_text = text
                    elif text and not facts:
                        diag.append("brief text skipped (multi-project workspace)")
            except Exception as e:
                diag.append(f"facts: {e}")
            facts = [
                f
                for f in facts
                if visible(f.subject)
                and f.predicate not in SCANNER_PREDICATES
                and (f.status or "").upper() not in DEAD_STATUSES
                and not is_suspicious(f.value)
                and not is_suspicious(f.subject)
                and not is_suspicious(f.predicate)
            ]
            inp.facts = (facts if query else rank_facts(facts, now=now))[:fact_limit]
    finally:
        if opened and callable(getattr(mesh, "close", None)):
            try:
                mesh.close()
            except Exception:
                pass
    inp.diagnostics = diag
    return inp


def _header(inp: Inputs) -> str:
    lines = [f"# MemoryMesh — project `{inp.project_id}` (workspace `{inp.workspace_id}`)"]
    if not inp.initialised:
        lines.append("WARNING: this project has not been scanned yet. Call `init_project`.")
    else:
        s = f"Scanned {inp.last_scan_at or 'unknown time'}"
        if inp.last_commit:
            s += f" at commit {inp.last_commit[:8]}"
        if inp.head and inp.last_commit and inp.head != inp.last_commit:
            s += f" — STALE (HEAD is {inp.head[:8]}); call `update_project`"
        lines.append(s)
    if inp.query:
        lines.append(f"Query: {_clip(inp.query, 120)}")
    return "\n".join(lines)


def _footer(inp: Inputs, omitted: dict) -> str:
    parts = [
        "_`get_context(query=…)` for detail · `remember` to record decisions/conventions "
        "(never secrets) · `update_project` after big config changes._"
    ]
    if omitted:
        parts.append(
            "_Omitted for budget: " + ", ".join(f"{k} (+{n})" for k, n in omitted.items()) + "._"
        )
    if inp.diagnostics:
        parts.append("_Notes: " + "; ".join(_clip(d, 120) for d in inp.diagnostics[:2]) + "_")
    return "\n".join(parts)


def _sections(inp: Inputs) -> list[Section]:
    out: list[Section] = []
    if inp.enrich_text:
        out.append(
            Section(
                "enrichment",
                "## First-time setup — read these docs, record what matters, "
                "then `project_pending(ack=['enrichment'])`",
                inp.enrich_text.splitlines(),
                0.35,
            )
        )
    if inp.pending:
        out.append(
            Section(
                "pending",
                "## Needs your attention (then ack via `project_pending`)",
                inp.pending,
                0.2,
            )
        )
    if inp.disputes:
        out.append(
            Section(
                "disputes",
                "## Open disputes — don't assume either side; ask the user",
                [_dispute_line(d) for d in inp.disputes],
                0.2,
            )
        )
    if inp.cascade_warnings:
        casc_lines = []
        for cw in inp.cascade_warnings:
            ent = short_subject(str(cw.get("entity_id") or ""))
            pred = str(cw.get("predicate") or "")
            val = _clip(cw.get("value"), 120)
            reason = _clip(cw.get("status_reason") or "dependency changed", 80)
            casc_lines.append(f"- {ent} · {pred}: {val} (INVALIDATED_BY_CASCADE: {reason})")
        out.append(
            Section(
                "cascade_warnings",
                "## Cascade warnings — dependency changed",
                casc_lines,
                0.2,
            )
        )
    profile = Section(
        "profile", "## Project profile (from files)", profile_lines(inp.findings), 0.3
    )
    facts = Section(
        "facts",
        "## Remembered facts" + (" relevant to the query" if inp.query else ""),
        [_fact_line(f) for f in inp.facts],
        0.35,
    )
    out.extend([facts, profile] if inp.query else [profile, facts])
    if inp.brief_text and not inp.facts:
        out.append(Section("brief", "## Brief", inp.brief_text.splitlines(), 0.25))
    return out


def _fit(lines: list[str], allowed: int) -> tuple[list[str], int]:
    kept, used = [], 0
    for ln in lines:
        c = estimate_tokens(ln) + 1
        if used + c > allowed:
            break
        kept.append(ln)
        used += c
    return kept, used


def render(inp: Inputs, budget_tokens: int = 1500) -> ContextResult:
    budget = max(1, int(budget_tokens))
    header = _header(inp)
    remaining = max(0, budget - estimate_tokens(header) - estimate_tokens(_footer(inp, {})) - 30)
    out, included, omitted, carry = [header], [], {}, 0
    active_secs = [s for s in _sections(inp) if s.lines]
    total_share = sum(s.share for s in active_secs) or 1.0
    for idx_s, s in enumerate(active_secs):
        if idx_s == len(active_secs) - 1:
            allowed = remaining
        else:
            norm_share = s.share / total_share
            allowed = min(remaining, int(budget * norm_share) + carry)
        title_cost = estimate_tokens(s.title) + 1
        kept, used = _fit(s.lines, allowed - title_cost)
        more = len(kept) < len(s.lines)
        if more:
            kept, used = _fit(s.lines, allowed - title_cost - MORE_COST)
        if not kept:
            omitted[s.key] = len(s.lines)
            carry = allowed
            continue
        out.append(s.title)
        out.extend(kept)
        consumed = title_cost + used
        if more:
            out.append(f"…(+{len(s.lines) - len(kept)} more)")
            omitted[s.key] = len(s.lines) - len(kept)
            consumed += MORE_COST
        included.append(s.key)
        remaining -= consumed
        carry = max(0, allowed - consumed)
    out.append(_footer(inp, omitted))
    text = truncate_to_tokens("\n".join(out), budget)
    return ContextResult(
        text=text,
        tokens=estimate_tokens(text),
        budget=budget,
        project_id=inp.project_id,
        included=included,
        omitted=omitted,
        diagnostics=inp.diagnostics,
    )


def build_context(
    loc: Located,
    *,
    query: str | None = None,
    budget_tokens: int = 1500,
    scope: str = "project",
    mesh=None,
    now: datetime | None = None,
) -> ContextResult:
    return render(gather(loc, query=query, scope=scope, mesh=mesh, now=now), budget_tokens)
