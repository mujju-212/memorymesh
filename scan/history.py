"""Chronological git-history backfill for scanned project manifests and branch milestones."""
from __future__ import annotations

import hashlib
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Optional, Sequence

from memorymesh.registry import PairState, ProjectRegistry, StoredFinding
from memorymesh.scan import gitinfo
from memorymesh.scan.diff import diff_findings, key_of
from memorymesh.scan.emit import EmitItem, EmitReceipt, Gateway
from memorymesh.scan.model import MAX_QUOTE, Finding, ScanCtx, ScanError, Scanner
from memorymesh.scan.runner import _looks_scrubbed, load_scrubber
from memorymesh.scan.scanners import SCANNERS, scanners_for
from memorymesh.scan.walker import MAX_FILE_BYTES, is_sensitive
from memorymesh.workspace import DEFAULT_IGNORE

_MERGE_BRANCH_RE = re.compile(
    r"^Merge\s+(?:branch\s+'([^']+)'|pull request\s+#\d+\s+from\s+([^\s]+)|remote-tracking branch\s+'([^']+)')",
    re.I,
)
_PY_IMAGE_RE = re.compile(r"^python:(\d+\.\d+)(?:\.\d+)?(?:-[a-z0-9._-]+)?$", re.I)
_PY_REQ_RE = re.compile(r"(?:==|>=|~=|<=|>)?\s*v?(\d+\.\d+)", re.I)


@dataclass(frozen=True)
class CommitRef:
    sha: str
    committed_at: datetime
    refs: str
    subject: str
    is_merge: bool
    changed_paths: tuple[str, ...]


@dataclass
class ManifestHistoryReport:
    commits_inspected: int = 0
    commits_replayed: int = 0
    claims_emitted: int = 0
    historical_transitions: int = 0
    branch_milestones: int = 0
    pair_states: dict[tuple[str, str], PairState] = field(default_factory=dict)
    receipts: list[EmitReceipt] = field(default_factory=list)


def _git_bytes(root: Path, *args: str, timeout: int = 30) -> Optional[bytes]:
    try:
        p = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if p.returncode != 0:
        return None
    return p.stdout


def _discover_relevant_commits(
    root: Path,
    *,
    since: Optional[str] = None,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    scanners: Sequence[Scanner] = SCANNERS,
    max_commits: int = 30,
) -> tuple[int, list[CommitRef]]:
    if max_commits <= 0 or not gitinfo.is_repo(root):
        return 0, []
    rng = [f"{since}..HEAD"] if (since and gitinfo.commit_exists(root, since)) else []
    scan_window = max(int(max_commits) * 6, 200)
    raw = _git_bytes(
        root,
        "log",
        "--reverse",
        "--topo-order",
        f"-n{scan_window}",
        "--format=%H%x1f%cI%x1f%D%x1f%P%x1f%s%x1e",
        *rng,
    )
    if not raw:
        return 0, []

    ignore_set = set(ignore)
    inspected = 0
    relevant: list[CommitRef] = []
    prev_dt: Optional[datetime] = None

    for rec in raw.decode("utf-8", errors="replace").split("\x1e"):
        rec = rec.strip("\r\n")
        if not rec.strip():
            continue
        parts = (rec.split("\x1f") + ["", "", "", "", ""])[:5]
        sha, iso_str, refs, parents_str, subject = (p.strip() for p in parts)
        if not sha:
            continue
        inspected += 1
        try:
            dt = datetime.fromisoformat(iso_str).astimezone(timezone.utc)
        except ValueError:
            continue
        if prev_dt is not None and dt <= prev_dt:
            dt = prev_dt + timedelta(milliseconds=1)
        prev_dt = dt

        is_merge = len(parents_str.split()) > 1 or bool(_MERGE_BRANCH_RE.match(subject))
        diff_raw = _git_bytes(
            root, "diff-tree", "--root", "--no-commit-id", "--name-only", "-r", "-z", sha
        )
        changed: list[str] = []
        if diff_raw:
            for p_bytes in diff_raw.split(b"\x00"):
                if not p_bytes:
                    continue
                rel = p_bytes.decode("utf-8", errors="surrogateescape")
                p_parts = PurePosixPath(rel).parts
                if any(part in ignore_set for part in p_parts):
                    continue
                if is_sensitive(rel):
                    continue
                if scanners_for(rel, scanners):
                    changed.append(rel)

        if changed or is_merge:
            relevant.append(
                CommitRef(
                    sha=sha,
                    committed_at=dt,
                    refs=refs,
                    subject=subject,
                    is_merge=is_merge,
                    changed_paths=tuple(sorted(set(changed))),
                )
            )

    if len(relevant) > max_commits:
        # Keep oldest anchor commit + most recent (max_commits - 1) so initial baseline & latest history survive
        relevant = [relevant[0], *relevant[-(max_commits - 1) :]]
    return inspected, relevant


