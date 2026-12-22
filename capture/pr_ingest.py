"""GitHub PR review and comment ingestion for MemoryMesh (`memorymesh ingest-pr`)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind, EventType, ExtractionLabel, Role, SourceClass, ensure_utc, iso_utc
from memorymesh.scan.injection import is_suspicious
from memorymesh.workspace import find_workspace, resolve_runtime_db_path

_USER_AGENT = "memorymesh-pr-ingest/1.0"
_GITHUB_API_BASE = "https://api.github.com"

_INLINE_SERVICE_RE = re.compile(
    r"\b(Server\s+[A-Za-z0-9_-]+|srv_[A-Za-z0-9_-]+|db-\d+|api-gateway|[a-z][a-z0-9]*(?:-[a-z0-9]+)+)\b"
)
_REJECTED_APPROACH_RE = re.compile(
    r"\b(?P<stmt>(?:rejected|decided\s+against|opted\s+against|ruled\s+out|abandoned)\s+[^.!?;]+)",
    re.I,
)
_EXPLICIT_ARCH_DECISION_RE = re.compile(
    r"\b(?:architectural\s+decision|architecture\s+decision|decision)\s*:\s*(?P<stmt>[^.!?\n]+)",
    re.I,
)
_INVARIANT_FALLBACK_RE = re.compile(
    r"\b(?P<stmt>(?:never\s+use|do\s+not\s+use|don't\s+use|must\s+not\s+use|avoid\s+using)\s+[^.!?;]+)",
    re.I,
)


def _github_get_json(url: str, token: str | None = None, timeout: float = 15.0) -> Any:
    headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "application/vnd.github+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = Request(url, headers=headers, method="GET")
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:200]
        except Exception:
            pass
        raise RuntimeError(f"GitHub API request failed ({exc.code}) for {url}: {body}") from exc
    except URLError as exc:
        raise RuntimeError(f"GitHub API connection error for {url}: {exc.reason}") from exc


def _resolve_token(token: str | None = None) -> str | None:
    return token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None


def fetch_github_prs(
    repo: str,
    *,
    pr_number: int | None = None,
    limit: int = 10,
    token: str | None = None,
    include_unmerged: bool = False,
) -> list[dict[str, Any]]:
    """Fetch merged PRs (or a specific PR) with review and issue comments from GitHub REST API."""
    clean_repo = repo.strip().strip("/")
    if not clean_repo or "/" not in clean_repo:
        raise ValueError(f"Expected repo in 'owner/name' format, got {repo!r}")

    tok = _resolve_token(token)
    raw_prs: list[dict[str, Any]] = []

    if pr_number is not None:
        pr = _github_get_json(f"{_GITHUB_API_BASE}/repos/{clean_repo}/pulls/{int(pr_number)}", token=tok)
        if isinstance(pr, dict) and (include_unmerged or (pr.get("merged_at") and not pr.get("draft"))):
            raw_prs.append(pr)
    else:
        per_page = min(max(int(limit) * 2, 20), 100)
        url = f"{_GITHUB_API_BASE}/repos/{clean_repo}/pulls?state=closed&sort=updated&direction=desc&per_page={per_page}"
        items = _github_get_json(url, token=tok)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and (include_unmerged or (item.get("merged_at") and not item.get("draft"))):
                    raw_prs.append(item)
                    if len(raw_prs) >= max(1, int(limit)):
                        break

    enriched: list[dict[str, Any]] = []
    for pr in raw_prs:
        num = pr.get("number")
        review_comments: list[dict[str, Any]] = []
        issue_comments: list[dict[str, Any]] = []
        if num is not None:
            try:
                rc = _github_get_json(f"{_GITHUB_API_BASE}/repos/{clean_repo}/pulls/{num}/comments", token=tok)
                if isinstance(rc, list):
                    review_comments = [c for c in rc if isinstance(c, dict)]
            except RuntimeError:
                pass
            try:
                ic = _github_get_json(f"{_GITHUB_API_BASE}/repos/{clean_repo}/issues/{num}/comments", token=tok)
                if isinstance(ic, list):
                    issue_comments = [c for c in ic if isinstance(c, dict)]
            except RuntimeError:
                pass
        rec = dict(pr)
        rec["review_comments"] = review_comments
        rec["issue_comments"] = issue_comments
        enriched.append(rec)

    return enriched


def _author_login(obj: dict[str, Any]) -> str:
    user = obj.get("user")
    if isinstance(user, dict):
        return str(user.get("login") or user.get("name") or "unknown")
    if isinstance(user, str) and user.strip():
        return user.strip()
    author = obj.get("author")
    if isinstance(author, dict):
        return str(author.get("login") or author.get("name") or "unknown")
    if isinstance(author, str) and author.strip():
        return author.strip()
    return "unknown"


def _iter_pr_comments(pr: dict[str, Any]) -> list[dict[str, Any]]:
    """Collect review, issue, discussion, and summary comments from a PR record."""
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for key in ("review_comments", "issue_comments", "comments", "reviews"):
        items = pr.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            body = str(item.get("body") or "").strip()
            if not body:
                continue
            cid = item.get("id")
            if cid is not None:
                cid_key = f"{key}:{cid}"
                if cid_key in seen_ids:
                    continue
                seen_ids.add(cid_key)
            out.append(
                {
                    "id": str(cid) if cid is not None else "",
                    "body": body,
                    "author": _author_login(item),
                    "path": str(item.get("path") or ""),
                    "url": str(item.get("html_url") or item.get("url") or ""),
                    "kind": "review_comment" if key in ("review_comments", "reviews") else "comment",
                }
            )
    return out


def _extract_pr_candidates(
    text: str,
    valid_from: str,
    *,
    default_subject: str,
) -> list[dict[str, Any]]:
    """Run rule_extractor plus PR-specific decision/rejected-approach/invariant fallbacks."""
    cleaned = text.strip()
    if not cleaned:
        return []

    known_subjects = [default_subject] if default_subject else None
    candidates = list(
        extract_claims_rule_based(
            cleaned,
            occurred_at=valid_from,
            role=Role.DOCUMENT,
            known_subjects=known_subjects,
        )
    )
    seen: set[tuple[str, str, str]] = {
        (
            str(c.get("subject") or "").strip().lower(),
            str(c.get("predicate") or "").strip().lower(),
            str(c.get("value") or "").strip().lower(),
        )
        for c in candidates
    }

    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", cleaned) if s.strip()]
    for sent in sentences:
        if is_suspicious(sent):
            continue
        m_inline = _INLINE_SERVICE_RE.search(sent)
        subj = " ".join(m_inline.group(1).split()) if m_inline else default_subject
        if not subj:
            continue

        for pat, pred, ev_type in (
            (_EXPLICIT_ARCH_DECISION_RE, "decision", EventType.STATE),
            (_REJECTED_APPROACH_RE, "rejected_approach", EventType.STATE),
            (_INVARIANT_FALLBACK_RE, "constraint", EventType.STATE),
        ):
            m = pat.search(sent)
            if not m:
                continue
            val = m.group("stmt").strip(" .,;")
            if not val:
                continue
            # Avoid duplicating a constraint already extracted by rule_extractor
            key = (subj.lower(), pred.lower(), val.lower())
            if key in seen:
                continue
            if pred == "constraint" and any(
                k[1] == "constraint" and (val.lower() in k[2] or k[2] in val.lower()) for k in seen
            ):
                continue
            seen.add(key)
            candidates.append(
                {
                    "subject": subj,
                    "predicate": pred,
                    "value": val,
                    "context": {},
                    "event_type": ev_type.value,
                    "valid_from": valid_from,
                    "valid_from_explicit": True,
                    "valid_to": None,
                    "extraction_label": ExtractionLabel.EXTRACTED.value,
                    "quote": sent,
                    "assertion": True,
                    "extractor_version": "pr-ingest-v1",
                }
            )

    return candidates


def _existing_pr_claim_keys(mm: MemoryMesh) -> set[tuple[str, str, str, str]]:
    """Build dedup set of (source_id, subject_lower, predicate_lower, value_lower) from stored claims."""
    keys: set[tuple[str, str, str, str]] = set()
    try:
        claim_events = mm.store.list_raw_events_by_kind(EventKind.CLAIM)
    except Exception:
        return keys
    for env in claim_events:
        if isinstance(env, dict):
            payload = env.get("payload") if isinstance(env.get("payload"), dict) else {}
        else:
            raw_p = getattr(env, "payload", None)
            payload = raw_p if isinstance(raw_p, dict) else {}
        src = str(payload.get("source_id") or "")
        if not src.startswith("github-pr:"):
            continue
        subj = str(payload.get("subject") or "").strip().lower()
        pred = str(payload.get("predicate") or "").strip().lower()
        val_raw = payload.get("value")
        if val_raw is None and payload.get("value_sha256"):
            try:
                val_raw = mm.store.get_blob(str(payload["value_sha256"]))
            except Exception:
                val_raw = ""
        val = str(val_raw or "").strip().lower()
        keys.add((src, subj, pred, val))
    return keys


def _resolve_pr_valid_from(pr: dict[str, Any]) -> str:
    """Safely parse PR timestamp across (merged_at, updated_at, created_at), falling back to now."""
    from datetime import datetime, timezone

    for key in ("merged_at", "updated_at", "created_at"):
        raw = pr.get(key)
        if not raw:
            continue
        try:
            return iso_utc(ensure_utc(raw))
        except (ValueError, TypeError, AttributeError):
            continue
    return iso_utc(datetime.now(timezone.utc))


def ingest_pr_records(
    mm: MemoryMesh,
    prs: list[dict[str, Any]],
    *,
    project_id: str | None = None,
    agent_id: str = "github-pr@local",
    include_unmerged: bool = False,
) -> dict[str, int]:
    """Ingest PR titles, bodies, review comments, and discussion comments into MemoryMesh."""
    existing_keys = _existing_pr_claim_keys(mm)
    prs_processed = 0
    comments_scanned = 0
    claims_ingested = 0
    skipped = 0

    for pr in prs:
        if not isinstance(pr, dict):
            continue
        if not include_unmerged and (pr.get("draft") or not pr.get("merged_at")):
            skipped += 1
            continue
        prs_processed += 1
        pr_number = pr.get("number")
        pr_url = str(pr.get("html_url") or pr.get("url") or "")
        pr_author = _author_login(pr)
        valid_from = _resolve_pr_valid_from(pr)
        default_subject = project_id or f"pr-{pr_number}" if pr_number is not None else "project"

        segments: list[dict[str, str]] = []
        title = str(pr.get("title") or "").strip()
        body = str(pr.get("body") or "").strip()
        if title or body:
            segments.append(
                {
                    "text": "\n".join(part for part in (title, body) if part),
                    "source_id": f"github-pr:{pr_number}:body" if pr_number is not None else "github-pr:body",
                    "author": pr_author,
                    "comment_id": "",
                    "comment_url": pr_url,
                }
            )

        for comment in _iter_pr_comments(pr):
            comments_scanned += 1
            cid = comment["id"] or str(comments_scanned)
            segments.append(
                {
                    "text": comment["body"],
                    "source_id": (
                        f"github-pr:{pr_number}:comment:{cid}"
                        if pr_number is not None
                        else f"github-pr:comment:{cid}"
                    ),
                    "author": comment["author"] or pr_author,
                    "comment_id": comment["id"],
                    "comment_url": comment["url"] or pr_url,
                }
            )

        for seg in segments:
            seg_suspicious = is_suspicious(seg["text"])
            seg_source_class = SourceClass.EXTERNAL_UNTRUSTED if seg_suspicious else SourceClass.DOCUMENT
            seg_role = Role.WEB if seg_suspicious else Role.DOCUMENT
            candidates = _extract_pr_candidates(seg["text"], valid_from, default_subject=default_subject)
            for cand in candidates:
                subj = str(cand.get("subject") or "").strip()
                pred = str(cand.get("predicate") or "").strip()
                val = str(cand.get("value") or "").strip()
                if not subj or not pred or not val:
                    skipped += 1
                    continue

                dedup_key = (seg["source_id"], subj.lower(), pred.lower(), val.lower())
                if dedup_key in existing_keys:
                    skipped += 1
                    continue

                ctx: dict[str, str] = {}
                raw_ctx = cand.get("context")
                if isinstance(raw_ctx, dict):
                    ctx.update({str(k): str(v) for k, v in raw_ctx.items() if v is not None and str(v) != ""})
                if pr_number is not None:
                    ctx["pr_number"] = str(pr_number)
                if pr_url:
                    ctx["pr_url"] = pr_url
                if seg["author"]:
                    ctx["author"] = seg["author"]
                if seg["comment_id"]:
                    ctx["comment_id"] = seg["comment_id"]

                mm.remember(
                    subject=subj,
                    predicate=pred,
                    value=val,
                    quote=str(cand.get("quote") or seg["text"]),
                    source_id=seg["source_id"],
                    source_class=seg_source_class,
                    agent_id=agent_id,
                    role=seg_role,
                    context=ctx,
                    valid_from=valid_from,
                    valid_from_explicit=True,
                    valid_to=cand.get("valid_to"),
                    event_type=cand.get("event_type") or EventType.STATE,
                    extraction_label=cand.get("extraction_label") or ExtractionLabel.EXTRACTED,
                    extractor_version=str(cand.get("extractor_version") or "pr-ingest-v1"),
                    occurred_at=valid_from,
                    raw_text=seg["text"],
                )
                existing_keys.add(dedup_key)
                claims_ingested += 1

    return {
        "prs_processed": prs_processed,
        "comments_scanned": comments_scanned,
        "claims_ingested": claims_ingested,
        "skipped": skipped,
    }


def _load_pr_json(path: str | Path) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    if isinstance(data, dict):
        if isinstance(data.get("prs"), list):
            return [item for item in data["prs"] if isinstance(item, dict)]
        return [data]
    raise ValueError(f"Unsupported PR JSON structure in {path}")


def cmd_ingest_pr(args: argparse.Namespace) -> int:
    pr_json = getattr(args, "pr_json", None)
    repo = getattr(args, "repo", None)
    if pr_json:
        prs = _load_pr_json(pr_json)
    elif repo:
        prs = fetch_github_prs(repo, pr_number=args.pr, limit=args.limit)
    else:
        print("error: provide either --pr-json <file> or --repo <owner/name>", file=sys.stderr)
        return 2

    db_path = resolve_runtime_db_path(getattr(args, "db", None), find_workspace())
    mm = MemoryMesh(db_path=db_path)
    try:
        result = ingest_pr_records(mm, prs, project_id=getattr(args, "project", None))
    finally:
        mm.close()

    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))
    else:
        print(
            f"Ingested PRs: prs_processed={result['prs_processed']} "
            f"comments_scanned={result['comments_scanned']} "
            f"claims_ingested={result['claims_ingested']} "
            f"skipped={result['skipped']}"
        )
    return 0


def register_ingest_pr_command(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "ingest-pr",
        help="Ingest merged GitHub PRs and review comments into MemoryMesh",
    )
    p.add_argument("--repo", default=None, help="GitHub repository in owner/name format")
    p.add_argument("--pr", type=int, default=None, help="Specific PR number to ingest")
    p.add_argument("--limit", type=int, default=10, help="Max merged PRs to fetch (default: 10)")
    p.add_argument("--pr-json", dest="pr_json", default=None, help="Path to local JSON file of PR records")
    p.add_argument("--project", default=None, help="Default project ID/subject for extracted claims")
    p.add_argument("--db", default=None, help="SQLite DB path (default: workspace DB)")
    p.add_argument("--json", action="store_true", help="Output JSON summary")
    p.set_defaults(func=cmd_ingest_pr)
