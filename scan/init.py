"""Orchestration for `memorymesh init` (shared by CLI, tests, and MCP)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from memorymesh.registry import PairState, ProjectRegistry, StoredFinding
from memorymesh.scan import gitinfo
from memorymesh.scan.diff import diff_findings, key_of
from memorymesh.scan.emit import EmitItem, EmitReceipt, Gateway, MemoryMeshGateway
from memorymesh.scan.enrich import DOC_SCANNER, discover_docs, find_docs
from memorymesh.scan.gitinfo import head_commit
from memorymesh.scan.history import attach_manifest_dependencies, backfill_manifest_history
from memorymesh.scan.runner import ScanResult, scan_project
from memorymesh.workspace import (
    DEFAULT_IGNORE,
    WorkspaceError,
    add_project,
    find_workspace,
    init_workspace,
    load_project,
    require_workspace,
    resolve_runtime_db_path,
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
    git_history: int = 30
    include_codebase: bool = False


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
    commits_replayed: int = 0
    historical_transitions: int = 0
    codebase_summary: Optional[dict[str, Any]] = None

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
    ignore: Iterable[str] = DEFAULT_IGNORE,
    git_history: int = 0,
    scrubber: Optional[Callable[[str], str]] = None,
    include_codebase: bool = False,
    codebase_out: Optional[dict[str, Any]] = None,
) -> tuple[list[EmitReceipt], tuple[str, ...], int, int]:
    receipts: list[EmitReceipt] = []
    pair_states: list[PairState] = []
    commits_replayed = 0
    historical_transitions = 0
    hist_states: dict[tuple[str, str], PairState] = {}

    if git_history > 0 and gitinfo.is_repo(target):
        hist_rep = backfill_manifest_history(
            target,
            project_id,
            gateway=gateway,
            registry=registry,
            ignore=ignore,
            max_commits=git_history,
            scrub=scrubber,
        )
        receipts.extend(hist_rep.receipts)
        hist_states = hist_rep.pair_states
        commits_replayed = hist_rep.commits_replayed
        historical_transitions = hist_rep.historical_transitions

    deps_map = attach_manifest_dependencies(
        project_id,
        {(fs.relpath, fs.scanner_name): list(fs.findings) for fs in scan.files},
    )

    for fs in scan.files:
        pair = (fs.relpath, fs.scanner_name)
        prior_hist = hist_states.get(pair)
        if (
            prior_hist is not None
            and prior_hist.sha256 == fs.sha256
            and prior_hist.scanner_version == fs.scanner_version
        ):
            pair_states.append(prior_hist)
            continue

        has_deps = any(key_of(f) in deps_map for f in fs.findings)
        if prior_hist is not None:
            cs = diff_findings(prior_hist.findings, fs.findings)
            updated_slots = {(n.local, n.predicate) for _, n in cs.updated}
            emit_items_list = [
                EmitItem(
                    finding=f,
                    valid_from=fs.valid_from,
                    event_type="UPDATE" if (f.local, f.predicate) in updated_slots else "STATE",
                    polarity=True,
                    depends_on=deps_map.get(key_of(f), ()),
                )
                for f in cs.emit
            ]
            for old_r in cs.removed:
                from memorymesh.scan.model import Finding as _Finding

                emit_items_list.append(
                    EmitItem(
                        finding=_Finding(
                            old_r.subject_local, old_r.predicate, old_r.value, old_r.quote, old_r.line
                        ),
                        valid_from=fs.valid_from,
                        event_type="UPDATE",
                        polarity=False,
                    )
                )
            if emit_items_list:
                receipt = gateway.emit_items(
                    project_id=project_id,
                    relpath=fs.relpath,
                    source_class=fs.source_class,
                    occurred_at=fs.valid_from,
                    items=emit_items_list,
                    scanner_name=fs.scanner_name,
                    scanner_version=fs.scanner_version,
                    sha256=fs.sha256,
                    size=fs.size,
                )
                receipts.append(receipt)
                historical_transitions += len(cs.updated) + len(cs.removed)
                stored = list(cs.kept) + [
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
                    if any(it.polarity and key_of(it.finding) == key_of(f) for it in emit_items_list)
                ]
                pair_states.append(
                    PairState(
                        path=fs.relpath,
                        scanner=fs.scanner_name,
                        sha256=fs.sha256,
                        size=fs.size,
                        scanner_version=fs.scanner_version,
                        episode_id=receipt.episode_id or prior_hist.episode_id,
                        findings=tuple(stored),
                    )
                )
            else:
                pair_states.append(prior_hist)
            continue

        if has_deps:
            receipt = gateway.emit_items(
                project_id=project_id,
                relpath=fs.relpath,
                source_class=fs.source_class,
                occurred_at=fs.valid_from,
                items=[
                    EmitItem(
                        finding=f,
                        valid_from=fs.valid_from,
                        event_type="STATE",
                        depends_on=deps_map.get(key_of(f), ()),
                    )
                    for f in fs.findings
                ],
                scanner_name=fs.scanner_name,
                scanner_version=fs.scanner_version,
                sha256=fs.sha256,
                size=fs.size,
            )
        else:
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
    # Unified pipeline: optional codebase symbol/doc indexing + polyglot codegraph
    engine = getattr(gateway, "mesh", None) or getattr(gateway, "engine", None)
    codebase_summary: Optional[dict[str, Any]] = None
    if include_codebase and engine is not None and hasattr(engine, "init_codebase"):
        try:
            prefix = f"{project_id}::"
            has_proj_manifest = any(
                str(r.get("rel_path") or "").startswith(prefix)
                for r in engine.store.list_code_manifest(include_deleted=False)
            )
            if has_proj_manifest:
                codebase_summary = engine.update_codebase(target, include_docs=True, project_id=project_id)
            else:
                codebase_summary = engine.init_codebase(target, include_docs=True, project_id=project_id)
        except Exception as exc:
            codebase_summary = {"error": f"{type(exc).__name__}: {exc}"}
        if codebase_out is not None and isinstance(codebase_summary, dict):
            codebase_out.update(codebase_summary)

    db_str = (
        getattr(engine, "_db_path_str", None)
        or (str(getattr(engine.store, "db_path", "")) if getattr(engine, "store", None) is not None else None)
        or getattr(registry, "db_path", None)
    )
    if db_str and db_str != ":memory:" and engine is not None:
        try:
            from memorymesh.codegraph.store import CodeGraphStore

            cg = CodeGraphStore(db_str)
            cg.build_project(project_id, target)
            cg.link_claims(project_id, engine.store.list_facts())
        except Exception:
            pass
    return receipts, tuple(d.relpath for d in doc_candidates), commits_replayed, historical_transitions


def run_init(
    root: Path,
    project_id: str,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    *,
    gateway: Gateway,
    registry: ProjectRegistry,
    scrubber: Optional[Callable[[str], str]] = None,
    max_files: Optional[int] = None,
    git_history: int = 0,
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
        ignore=ignore,
        git_history=git_history,
        scrubber=scrubber,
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
            db_path=resolve_runtime_db_path(opts.db_path, ws) if (ws or opts.db_path) else None,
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
    elif opts.init_workspace_if_missing:
        try:
            target.relative_to(ws.root)
        except ValueError:
            ws = init_workspace(target, exist_ok=True)

    project = add_project(ws, target, name=opts.name, project_id=opts.project_id)
    db_path = resolve_runtime_db_path(opts.db_path, ws)
    reg = ProjectRegistry(db_path)
    entry = reg.register(project)
    reg.set_meta(f"project_root:{project.project_id}", str(target))

    if entry.last_scan_at is not None and not opts.force and not opts.include_codebase:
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
        cb_holder: dict[str, Any] = {}
        receipts, docs, commits_replayed, hist_transitions = _emit_and_commit(
            target,
            project.project_id,
            scan,
            gateway=gw,
            registry=reg,
            commit=commit,
            ignore=project.ignore,
            git_history=opts.git_history,
            include_codebase=opts.include_codebase,
            codebase_out=cb_holder if opts.include_codebase else None,
        )
        codebase_summary = cb_holder if opts.include_codebase and cb_holder else None
        mesh_obj = getattr(gw, "mesh", None) or getattr(gw, "engine", None)
        if mesh_obj is not None:
            try:
                from memorymesh.context.summary import write_summary_file

                write_summary_file(mesh_obj, target, project_id=entry.project_id, create_dir=False)
            except Exception:
                pass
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
        commits_replayed=commits_replayed,
        historical_transitions=hist_transitions,
        codebase_summary=codebase_summary,
    )