def _commit_tree_manifest_files(
    root: Path,
    sha: str,
    ignore_set: set[str],
    scanners: Sequence[Scanner],
) -> list[str]:
    raw = _git_bytes(root, "ls-tree", "-r", "-z", "--name-only", sha)
    if not raw:
        return []
    out: list[str] = []
    for p_bytes in raw.split(b"\x00"):
        if not p_bytes:
            continue
        rel = p_bytes.decode("utf-8", errors="surrogateescape")
        p_parts = PurePosixPath(rel).parts
        if any(part in ignore_set for part in p_parts):
            continue
        if is_sensitive(rel):
            continue
        if scanners_for(rel, scanners):
            out.append(rel)
    return sorted(out)


def _infer_runtime_dependencies(
    project_id: str,
    findings_by_pair: dict[tuple[str, str], list[Finding]],
) -> dict[tuple[str, str, str], tuple[dict[str, Any], ...]]:
    """Attach compatible runtime `depends_on` conditions (e.g. Python Dockerfile -> python_requires/pin)."""
    pin_val: Optional[str] = None
    req_val: Optional[str] = None
    for flist in findings_by_pair.values():
        for f in flist:
            if f.local == "" and f.predicate == "python_version_pin":
                pin_val = f.value
            elif f.local == "" and f.predicate == "python_requires":
                req_val = f.value

    if not pin_val and not req_val:
        return {}

    deps: dict[tuple[str, str, str], tuple[dict[str, Any], ...]] = {}
    pin_mm = None
    if pin_val:
        m_p = _PY_REQ_RE.search(pin_val)
        pin_mm = m_p.group(1) if m_p else None
    req_mm = None
    if req_val:
        m_r = _PY_REQ_RE.search(req_val)
        req_mm = m_r.group(1) if m_r else None

    for flist in findings_by_pair.values():
        for f in flist:
            if f.predicate != "docker_base_image":
                continue
            m_img = _PY_IMAGE_RE.match(f.value.strip())
            if not m_img:
                continue
            img_mm = m_img.group(1)
            conds: list[dict[str, Any]] = []
            if pin_val and pin_mm == img_mm:
                conds.append(
                    {
                        "entity": f"project:{project_id}",
                        "predicate": "python_version_pin",
                        "op": "==",
                        "value": pin_val,
                    }
                )
            elif req_val and req_mm == img_mm:
                conds.append(
                    {
                        "entity": f"project:{project_id}",
                        "predicate": "python_requires",
                        "op": "==",
                        "value": req_val,
                    }
                )
            if conds:
                deps[key_of(f)] = tuple(conds)
    return deps


def attach_manifest_dependencies(
    project_id: str,
    findings_by_pair: dict[tuple[str, str], list[Finding]],
) -> dict[tuple[str, str, str], tuple[dict[str, Any], ...]]:
    """Public helper for attaching manifest cross-file `depends_on` conditions."""
    return _infer_runtime_dependencies(project_id, findings_by_pair)


def _merge_branch_name(subject: str) -> Optional[str]:
    m = _MERGE_BRANCH_RE.match(subject)
    if not m:
        return None
    for grp in m.groups():
        if grp:
            return grp.strip()
    return None


