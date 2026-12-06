"""Orchestration for `memorymesh init` (shared by CLI, tests, and MCP)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from memorymesh.registry import PairState, ProjectRegistry, StoredFinding
from memorymesh.scan.emit import EmitReceipt, Gateway, MemoryMeshGateway
from memorymesh.scan.enrich import DOC_SCANNER, discover_docs, find_docs
from memorymesh.scan.gitinfo import head_commit
from memorymesh.scan.runner import ScanResult, scan_project
from memorymesh.workspace import (
    DEFAULT_IGNORE,
    WorkspaceError,
    add_project,
    find_workspace,
    init_workspace,
    load_project,
    require_workspace,
    resolve_db_path,
    slugify,
    validate_id,
)


@dataclass(frozen=True)
class InitOptions:
    path: Path = Path(".")
    project_id: Optional[str] = None
    name: Optional[str] = None
    db_path: Optional[str] = None
    force: bool = False
    dry_run: bool = False
    init_workspace_if_missing: bool = True
    max_files: Optional[int] = None


@dataclass(frozen=True)
class InitReport:
    project_id: str
    project_root: Path
    workspace_id: Optional[str]
    db_path: Optional[str]
    dry_run: bool
    already_initialized: bool
    commit: Optional[str]
    scan: Optional[ScanResult]
    receipts: tuple[EmitReceipt, ...]
    docs: tuple[str, ...]
    last_scan_at: Optional[str] = None

    @property
    def claims_written(self) -> int:
        return sum(r.claims_written for r in self.receipts)

    @property
    def duplicates(self) -> int:
        return sum(r.duplicates for r in self.receipts)


def _emit_and_commit(
    target: Path,
    project_id: str,
    scan: ScanResult,
    *,
    gateway: Gateway,
    registry: ProjectRegistry,
    commit: Optional[str],
) -> tuple[list[EmitReceipt], tuple[str, ...]]:
    receipts: list[EmitReceipt] = []
    pair_states: list[PairState] = []

    for fs in scan.files:
        receipt = gateway.emit_file(project_id, fs)
        receipts.append(receipt)
        stored = tuple(
            StoredFinding(
                path=fs.relpath,
                scanner=fs.scanner_name,
                subject_local=f.local,
                predicate=f.predicate,
                value=f.value,
                quote=f.quote,
                line=f.line,
                valid_from=vf,
                episode_id=receipt.episode_id,
            )
            for f, vf in receipt.accepted
        )
        pair_states.append(
            PairState(
                path=fs.relpath,
                scanner=fs.scanner_name,
                sha256=fs.sha256,
                size=fs.size,
                scanner_version=fs.scanner_version,
                episode_id=receipt.episode_id,
                findings=stored,
            )
        )

    registry.commit_pairs(project_id, pair_states)

    doc_candidates = find_docs(target, scan.walked_files)
    doc_rows = [
        {
            "path": d.relpath,
            "scanner": DOC_SCANNER,
            "sha256": d.sha256,
            "size": d.size,
            "scanner_version": "1",
            "episode_id": None,
        }
        for d in doc_candidates
    ]
    registry.upsert_files(project_id, doc_rows)
    registry.mark_scanned(
        project_id, commit=commit, scanner_version=scan.scanner_set_version
    )
    if commit:
        registry.set_meta(f"mined:{project_id}", commit)
    return receipts, tuple(d.relpath for d in doc_candidates)


def run_init(
    root: Path,
    project_id: str,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    *,
    gateway: Gateway,
    registry: ProjectRegistry,
    scrubber: Optional[Callable[[str], str]] = None,
    max_files: Optional[int] = None,
) -> ScanResult:
    """Scan and store initial findings/docs for an already-registered project."""
    target = Path(root).resolve()
    commit = head_commit(target)
    scan = scan_project(
        target, project_id, ignore=ignore, scrub=scrubber, max_files=max_files
    )
    _emit_and_commit(
        target,
        project_id,
        scan,
        gateway=gateway,
        registry=registry,
        commit=commit,
    )
    return scan


def init_project(
    opts: InitOptions,
    *,
    gateway_factory: Callable[[str], MemoryMeshGateway] = MemoryMeshGateway.open,
    mesh: Any = None,
) -> InitReport:
    """Discover workspace/project, scan deterministically, emit evidence/claims, and index files."""
    target = Path(opts.path)
    if not target.is_absolute():
        target = Path.cwd() / target
    target = target.resolve()
    if not target.is_dir():
        raise WorkspaceError(f"not a directory: {target}")

    commit = head_commit(target)

    if opts.dry_run:
        ws = find_workspace(target)
        existing = load_project(target, ws.root if ws else None)
        pid = (
            validate_id(opts.project_id, "project id")
            if opts.project_id
            else (existing.project_id if existing else slugify(opts.name or target.name))
        )
        ignore = existing.ignore if existing else DEFAULT_IGNORE
        scan = scan_project(target, pid, ignore=ignore, max_files=opts.max_files)
        docs = tuple(discover_docs(scan.walked_files))
        return InitReport(
            project_id=pid,
            project_root=target,
            workspace_id=ws.workspace_id if ws else None,
            db_path=resolve_db_path(opts.db_path, ws) if (ws or opts.db_path) else None,
            dry_run=True,
            already_initialized=False,
            commit=commit,
            scan=scan,
            receipts=(),
            docs=docs,
        )

    ws = find_workspace(target)
    if ws is None:
        if opts.init_workspace_if_missing:
            ws = init_workspace(target)
        else:
            ws = require_workspace(target)

    project = add_project(ws, target, name=opts.name, project_id=opts.project_id)
    db_path = resolve_db_path(opts.db_path, ws)
    reg = ProjectRegistry(db_path)
    entry = reg.register(project)

    if entry.last_scan_at is not None and not opts.force:
        return InitReport(
            project_id=project.project_id,
            project_root=target,
            workspace_id=ws.workspace_id,
            db_path=db_path,
            dry_run=False,
            already_initialized=True,
            commit=entry.last_commit,
            scan=None,
            receipts=(),
            docs=(),
            last_scan_at=entry.last_scan_at,
        )

    scan = scan_project(
        target, project.project_id, ignore=project.ignore, max_files=opts.max_files
    )

    owns_gw = mesh is None
    gw = MemoryMeshGateway(mesh) if mesh is not None else gateway_factory(db_path)
    try:
        receipts, docs = _emit_and_commit(
            target,
            project.project_id,
            scan,
            gateway=gw,
            registry=reg,
            commit=commit,
        )
    finally:
        if owns_gw:
            gw.close()

    updated = reg.get(project.project_id)
    return InitReport(
        project_id=project.project_id,
        project_root=target,
        workspace_id=ws.workspace_id,
        db_path=db_path,
        dry_run=False,
        already_initialized=False,
        commit=commit,
        scan=scan,
        receipts=tuple(receipts),
        docs=docs,
        last_scan_at=updated.last_scan_at if updated else None,
    )
