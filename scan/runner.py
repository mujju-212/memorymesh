"""Run deterministic scanners over a project directory (no DB I/O)."""
from __future__ import annotations

import hashlib
import importlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from memorymesh.scan.gitinfo import file_commit_time, file_mtime, iso_utc
from memorymesh.scan.model import (
    Finding,
    ScanCtx,
    ScanError,
    ScanIssue,
    Scanner,
)
from memorymesh.scan.scanners import (
    SCANNERS,
    scanner_set_version,
    scanners_for,
)
from memorymesh.scan.walker import SkipFile, list_project_files, read_file
from memorymesh.workspace import DEFAULT_IGNORE

# Fallback patterns aligned with memorymesh/capture/scrub.py.
_SECRET_RE = re.compile(
    r"(?:"
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r"|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"
    r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
    r"|\bxox[baprs]-[A-Za-z0-9-]+\b"
    r"|\bA[KS]IA[0-9A-Z]{16}\b"
    r"|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*\b"
    r"|\bAIza[0-9A-Za-z_-]{33,40}\b"
    r"|\b(?:[psr]k)_(?:live|test)_[0-9A-Za-z]{16,}\b"
    r"|\bSG\.[0-9A-Za-z_-]{16,}\.[0-9A-Za-z_-]{16,}\b"
    r"|\bhf_[0-9A-Za-z]{20,}\b"
    r"|\bnpm_[0-9A-Za-z]{20,}\b"
    r"|\bpypi-[0-9A-Za-z_-]{20,}\b"
    r"|\bsk-[A-Za-z0-9_-]{16,}\b"
    r"|\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s@/:]*:[^\s/]+@"
    r")"
)


@dataclass(frozen=True)
class FileScan:
    relpath: str
    scanner_name: str
    scanner_version: str
    source_class: str
    sha256: str
    size: int
    valid_from: str
    findings: tuple[Finding, ...]
    episode_text: str

    @property
    def scanner(self) -> str:
        return self.scanner_name

    @property
    def occurred_at(self) -> str:
        return self.valid_from


@dataclass(frozen=True)
class ScanResult:
    project_id: str
    scanner_set_version: str
    files: tuple[FileScan, ...]
    issues: tuple[ScanIssue, ...]
    files_considered: int
    files_skipped: int
    walked_files: tuple[str, ...]
    empty_files: tuple[FileScan, ...] = ()

    @property
    def finding_count(self) -> int:
        return sum(len(f.findings) for f in self.files)

    @property
    def all_paths(self) -> tuple[str, ...]:
        return self.walked_files


def _fallback_scrub(text: str) -> str:
    return _SECRET_RE.sub("[REDACTED]", text)


fallback_scrub = _fallback_scrub


def load_scrubber() -> Callable[[str], str]:
    """Use memorymesh.capture.scrub.scrub_secrets when available, plus fallback rules."""
    try:
        mod = importlib.import_module("memorymesh.capture.scrub")
        for attr in ("scrub_secrets", "scrub_text", "scrub", "redact"):
            fn = getattr(mod, attr, None)
            if callable(fn):
                return lambda text, _fn=fn: _fallback_scrub(str(_fn(text)))
    except ImportError:
        pass
    return _fallback_scrub


def _looks_scrubbed(original: str, scrubbed: str) -> bool:
    return scrubbed != original or _SECRET_RE.search(original) is not None


def _dedupe(findings: Iterable[Finding]) -> list[Finding]:
    seen: set[tuple[str, str, str]] = set()
    kept: list[Finding] = []
    for f in findings:
        key = (f.local, f.predicate, f.value)
        if key not in seen:
            seen.add(key)
            kept.append(f)
    return kept


def _build_episode_text(relpath: str, findings: Sequence[Finding]) -> str:
    lines = [f"# {relpath}"]
    seen_quotes: set[str] = set()
    for f in findings:
        if f.quote not in seen_quotes:
            seen_quotes.add(f.quote)
            lines.append(f.quote)
    return "\n".join(lines)


episode_text = _build_episode_text