def backfill_manifest_history(
    root: Path,
    project_id: str,
    *,
    gateway: Gateway,
    registry: ProjectRegistry,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    scanners: Sequence[Scanner] = SCANNERS,
    max_commits: int = 30,
    since: Optional[str] = None,
    scrub: Optional[Callable[[str], str]] = None,
) -> ManifestHistoryReport:
    """Replay historical git commits affecting scanned manifests in chronological order."""
    root = Path(root).resolve()
    rep = ManifestHistoryReport()
    inspected, commits = _discover_relevant_commits(
        root, since=since, ignore=ignore, scanners=scanners, max_commits=max_commits
    )
    rep.commits_inspected = inspected
    if not commits:
        return rep

    scrubber = scrub or load_scrubber()
    ignore_set = set(ignore)

    # Seed with any already-stored findings for incremental backfill (`since != None`)
    existing_findings = registry.get_findings(project_id)
    current_rows: dict[tuple[str, str], list[StoredFinding]] = {
        k: list(v) for k, v in existing_findings.items()
    }
    current_meta: dict[tuple[str, str], tuple[str, int, str, Optional[str]]] = {
        (fe.path, fe.scanner): (fe.sha256, fe.size or 0, fe.scanner_version, fe.episode_id)
        for fe in registry.list_files(project_id, status="active")
        if fe.scanner != "doc"
    }

    for c in commits:
        commit_ts = gitinfo.iso_utc(c.committed_at)
        tree_files = _commit_tree_manifest_files(root, c.sha, ignore_set, scanners)
        tree_set = set(tree_files)
        commit_touched = False

        # Scan candidate manifest files present in this commit (changed ones + any not yet indexed)
        candidate_paths = sorted(
            set(c.changed_paths)
            | {rp for rp in tree_files if not any(pair[0] == rp for pair in current_rows)}
        )
        # Also include all dockerfiles if python version/requires changed in this commit so deps align
        if any(
            Path(rp).name in {"pyproject.toml", ".python-version", "runtime.txt"}
            for rp in c.changed_paths
        ):
            for rp in tree_files:
                if rp not in candidate_paths and any(s.name == "dockerfile" for s in scanners_for(rp, scanners)):
                    candidate_paths.append(rp)
            candidate_paths.sort()

        parsed_for_commit: dict[tuple[str, str], tuple[Scanner, str, int, list[Finding]]] = {}
        for relpath in candidate_paths:
            if relpath not in tree_set:
                continue
            raw_bytes = _git_bytes(root, "show", f"{c.sha}:{relpath}")
            if raw_bytes is None or len(raw_bytes) > MAX_FILE_BYTES or b"\x00" in raw_bytes[:8192]:
                continue
            try:
                text = raw_bytes.decode("utf-8-sig")
            except UnicodeDecodeError:
                continue
            digest = hashlib.sha256(raw_bytes).hexdigest()
            size = len(raw_bytes)
            for scanner in scanners_for(relpath, scanners):
                pair = (relpath, scanner.name)
                prev_m = current_meta.get(pair)
                if prev_m is not None and prev_m[0] == digest and prev_m[2] == scanner.version:
                    continue
                try:
                    raw_findings = scanner.run(text, ScanCtx(project_id=project_id, relpath=relpath))
                except ScanError:
                    continue
                safe: list[Finding] = []
                seen_keys: set[tuple[str, str, str]] = set()
                for f in raw_findings:
                    sv = scrubber(f.value)
                    sq = scrubber(f.quote)
                    if _looks_scrubbed(f.value, sv) or _looks_scrubbed(f.quote, sq):
                        continue
                    kf = key_of(f)
                    if kf not in seen_keys:
                        seen_keys.add(kf)
                        safe.append(f)
                parsed_for_commit[pair] = (scanner, digest, size, safe)

        # Build full snapshot findings map for dependency matching at this commit
        snapshot_findings: dict[tuple[str, str], list[Finding]] = {
            pair: [Finding(r.subject_local, r.predicate, r.value, r.quote, r.line) for r in rows]
            for pair, rows in current_rows.items()
            if pair[0] in tree_set
        }
        for pair, (_, _, _, safe) in parsed_for_commit.items():
            snapshot_findings[pair] = safe
        deps_map = _infer_runtime_dependencies(project_id, snapshot_findings)

        # Apply added/changed/removed for each touched (relpath, scanner)
        for pair, (scanner, digest, size, safe) in sorted(parsed_for_commit.items()):
            relpath = pair[0]
            old_rows = current_rows.get(pair, [])
            cs = diff_findings(old_rows, safe)
            had_history = bool(old_rows) or pair in current_meta

            emit_batch: list[EmitItem] = []
            updated_slots = {(n.local, n.predicate) for _, n in cs.updated}
            for f in cs.emit:
                ev_t = "UPDATE" if (had_history or (f.local, f.predicate) in updated_slots) else "STATE"
                emit_batch.append(
                    EmitItem(
                        finding=f,
                        valid_from=commit_ts,
                        event_type=ev_t,
                        polarity=True,
                        depends_on=deps_map.get(key_of(f), ()),
                    )
                )
            for old_r in cs.removed:
                emit_batch.append(
                    EmitItem(
                        finding=Finding(old_r.subject_local, old_r.predicate, old_r.value, old_r.quote, old_r.line),
                        valid_from=commit_ts,
                        event_type="UPDATE",
                        polarity=False,
                    )
                )

            if emit_batch:
                res = gateway.emit_items(
                    project_id=project_id,
                    relpath=relpath,
                    source_class=scanner.source_class,
                    occurred_at=commit_ts,
                    items=emit_batch,
                    scanner_name=scanner.name,
                    scanner_version=scanner.version,
                    sha256=digest,
                    size=size,
                )
                rep.receipts.append(res)
                rep.claims_emitted += res.claims_ok
                rep.historical_transitions += len(cs.updated) + len(cs.removed)
                commit_touched = True

                kept = list(cs.kept)
                new_stored = [
                    StoredFinding(
                        path=relpath,
                        scanner=scanner.name,
                        subject_local=f.local,
                        predicate=f.predicate,
                        value=f.value,
                        quote=f.quote,
                        line=f.line,
                        valid_from=vf,
                        episode_id=res.episode_id,
                    )
                    for f, vf in res.accepted
                    if any(
                        it.polarity and key_of(it.finding) == key_of(f)
                        for it in emit_batch
                    )
                ]
                final_rows = kept + new_stored
                latest_ep = res.episode_id or (current_meta.get(pair, ("", 0, "", None))[3])
            else:
                final_rows = list(old_rows)
                latest_ep = current_meta.get(pair, ("", 0, "", None))[3]

            current_rows[pair] = final_rows
            current_meta[pair] = (digest, size, scanner.version, latest_ep)
            rep.pair_states[pair] = PairState(
                path=relpath,
                scanner=scanner.name,
                sha256=digest,
                size=size,
                scanner_version=scanner.version,
                episode_id=latest_ep,
                findings=tuple(final_rows),
            )

        # Handle manifest files deleted in this commit
        gone_pairs = [pair for pair in list(current_rows.keys()) if pair[0] not in tree_set]
        for pair in gone_pairs:
            relpath, sname = pair
            old_rows = current_rows.pop(pair, [])
            prev_m = current_meta.pop(pair, None)
            if old_rows:
                rem_items = [
                    EmitItem(
                        finding=Finding(r.subject_local, r.predicate, r.value, r.quote, r.line),
                        valid_from=commit_ts,
                        event_type="UPDATE",
                        polarity=False,
                    )
                    for r in old_rows
                ]
                res = gateway.emit_items(
                    project_id=project_id,
                    relpath=relpath,
                    source_class="VERIFIED_TOOL",
                    occurred_at=commit_ts,
                    items=rem_items,
                    scanner_name=sname,
                    scanner_version=prev_m[2] if prev_m else "1",
                )
                rep.receipts.append(res)
                rep.historical_transitions += len(old_rows)
                commit_touched = True
            rep.pair_states.pop(pair, None)

        # Record merge / branch milestone commits
        branch_name = _merge_branch_name(c.subject)
        if c.is_merge and branch_name and len(c.subject) <= MAX_QUOTE:
            milestone = Finding(
                local="",
                predicate="branch_merged",
                value=branch_name,
                quote=c.subject[:MAX_QUOTE],
                line=1,
            )
            res = gateway.emit_items(
                project_id=project_id,
                relpath=".git/HISTORY",
                source_class="VERIFIED_TOOL",
                occurred_at=commit_ts,
                items=[EmitItem(finding=milestone, valid_from=commit_ts, event_type="STATE")],
                scanner_name="git_history",
                scanner_version="1",
            )
            rep.receipts.append(res)
            rep.claims_emitted += res.claims_ok
            rep.branch_milestones += 1
            commit_touched = True

        if commit_touched:
            rep.commits_replayed += 1

    return rep
