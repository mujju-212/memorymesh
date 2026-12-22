"""Incremental project re-scan: diff findings, emit deltas, and retract vanished facts."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

from memorymesh.registry import FileEntry, PairState, ProjectRegistry, StoredFinding
from memorymesh.scan import gitinfo
from memorymesh.scan.commits import mine
from memorymesh.scan.diff import ChangeSet, diff_findings, key_of
from memorymesh.scan.emit import EmitItem, Gateway, GatewayMismatch
from memorymesh.scan.enrich import DOC_SCANNER, DocCandidate, find_docs
from memorymesh.scan.history import attach_manifest_dependencies, backfill_manifest_history
from memorymesh.scan.model import Finding, Scanner
from memorymesh.scan.runner import FileScan, load_scrubber, scan_project
from memorymesh.scan.scanners import SCANNERS, scanner_set_version
from memorymesh.workspace import DEFAULT_IGNORE


class NotInitialised(RuntimeError):
    pass


@dataclass
class UpdateReport:
    project_id: str
    plan: bool = False
    up_to_date: bool = False
    commit: Optional[str] = None
    files_added: list[str] = field(default_factory=list)
    files_changed: list[str] = field(default_factory=list)
    files_deleted: list[str] = field(default_factory=list)
    facts_added: int = 0
    facts_updated: int = 0
    facts_removed: int = 0
    new_disputes: Optional[int] = None
    claims_rejected: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    issues: list = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)
    codebase_summary: Optional[dict] = None

    def summary(self) -> str:
        if self.up_to_date:
            return f"up to date (nothing changed since {(self.commit or '')[:8]})"
        text = (
            f"+{self.facts_added} facts, ~{self.facts_updated} updated, "
            f"-{self.facts_removed} removed"
        )
        if self.new_disputes is not None:
            text += f", {self.new_disputes} new dispute(s)"
        return ("[plan] " if self.plan else "") + text


def _label(path: str, scanner: str) -> str:
    return f"{path} [{scanner}]"


def _as_finding(row: StoredFinding) -> Finding:
    return Finding(row.subject_local, row.predicate, row.value, row.quote, row.line)


def _apply_file(
    fs: FileScan,
    cs: ChangeSet,
    prior: Optional[FileEntry],
    gateway: Gateway,
    project_id: str,
    report: UpdateReport,
    deps_map: Optional[dict[tuple[str, str, str], tuple[dict, ...]]] = None,
) -> PairState:
    """Emit survivors and deltas first, then retract obsolete episodes."""
    rel = fs.relpath
    kept = list(cs.kept)
    removed_eps = list(dict.fromkeys(o.episode_id for o in cs.removed if o.episode_id))
    latest_ep = prior.episode_id if prior else None

    # 1. Re-emit survivors whose episode will be retracted, preserving their original valid_from.
    for ep in removed_eps:
        survivors = [o for o in kept if o.episode_id == ep]
        if not survivors:
            continue
        res = gateway.emit_items(
            project_id=project_id,
            relpath=rel,
            source_class=fs.source_class,
            occurred_at=fs.valid_from or survivors[0].valid_from,
            items=[(_as_finding(o), o.valid_from) for o in survivors],
            scanner_name=fs.scanner_name,
            scanner_version=fs.scanner_version,
            sha256=fs.sha256,
            size=fs.size,
        )
        ok = {key_of(f) for f, _ in res.accepted}
        if len(ok) != len(survivors):
            report.claims_rejected += res.claims_rejected
            raise RuntimeError(
                f"could not re-record surviving facts before retracting {ep}; "
                "nothing was retracted for this file"
            )
        kept = [
            replace(o, episode_id=res.episode_id) if o.episode_id == ep else o for o in kept
        ]
        latest_ep = res.episode_id

    # 2. Emit added or replacement claims using the file's current valid_from.
    new_rows: list[StoredFinding] = []
    accepted_keys: set[tuple[str, str, str]] = set()
    if cs.emit:
        updated_slots = {(n.local, n.predicate) for _, n in cs.updated}
        use_rich = bool(deps_map) and any(key_of(f) in deps_map for f in cs.emit)
        items_arg: Sequence = (
            [
                EmitItem(
                    finding=f,
                    valid_from=fs.valid_from,
                    event_type="UPDATE" if (f.local, f.predicate) in updated_slots else "STATE",
                    depends_on=deps_map.get(key_of(f), ()),
                )
                for f in cs.emit
            ]
            if use_rich
            else [(f, fs.valid_from) for f in cs.emit]
        )
        res = gateway.emit_items(
            project_id=project_id,
            relpath=rel,
            source_class=fs.source_class,
            occurred_at=fs.valid_from,
            items=items_arg,
            scanner_name=fs.scanner_name,
            scanner_version=fs.scanner_version,
            sha256=fs.sha256,
            size=fs.size,
        )
        report.claims_rejected += res.claims_rejected
        latest_ep = res.episode_id or latest_ep
        for f, vf in res.accepted:
            accepted_keys.add(key_of(f))
            new_rows.append(
                StoredFinding(
                    path=rel,
                    scanner=fs.scanner_name,
                    subject_local=f.local,
                    predicate=f.predicate,
                    value=f.value,
                    quote=f.quote,
                    line=f.line,
                    valid_from=vf,
                    episode_id=res.episode_id,
                )
            )

    # 3. Retract disappeared episodes only after replacement/survivor emissions succeed.
    for ep in removed_eps:
        gateway.retract(episode_id=ep, reason=f"{rel}: fact no longer present in the file")
    if not removed_eps and not fs.findings and not kept and not new_rows and prior and prior.episode_id:
        gateway.retract(episode_id=prior.episode_id, reason=f"{rel}: file has no remaining findings")

    # 4. Keep superseded stored rows only if their replacement was rejected and its episode stayed intact.
    for old_row, new_f in cs.updated:
        if key_of(new_f) in accepted_keys or old_row.episode_id in removed_eps:
            continue
        kept.append(old_row)

    final_rows = kept + new_rows
    if not final_rows:
        latest_ep = None

    report.facts_added += sum(1 for f in cs.added if key_of(f) in accepted_keys)
    report.facts_updated += sum(1 for _, n in cs.updated if key_of(n) in accepted_keys)
    report.facts_removed += len(cs.removed)
    return PairState(
        path=rel,
        scanner=fs.scanner_name,
        sha256=fs.sha256,
        size=fs.size,
        scanner_version=fs.scanner_version,
        episode_id=latest_ep,
        findings=tuple(final_rows),
    )


def _doc_changes(
    active_files: Sequence[FileEntry],
    docs: Sequence[DocCandidate],
    present: set[str],
) -> tuple[list[tuple[str, str, dict]], list[dict], list[tuple[str, str]]]:
    old = {f.path: f for f in active_files if f.scanner == DOC_SCANNER}
    tasks: list[tuple[str, str, dict]] = []
    rows: list[dict] = []
    for d in docs:
        prev = old.get(d.relpath)
        if prev is None:
            action = "read"
        elif prev.sha256 != d.sha256:
            action = "re-read"
        else:
            continue
        tasks.append(("doc", d.relpath, {"action": action, "path": d.relpath}))
        rows.append(
            {
                "path": d.relpath,
                "scanner": DOC_SCANNER,
                "sha256": d.sha256,
                "size": d.size,
                "scanner_version": "1",
                "episode_id": None,
            }
        )
    gone = [p for p in old if p not in present]
    for p in gone:
        tasks.append(("doc", p, {"action": "removed", "path": p}))
    return tasks, rows, [(p, DOC_SCANNER) for p in gone]


def _decision_tasks(
    root: Path,
    registry: ProjectRegistry,
    project_id: str,
    head: Optional[str],
    scrub: Callable[[str], str],
) -> list[tuple[str, str, dict]]:
    since = registry.get_meta(f"mined:{project_id}")
    if not head or not since or since == head or not gitinfo.commit_exists(root, since):
        return []
    return [("decision", c["sha"], c) for c in mine(root, since, scrub)]


def update_project(
    root: Path,
    project_id: str,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    *,
    gateway: Optional[Gateway] = None,
    gateway_factory: Optional[Callable[[], Gateway]] = None,
    registry: ProjectRegistry,
    plan: bool = False,
    force: bool = False,
    scanners: Sequence[Scanner] = SCANNERS,
    scrubber: Optional[Callable[[str], str]] = None,
    backfill_history: int = 0,
    include_codebase: bool = False,
) -> UpdateReport:
    if gateway is None and gateway_factory is None and not plan:
        raise ValueError("a gateway or gateway_factory is required unless plan=True")
    root = Path(root).resolve()
    report = UpdateReport(project_id, plan=plan)

    entry = registry.get(project_id)
    if entry is None or entry.last_scan_at is None:
        raise NotInitialised(
            f"project {project_id!r} has not been scanned yet; run 'memorymesh init'"
        )
    version = scanner_set_version(scanners)

    # Optional git-history backfill for missed commits between last_commit and HEAD (or full history)
    head = gitinfo.head_commit(root)
    already_backfilled = bool(registry.get_meta(f"history_backfilled:{project_id}"))
    if not plan and backfill_history > 0 and gitinfo.is_repo(root):
        own_bf_gw = gateway is None
        bf_gw = gateway if gateway is not None else gateway_factory()  # type: ignore[misc]
        try:
            bf_rep = backfill_manifest_history(
                root,
                project_id,
                gateway=bf_gw,
                registry=registry,
                ignore=ignore,
                scanners=scanners,
                max_commits=backfill_history,
                since=entry.last_commit if already_backfilled else None,
                scrub=scrubber,
            )
            if bf_rep.pair_states:
                registry.commit_pairs(project_id, list(bf_rep.pair_states.values()))
                report.facts_added += bf_rep.claims_emitted
                report.facts_updated += bf_rep.historical_transitions
            registry.set_meta(f"history_backfilled:{project_id}", head or "1")
        finally:
            if own_bf_gw and hasattr(bf_gw, "close"):
                bf_gw.close()

    # Fast path: clean git tree at the exact already-scanned commit + scanner versions.
    if (
        not force
        and not include_codebase
        and (already_backfilled or backfill_history <= 0)
        and head
        and entry.last_commit == head
        and entry.scanner_version == version
        and gitinfo.is_clean(root) is True
    ):
        report.up_to_date = True
        report.commit = head
        return report

    result = scan_project(root, project_id, ignore=ignore, scanners=scanners, scrub=scrubber)
    commit = gitinfo.head_commit(root)
    report.issues = list(result.issues)
    report.commit = commit
    scrub = scrubber or load_scrubber()

    files = registry.list_files(project_id)
    active = [f for f in files if f.status == "active"]
    idx = {(f.path, f.scanner): f for f in active if f.scanner != DOC_SCANNER}
    old = registry.get_findings(project_id)

    work: list[tuple[FileScan, ChangeSet, str, Optional[FileEntry]]] = []
    scan_entries = list(result.files) + [
        fs for fs in result.empty_files if (fs.relpath, fs.scanner_name) in idx
    ]
    for fs in scan_entries:
        pair = (fs.relpath, fs.scanner_name)
        cs = diff_findings(old.get(pair, []), fs.findings)
        prior = idx.get(pair)
        if prior is None:
            kind = "added"
        elif (
            prior.sha256 != fs.sha256
            or prior.scanner_version != fs.scanner_version
            or cs.has_work
        ):
            kind = "changed"
        else:
            continue
        work.append((fs, cs, kind, prior))

    present = set(result.walked_files)
    gone = [pair for pair in idx if pair[0] not in present]

    docs = find_docs(root, result.walked_files)
    doc_tasks, doc_rows, doc_gone = _doc_changes(active, docs, present)
    tasks = doc_tasks + _decision_tasks(root, registry, project_id, commit, scrub)
    report.pending = [{"kind": k, "ref": r, "payload": p} for k, r, p in tasks]

    if plan:
        for fs, cs, kind, _ in work:
            (report.files_added if kind == "added" else report.files_changed).append(
                _label(fs.relpath, fs.scanner_name)
            )
            report.facts_added += len(cs.added)
            report.facts_updated += len(cs.updated)
            report.facts_removed += len(cs.removed)
        for pair in gone:
            report.files_deleted.append(_label(*pair))
            report.facts_removed += len(old.get(pair, []))
        if not work and not gone and not report.errors:
            report.up_to_date = True
        return report

    owns_gateway = False
    active_gw = gateway
    before = None
    if (work or gone or include_codebase) and active_gw is None:
        assert gateway_factory is not None
        active_gw = gateway_factory()
        owns_gateway = True

    try:
        deps_map = attach_manifest_dependencies(
            project_id,
            {(fs.relpath, fs.scanner_name): list(fs.findings) for fs in result.files},
        )
        if active_gw is not None and (work or gone):
            before = active_gw.dispute_count()
        for fs, cs, kind, prior in work:
            assert active_gw is not None
            label = _label(fs.relpath, fs.scanner_name)
            try:
                state = _apply_file(fs, cs, prior, active_gw, project_id, report, deps_map=deps_map)
            except GatewayMismatch:
                raise
            except Exception as exc:
                report.errors.append(f"{label}: {type(exc).__name__}: {exc}")
                continue
            registry.commit_pairs(project_id, [state])
            (report.files_added if kind == "added" else report.files_changed).append(label)

        for pair in gone:
            assert active_gw is not None
            rows = old.get(pair, [])
            ep_ids = list(dict.fromkeys(r.episode_id for r in rows if r.episode_id))
            if not ep_ids and idx[pair].episode_id:
                ep_ids = [idx[pair].episode_id]  # fallback for Phase-2 DBs lacking ws_findings
            try:
                for ep in ep_ids:
                    active_gw.retract(episode_id=ep, reason=f"{pair[0]}: file removed")
            except GatewayMismatch:
                raise
            except Exception as exc:
                report.errors.append(f"{_label(*pair)}: {type(exc).__name__}: {exc}")
                continue
            registry.mark_pairs_deleted(project_id, [pair])
            report.facts_removed += len(rows)
            report.files_deleted.append(_label(*pair))

        if include_codebase and active_gw is not None:
            eng = getattr(active_gw, "mesh", None) or getattr(active_gw, "engine", None)
            if eng is not None and hasattr(eng, "update_codebase"):
                try:
                    prefix = f"{project_id}::"
                    has_proj_manifest = any(
                        str(r.get("rel_path") or "").startswith(prefix)
                        for r in eng.store.list_code_manifest(include_deleted=False)
                    )
                    if has_proj_manifest:
                        report.codebase_summary = eng.update_codebase(root, include_docs=True, project_id=project_id)
                    else:
                        report.codebase_summary = eng.init_codebase(root, include_docs=True, project_id=project_id)
                except Exception as exc:
                    report.codebase_summary = {"error": f"{type(exc).__name__}: {exc}"}

        if active_gw is not None and (work or gone):
            after = active_gw.dispute_count()
            if before is not None and after is not None:
                report.new_disputes = max(0, after - before)

        mesh_obj = (
            (getattr(active_gw, "mesh", None) or getattr(active_gw, "engine", None))
            if active_gw is not None
            else None
        )
        # Keep CodeGraphStore synced when backed by a file DB (before closing active_gw)
        db_str = str(getattr(registry, "db_path", "") or "")
        if db_str and db_str != ":memory:" and (work or gone or include_codebase):
            try:
                from memorymesh.codegraph.store import CodeGraphStore

                cg = CodeGraphStore(db_str)
                cg.build_project(project_id, root, ignore=ignore)
                if mesh_obj is not None and getattr(mesh_obj, "store", None) is not None:
                    cg.link_claims(project_id, mesh_obj.store.list_facts())
            except Exception:
                pass

        if mesh_obj is not None:
            try:
                from memorymesh.context.summary import write_summary_file

                write_summary_file(mesh_obj, root, project_id=entry.project_id, create_dir=False)
            except Exception:
                pass
    finally:
        if owns_gateway and active_gw is not None:
            close_fn = getattr(active_gw, "close", None)
            if callable(close_fn):
                close_fn()

    registry.upsert_files(project_id, doc_rows)
    registry.mark_pairs_deleted(project_id, doc_gone)
    registry.add_pending(project_id, tasks)
    registry.set_meta(f"project_root:{project_id}", str(root))
    if commit:
        registry.set_meta(f"mined:{project_id}", commit)
    registry.mark_scanned(
        project_id,
        commit=None if report.errors else commit,
        scanner_version=version,
    )
    if (
        not report.errors
        and not report.files_added
        and not report.files_changed
        and not report.files_deleted
        and report.facts_added == 0
        and report.facts_updated == 0
        and report.facts_removed == 0
    ):
        report.up_to_date = True
    return report