def _batch_git_commit_times(root: Path, relpaths: Iterable[str]) -> dict[str, str]:
    """Fetch most recent git commit timestamp per file using a single `git log` call."""
    import subprocess
    from datetime import datetime, timezone

    wanted = {p.replace("\\", "/") for p in relpaths}
    if not wanted:
        return {}
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "log", "--format=__MM_COMMIT__%cI", "--name-only"],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    if proc.returncode != 0:
        return {}

    out = proc.stdout.decode("utf-8", "replace")
    result: dict[str, str] = {}
    current_ts: str | None = None
    for raw_line in out.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("__MM_COMMIT__"):
            stamp_raw = line[len("__MM_COMMIT__"):].strip()
            try:
                dt = datetime.fromisoformat(stamp_raw).astimezone(timezone.utc)
                current_ts = iso_utc(dt)
            except ValueError:
                current_ts = None
            continue
        if current_ts is None:
            continue
        norm = line.replace("\\", "/")
        if norm in wanted and norm not in result:
            result[norm] = current_ts
            if len(result) == len(wanted):
                break
    return result


def scan_project(
    root: Path,
    project_id: str,
    *,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    scanners: Sequence[Scanner] = SCANNERS,
    scrub: Optional[Callable[[str], str]] = None,
    max_files: Optional[int] = None,
) -> ScanResult:
    """Walk and deterministically scan config/CI/dependency files under `root`."""
    root = Path(root).resolve()
    scrubber = scrub or load_scrubber()
    walked = list_project_files(root, ignore)

    matched_files: list[tuple[str, Sequence[Scanner]]] = []
    for relpath in walked:
        matched = scanners_for(relpath, scanners)
        if not matched:
            continue
        if max_files is not None and len(matched_files) >= max_files:
            break
        matched_files.append((relpath, matched))

    commit_times = _batch_git_commit_times(root, [r for r, _ in matched_files])

    file_scans: list[FileScan] = []
    empty_scans: list[FileScan] = []
    issues: list[ScanIssue] = []
    considered = 0
    skipped = 0

    for relpath, matched in matched_files:
        considered += 1

        try:
            raw_bytes, text = read_file(root, relpath)
        except SkipFile as exc:
            skipped += 1
            issues.append(ScanIssue(relpath, matched[0].name, str(exc)))
            continue

        digest = hashlib.sha256(raw_bytes).hexdigest()
        size = len(raw_bytes)
        norm_rel = relpath.replace("\\", "/")
        if norm_rel in commit_times:
            valid_from = commit_times[norm_rel]
        else:
            stamp = file_commit_time(root, relpath) or file_mtime(root, relpath)
            valid_from = iso_utc(stamp)

        for scanner in matched:
            try:
                raw_findings = scanner.run(text, ScanCtx(project_id=project_id, relpath=relpath))
            except ScanError as exc:
                issues.append(ScanIssue(relpath, scanner.name, str(exc)))
                continue

            safe: list[Finding] = []
            for f in raw_findings:
                sv = scrubber(f.value)
                sq = scrubber(f.quote)
                if _looks_scrubbed(f.value, sv) or _looks_scrubbed(f.quote, sq):
                    issues.append(
                        ScanIssue(
                            relpath,
                            scanner.name,
                            f"blocked finding matching secret pattern ({f.predicate} on {f.local or '<project>'})",
                        )
                    )
                    continue
                safe.append(f)

            deduped = _dedupe(safe)
            if not deduped:
                empty_scans.append(
                    FileScan(
                        relpath=relpath,
                        scanner_name=scanner.name,
                        scanner_version=scanner.version,
                        source_class=scanner.source_class,
                        sha256=digest,
                        size=size,
                        valid_from=valid_from,
                        findings=(),
                        episode_text="",
                    )
                )
                continue

            episode_text = _build_episode_text(relpath, deduped)
            file_scans.append(
                FileScan(
                    relpath=relpath,
                    scanner_name=scanner.name,
                    scanner_version=scanner.version,
                    source_class=scanner.source_class,
                    sha256=digest,
                    size=size,
                    valid_from=valid_from,
                    findings=tuple(deduped),
                    episode_text=episode_text,
                )
            )

    return ScanResult(
        project_id=project_id,
        scanner_set_version=scanner_set_version(scanners),
        files=tuple(file_scans),
        issues=tuple(issues),
        files_considered=considered,
        files_skipped=skipped,
        walked_files=tuple(walked),
        empty_files=tuple(empty_scans),
    )
