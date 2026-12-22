"""Stateful bi-temporal codebase indexer mapping source deltas to MemoryMesh events."""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from memorymesh.capture.scrub import scrub_secrets
from memorymesh.codebase.extractor import ClaimSpec, CodebaseExtractor, EntitySpec, ExtractedFile, rel_path_to_module
from memorymesh.codebase.scanner import CodebaseScanner, ScanResult, ScannedFile, _categorize_file, _is_sensitive_path
from memorymesh.core.entities import EntityResolver, _normalize_entity_token
from memorymesh.core.events import EventType, EvidenceBasis, ExtractionLabel, Role, SourceClass, ensure_utc, iso_utc
from memorymesh.core.normalize import normalize_value

if TYPE_CHECKING:
    from memorymesh.core.engine import MemoryMesh

logger = logging.getLogger(__name__)


@dataclass
class IndexReport:
    root_path: str
    mode: str
    files_added: int = 0
    files_modified: int = 0
    files_unchanged: int = 0
    files_deleted: int = 0
    files_skipped_sensitive: int = 0
    files_skipped_ignored: int = 0
    entities_registered: int = 0
    claims_emitted: int = 0
    retractions_emitted: int = 0
    commits_replayed: int = 0
    parse_errors: list[str] = field(default_factory=list)
    touched_partitions: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "root_path": self.root_path,
            "mode": self.mode,
            "files_added": self.files_added,
            "files_modified": self.files_modified,
            "files_unchanged": self.files_unchanged,
            "files_deleted": self.files_deleted,
            "files_skipped_sensitive": self.files_skipped_sensitive,
            "files_skipped_ignored": self.files_skipped_ignored,
            "entities_registered": self.entities_registered,
            "claims_emitted": self.claims_emitted,
            "retractions_emitted": self.retractions_emitted,
            "commits_replayed": self.commits_replayed,
            "parse_errors": list(self.parse_errors),
            "touched_partitions": self.touched_partitions,
        }


def _claim_key(c: dict[str, Any], pred_registry: Any) -> tuple[Any, ...]:
    subj = str(c["subject"])
    pred = str(c["predicate"])
    vkind = c.get("value_kind", "single")
    if vkind == "multi":
        spec = pred_registry.resolve(pred)
        return ("multi", subj, pred, normalize_value(c["value"], spec.value_type))
    return ("single", subj, pred)


def _claim_spec_to_dict(cs: ClaimSpec) -> dict[str, Any]:
    return {
        "subject": cs.subject,
        "predicate": cs.predicate,
        "value": cs.value,
        "value_kind": cs.value_kind,
        "source_class": cs.source_class.value,
        "source_id": cs.source_id,
        "extraction_label": cs.extraction_label.value,
        "depends_on": [dict(d) for d in cs.depends_on],
        "context": dict(cs.context),
    }


def _file_mtime_utc(sf: ScannedFile) -> datetime:
    try:
        return datetime.fromtimestamp(sf.mtime_ns / 1_000_000_000.0, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return datetime.now(timezone.utc)


class CodebaseIndexer:
    """Indexes repositories and incremental code changes into MemoryMesh's bi-temporal event log."""

    def __init__(
        self,
        engine: MemoryMesh,
        *,
        include_docs: bool = True,
        include_polyglot: bool = True,
        exclude: list[str] | None = None,
        use_default_excludes: bool = True,
        max_file_bytes: int = 512_000,
        use_graphify_polyglot: bool = True,
        agent_id: str = "codebase-indexer@local",
        project_id: str | None = None,
    ) -> None:
        self.engine = engine
        self.agent_id = agent_id
        self.project_id = project_id
        self.scanner = CodebaseScanner(
            include_docs=include_docs,
            include_polyglot=include_polyglot,
            exclude=exclude,
            use_default_excludes=use_default_excludes,
            max_file_bytes=max_file_bytes,
        )
        self.extractor = CodebaseExtractor(use_graphify_polyglot=use_graphify_polyglot)
        self._watch_lock = threading.Lock()

    def _manifest_key(self, rel_path: str) -> str:
        if self.project_id:
            prefix = f"{self.project_id}::"
            return rel_path if rel_path.startswith(prefix) else f"{prefix}{rel_path}"
        return rel_path

    def _strip_manifest_key(self, key: str) -> str:
        if self.project_id:
            prefix = f"{self.project_id}::"
            if key.startswith(prefix):
                return key[len(prefix) :]
        return key

    def _qualify_entity(self, entity_id: str) -> str:
        if not self.project_id:
            return entity_id
        s = str(entity_id)
        if s.startswith("project:") or s.startswith("workspace:"):
            return s
        return f"project:{self.project_id}/{s}"

    def _project_manifest_rows(self, *, include_deleted: bool = False) -> list[dict[str, Any]]:
        rows = self.engine.store.list_code_manifest(include_deleted=include_deleted)
        out: list[dict[str, Any]] = []
        if self.project_id:
            prefix = f"{self.project_id}::"
            for r in rows:
                raw_rel = str(r.get("rel_path") or "")
                if raw_rel.startswith(prefix):
                    copied = dict(r)
                    copied["rel_path"] = raw_rel[len(prefix) :]
                    out.append(copied)
            return out
        for r in rows:
            raw_rel = str(r.get("rel_path") or "")
            if "::" not in raw_rel:
                out.append(r)
        return out

    def init_or_update(
        self,
        root_path: str | Path = ".",
        *,
        update_only: bool = False,
        subpaths: list[str] | None = None,
        git_history: int = 0,
        force_rehash: bool = False,
    ) -> IndexReport:
        """Initialize full codebase memory or incrementally index modified/deleted files."""
        root = Path(root_path).resolve()
        self._last_history_totals = None
        if not update_only and git_history > 0:
            hist_commits = self.backfill_git_history(root, max_commits=git_history, subpaths=subpaths)
        else:
            hist_commits = 0

        manifest_rows = self._project_manifest_rows(include_deleted=False)
        scan_res = self.scanner.scan(
            root,
            manifest_rows=manifest_rows,
            subpaths=subpaths,
            force_rehash=force_rehash,
        )

        mode = "update" if (update_only or manifest_rows) else "init"
        report = self._apply_scan_result(
            root=root,
            scan_res=scan_res,
            mode=mode,
            explicit_valid_from=None,
            commit_sha=None,
        )
        report.commits_replayed = hist_commits
        hist_totals = getattr(self, "_last_history_totals", None)
        if hist_totals is not None:
            report.files_added += hist_totals.files_added
            report.files_modified += hist_totals.files_modified
            report.files_deleted += hist_totals.files_deleted
            report.entities_registered += hist_totals.entities_registered
            report.claims_emitted += hist_totals.claims_emitted
            report.retractions_emitted += hist_totals.retractions_emitted
            report.touched_partitions += hist_totals.touched_partitions
            if hist_totals.parse_errors:
                report.parse_errors.extend(hist_totals.parse_errors)
        return report

    def backfill_git_history(
        self,
        root_path: str | Path = ".",
        *,
        max_commits: int = 10,
        subpaths: list[str] | None = None,
    ) -> int:
        """Read-only chronological replay of recent git commits using commit timestamps as valid_from."""
        root = Path(root_path).resolve()
        if max_commits <= 0 or not (root / ".git").exists():
            return 0

        try:
            proc = subprocess.run(
                ["git", "-C", str(root), "log", "--reverse", "-n", str(int(max_commits)), "--format=%H|%aI"],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
        except (OSError, subprocess.SubprocessError):
            return 0
        if proc.returncode != 0 or not proc.stdout.strip():
            return 0

        commits: list[tuple[str, datetime]] = []
        for line in proc.stdout.splitlines():
            if "|" not in line:
                continue
            sha, iso_str = line.split("|", 1)
            sha = sha.strip()
            if not sha:
                continue
            try:
                commits.append((sha, ensure_utc(iso_str.strip())))
            except Exception:
                continue

        replayed = 0
        hist_agg = IndexReport(root_path=str(root), mode="git_history")
        for sha, commit_dt in commits:
            ls_proc = subprocess.run(
                ["git", "-C", str(root), "ls-tree", "-r", "-z", "--name-only", sha],
                capture_output=True,
                check=False,
                timeout=30,
            )
            if ls_proc.returncode != 0:
                continue

            raw_names = [p.decode("utf-8", errors="replace") for p in ls_proc.stdout.split(b"\x00") if p]
            manifest_rows = self._project_manifest_rows(include_deleted=False)
            prev_map = {str(r["rel_path"]): r for r in manifest_rows}
            scan_res = ScanResult(root_path=root)
            seen_in_commit: set[str] = set()

            for rel_posix in sorted(raw_names):
                if _is_sensitive_path(rel_posix):
                    continue
                if any(ig in rel_posix.split("/") or rel_posix.startswith(f"{ig}/") for ig in self.scanner.ignore_dirs):
                    continue
                if subpaths and not any(
                    rel_posix == sp.strip("/") or rel_posix.startswith(f"{sp.strip('/')}/")
                    for sp in subpaths
                ):
                    continue
                cat = _categorize_file(
                    Path(rel_posix),
                    include_docs=self.scanner.include_docs,
                    include_polyglot=self.scanner.include_polyglot,
                )
                if cat is None:
                    continue

                show_proc = subprocess.run(
                    ["git", "-C", str(root), "show", f"{sha}:{rel_posix}"],
                    capture_output=True,
                    check=False,
                    timeout=15,
                )
                if show_proc.returncode != 0:
                    continue
                raw_bytes = show_proc.stdout
                if len(raw_bytes) > self.scanner.max_file_bytes or b"\x00" in raw_bytes[:8192]:
                    continue

                import hashlib

                digest = hashlib.sha256(raw_bytes).hexdigest()
                seen_in_commit.add(rel_posix)
                prev = prev_map.get(rel_posix)
                if prev is not None and prev.get("file_sha256") == digest:
                    scan_res.unchanged.append(rel_posix)
                    continue

                sf = ScannedFile(
                    rel_path=rel_posix,
                    abs_path=root / rel_posix,
                    category=cat,
                    sha256=digest,
                    mtime_ns=int(commit_dt.timestamp() * 1_000_000_000),
                    size_bytes=len(raw_bytes),
                    raw_bytes=raw_bytes,
                )
                if prev is None:
                    scan_res.added.append(sf)
                else:
                    scan_res.modified.append(sf)

            for prev_path in sorted(prev_map):
                if prev_path not in seen_in_commit:
                    if not subpaths or any(
                        prev_path == sp.strip("/") or prev_path.startswith(f"{sp.strip('/')}/")
                        for sp in subpaths
                    ):
                        scan_res.deleted.append(prev_path)

            if scan_res.changed or scan_res.deleted:
                step_rep = self._apply_scan_result(
                    root=root,
                    scan_res=scan_res,
                    mode="git_history",
                    explicit_valid_from=commit_dt,
                    commit_sha=sha,
                )
                hist_agg.files_added += step_rep.files_added
                hist_agg.files_modified += step_rep.files_modified
                hist_agg.files_deleted += step_rep.files_deleted
                hist_agg.entities_registered += step_rep.entities_registered
                hist_agg.claims_emitted += step_rep.claims_emitted
                hist_agg.retractions_emitted += step_rep.retractions_emitted
                hist_agg.touched_partitions += step_rep.touched_partitions
                if step_rep.parse_errors:
                    hist_agg.parse_errors.extend(step_rep.parse_errors)
                replayed += 1

        self._last_history_totals = hist_agg
        return replayed

    def watch(
        self,
        root_path: str | Path = ".",
        *,
        interval_s: float = 2.0,
        stop_event: threading.Event | None = None,
        on_update: Callable[[IndexReport], None] | None = None,
        max_cycles: int | None = None,
    ) -> None:
        """Continuously watch a repository for changed/deleted files and index incrementally."""
        cycles = 0
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            with self._watch_lock:
                report = self.init_or_update(root_path, update_only=True)
            if (report.files_added or report.files_modified or report.files_deleted) and on_update is not None:
                on_update(report)
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            if stop_event is not None:
                if stop_event.wait(max(0.2, float(interval_s))):
                    break
            else:
                time.sleep(max(0.2, float(interval_s)))

    def _known_symbol_index(self) -> dict[str, str]:
        idx: dict[str, str] = {}
        entities = self.engine.cfg.aliases.get("entities", {}) or {}
        proj_prefix = f"project:{self.project_id}/" if self.project_id else ""
        for canonical, meta in entities.items():
            if proj_prefix and not canonical.startswith(proj_prefix):
                continue
            local = canonical[len(proj_prefix) :] if proj_prefix else canonical
            if local.startswith("code:module:"):
                mod_name = local[len("code:module:") :]
                idx[mod_name] = local
            elif local.startswith("code:symbol:"):
                dotted = local[len("code:symbol:") :]
                idx[dotted] = local
            for alias in (meta or {}).get("aliases") or []:
                idx.setdefault(str(alias), local)
        return idx

    def _register_entities_batch(self, extracted_files: list[ExtractedFile]) -> int:
        entities_cfg = self.engine.cfg.aliases.setdefault("entities", {})

        # Track normalized tokens already owned by canonical entities so short aliases never create collisions
        existing_norm_owner: dict[str, str] = {}
        for canon, meta in entities_cfg.items():
            for form in [canon, *((meta or {}).get("aliases") or [])]:
                norm = _normalize_entity_token(str(form))
                if norm:
                    existing_norm_owner.setdefault(norm, canon)

        # Collect batch aliases and detect intra-batch short-alias collisions
        alias_claimants: dict[str, set[str]] = {}
        specs_by_canon: dict[str, EntitySpec] = {}
        for ef in extracted_files:
            for spec in ef.entities:
                specs_by_canon[spec.canonical_id] = spec
                for al in spec.aliases:
                    norm = _normalize_entity_token(al)
                    if norm:
                        alias_claimants.setdefault(norm, set()).add(spec.canonical_id)

        to_persist: list[tuple[str, str, dict[str, Any]]] = []
        for canon, spec in sorted(specs_by_canon.items()):
            prev_entry = entities_cfg.get(canon)
            merged_aliases = list((prev_entry or {}).get("aliases") or [])
            canon_norm = _normalize_entity_token(canon)
            if canon_norm:
                existing_norm_owner[canon_norm] = canon

            for al in spec.aliases:
                norm = _normalize_entity_token(al)
                if not norm:
                    continue
                claimants = alias_claimants.get(norm, set())
                owner = existing_norm_owner.get(norm)
                # Attach short alias only when it uniquely identifies this canonical entity
                if len(claimants) <= 1 and (owner is None or owner == canon):
                    if al != canon and al not in merged_aliases:
                        merged_aliases.append(al)
                    existing_norm_owner[norm] = canon

            entry = {"type": spec.entity_type, "aliases": merged_aliases}
            if prev_entry != entry:
                entities_cfg[canon] = entry
                to_persist.append(("entity", canon, entry))

        if to_persist:
            self.engine.store.save_runtime_schema_batch(to_persist)
            self.engine._entity_resolver = EntityResolver(self.engine.cfg.aliases)
        return len(to_persist)

    def _compute_valid_from(
        self,
        prev_manifest: dict[str, Any] | None,
        candidate_dt: datetime,
    ) -> datetime:
        vf = ensure_utc(candidate_dt)
        if prev_manifest is not None and prev_manifest.get("last_valid_from"):
            prev_vf = ensure_utc(prev_manifest["last_valid_from"])
            if vf <= prev_vf:
                vf = prev_vf + timedelta(microseconds=1)
        return vf

    def _apply_scan_result(
        self,
        *,
        root: Path,
        scan_res: ScanResult,
        mode: str,
        explicit_valid_from: datetime | None,
        commit_sha: str | None,
    ) -> IndexReport:
        report = IndexReport(
            root_path=str(root),
            mode=mode,
            files_added=len(scan_res.added),
            files_modified=len(scan_res.modified),
            files_unchanged=len(scan_res.unchanged),
            files_deleted=len(scan_res.deleted),
            files_skipped_sensitive=len(scan_res.skipped_sensitive),
            files_skipped_ignored=len(scan_res.skipped_ignored),
        )

        changed_files = scan_res.changed
        if not changed_files and not scan_res.deleted:
            return report

        all_manifests = {
            str(r["rel_path"]): r for r in self._project_manifest_rows(include_deleted=True)
        }
        pred_registry = self.engine._predicate_registry
        now_utc = datetime.now(timezone.utc)

        known_sym_idx = self._known_symbol_index()
        extracted_files = self.extractor.extract_batch(changed_files, known_symbol_index=known_sym_idx)
        if self.project_id:
            from dataclasses import replace as _dc_replace

            qualified_files: list[ExtractedFile] = []
            for ef in extracted_files:
                q_entities = [
                    _dc_replace(spec, canonical_id=self._qualify_entity(spec.canonical_id))
                    for spec in ef.entities
                ]
                q_claims = []
                for cs in ef.claims:
                    q_deps = tuple(
                        {**dep, "entity": self._qualify_entity(str(dep["entity"]))}
                        if isinstance(dep, dict) and dep.get("entity")
                        else dep
                        for dep in cs.depends_on
                    )
                    q_claims.append(
                        _dc_replace(
                            cs,
                            subject=self._qualify_entity(cs.subject),
                            depends_on=q_deps,
                        )
                    )
                qualified_files.append(
                    _dc_replace(ef, entities=q_entities, claims=q_claims)
                )
            extracted_files = qualified_files
        scanned_by_rel = {sf.rel_path: sf for sf in changed_files}

        report.entities_registered = self._register_entities_batch(extracted_files)

        episodes_with_claims: list[dict[str, Any]] = []
        manifest_updates: list[dict[str, Any]] = []
        manifest_deletes: list[dict[str, Any]] = []

        for ef in extracted_files:
            if ef.parse_error:
                report.parse_errors.append(f"{ef.rel_path}: {ef.parse_error}")

            sf = scanned_by_rel[ef.rel_path]
            prev_manifest = all_manifests.get(ef.rel_path)
            cand_dt = explicit_valid_from if explicit_valid_from is not None else max(_file_mtime_utc(sf), now_utc)
            vf = self._compute_valid_from(prev_manifest, cand_dt)
            rec_at = vf if explicit_valid_from is not None else now_utc
            is_update_file = prev_manifest is not None

            prev_claims_list: list[dict[str, Any]] = (
                list(prev_manifest.get("emitted_claims") or []) if (prev_manifest and prev_manifest.get("status") == "active") else []
            )
            prev_by_key = {_claim_key(c, pred_registry): c for c in prev_claims_list}
            new_claims_dicts = [_claim_spec_to_dict(cs) for cs in ef.claims]
            new_by_key = {_claim_key(c, pred_registry): c for c in new_claims_dicts}

            emitted_claim_payloads: list[dict[str, Any]] = []
            retraction_lines: list[str] = []

            # Identify removed claims first (polarity=False on UPDATE -> R8/R9 historical preservation + cascade)
            for k, old_c in prev_by_key.items():
                if k not in new_by_key:
                    subj = old_c["subject"]
                    pred = old_c["predicate"]
                    old_val = old_c["value"]
                    if pred == "file_status" and old_c.get("value_kind") == "single":
                        line = scrub_secrets(f"[REMOVED] {subj} file_status = deleted")
                        retraction_lines.append(line)
                        emitted_claim_payloads.append(
                            {
                                "subject": subj,
                                "predicate": "file_status",
                                "value": "deleted",
                                "quote": line,
                                "event_type": EventType.UPDATE,
                                "polarity": True,
                                "valid_from": vf,
                                "valid_from_explicit": True,
                                "extraction_label": ExtractionLabel.EXTRACTED,
                                "evidence_basis": EvidenceBasis.OBSERVED,
                                "source_class": SourceClass(old_c.get("source_class", SourceClass.VERIFIED_TOOL.value)),
                                "source_id": old_c.get("source_id", "codebase-indexer"),
                                "extractor_version": "codebase-ast-v1",
                            }
                        )
                    else:
                        line = scrub_secrets(f"[REMOVED] {subj} | {pred}: {old_val}")
                        retraction_lines.append(line)
                        emitted_claim_payloads.append(
                            {
                                "subject": subj,
                                "predicate": pred,
                                "value": old_val,
                                "quote": line,
                                "event_type": EventType.UPDATE,
                                "polarity": False,
                                "valid_from": vf,
                                "valid_from_explicit": True,
                                "extraction_label": ExtractionLabel.EXTRACTED,
                                "evidence_basis": EvidenceBasis.OBSERVED,
                                "source_class": SourceClass(old_c.get("source_class", SourceClass.VERIFIED_TOOL.value)),
                                "source_id": old_c.get("source_id", "codebase-indexer"),
                                "extractor_version": "codebase-ast-v1",
                            }
                        )
                    report.retractions_emitted += 1

            # Identify added or modified positive claims
            for cs, c_dict in zip(ef.claims, new_claims_dicts):
                k = _claim_key(c_dict, pred_registry)
                old_c = prev_by_key.get(k)
                if old_c is not None:
                    spec = pred_registry.resolve(cs.predicate)
                    if normalize_value(old_c["value"], spec.value_type) == normalize_value(cs.value, spec.value_type):
                        continue
                    ev_type = EventType.UPDATE
                else:
                    # Use UPDATE whenever the file previously had history (handles re-added symbols cleanly via R9)
                    ev_type = EventType.UPDATE if is_update_file else EventType.STATE

                emitted_claim_payloads.append(
                    {
                        "subject": cs.subject,
                        "predicate": cs.predicate,
                        "value": cs.value,
                        "quote": cs.quote,
                        "context": dict(cs.context),
                        "event_type": ev_type,
                        "polarity": True,
                        "valid_from": vf,
                        "valid_from_explicit": True,
                        "extraction_label": cs.extraction_label,
                        "evidence_basis": EvidenceBasis.OBSERVED,
                        "depends_on": list(cs.depends_on),
                        "source_class": cs.source_class,
                        "source_id": cs.source_id,
                        "extractor_version": "codebase-ast-v1",
                    }
                )
                report.claims_emitted += 1

            raw_text = ef.raw_excerpt_text
            if retraction_lines:
                raw_text = raw_text + "\n" + "\n".join(retraction_lines)

            if emitted_claim_payloads:
                ep_idx = len(episodes_with_claims)
                episodes_with_claims.append(
                    {
                        "raw_text": raw_text,
                        "source_id": "codebase-indexer",
                        "source_class": SourceClass.VERIFIED_TOOL,
                        "agent_id": self.agent_id,
                        "role": Role.TOOL_OUTPUT,
                        "occurred_at": vf,
                        "recorded_at": rec_at,
                        "claims": emitted_claim_payloads,
                    }
                )
                manifest_updates.append(
                    {
                        "ep_idx": ep_idx,
                        "rel_path": ef.rel_path,
                        "file_sha256": ef.sha256,
                        "mtime_ns": sf.mtime_ns,
                        "size_bytes": sf.size_bytes,
                        "file_type": ef.category,
                        "last_commit": commit_sha,
                        "last_indexed_at": iso_utc(rec_at),
                        "last_valid_from": iso_utc(vf),
                        "emitted_claims": new_claims_dicts,
                    }
                )

        # Deleted files
        for del_rel in scan_res.deleted:
            prev_manifest = all_manifests.get(del_rel)
            if prev_manifest is None:
                continue
            cand_dt = explicit_valid_from if explicit_valid_from is not None else now_utc
            vf = self._compute_valid_from(prev_manifest, cand_dt)
            rec_at = vf if explicit_valid_from is not None else now_utc

            del_lines = [f"[CODEBASE_FILE_DELETED] path={del_rel} at={iso_utc(vf)}"]
            del_claims: list[dict[str, Any]] = []
            for old_c in prev_manifest.get("emitted_claims") or []:
                subj = old_c["subject"]
                pred = old_c["predicate"]
                old_val = old_c["value"]
                if pred == "file_status" and old_c.get("value_kind") == "single":
                    line = scrub_secrets(f"[DELETED] {subj} file_status = deleted")
                    del_lines.append(line)
                    del_claims.append(
                        {
                            "subject": subj,
                            "predicate": "file_status",
                            "value": "deleted",
                            "quote": line,
                            "event_type": EventType.UPDATE,
                            "polarity": True,
                            "valid_from": vf,
                            "valid_from_explicit": True,
                            "extraction_label": ExtractionLabel.EXTRACTED,
                            "evidence_basis": EvidenceBasis.OBSERVED,
                            "source_class": SourceClass(old_c.get("source_class", SourceClass.VERIFIED_TOOL.value)),
                            "source_id": old_c.get("source_id", "codebase-indexer"),
                            "extractor_version": "codebase-ast-v1",
                        }
                    )
                else:
                    line = scrub_secrets(f"[REMOVED] {subj} | {pred}: {old_val}")
                    del_lines.append(line)
                    del_claims.append(
                        {
                            "subject": subj,
                            "predicate": pred,
                            "value": old_val,
                            "quote": line,
                            "event_type": EventType.UPDATE,
                            "polarity": False,
                            "valid_from": vf,
                            "valid_from_explicit": True,
                            "extraction_label": ExtractionLabel.EXTRACTED,
                            "evidence_basis": EvidenceBasis.OBSERVED,
                            "source_class": SourceClass(old_c.get("source_class", SourceClass.VERIFIED_TOOL.value)),
                            "source_id": old_c.get("source_id", "codebase-indexer"),
                            "extractor_version": "codebase-ast-v1",
                        }
                    )
                report.retractions_emitted += 1

            ep_idx = len(episodes_with_claims)
            episodes_with_claims.append(
                {
                    "raw_text": "\n".join(del_lines),
                    "source_id": "codebase-indexer",
                    "source_class": SourceClass.VERIFIED_TOOL,
                    "agent_id": self.agent_id,
                    "role": Role.TOOL_OUTPUT,
                    "occurred_at": vf,
                    "recorded_at": rec_at,
                    "claims": del_claims,
                }
            )
            manifest_deletes.append(
                {
                    "ep_idx": ep_idx,
                    "rel_path": del_rel,
                    "last_indexed_at": iso_utc(rec_at),
                    "last_valid_from": iso_utc(vf),
                }
            )

        if episodes_with_claims:
            batch_res = self.engine.remember_batch(
                episodes_with_claims,
                auto_replay=True,
                enforce_source_class=True,
            )
            ep_ids: list[str] = batch_res["episode_ids"]
            report.touched_partitions = int(batch_res["touched_partitions"])

            for mu in manifest_updates:
                self.engine.store.upsert_code_manifest(
                    self._manifest_key(mu["rel_path"]),
                    file_sha256=mu["file_sha256"],
                    mtime_ns=mu["mtime_ns"],
                    size_bytes=mu["size_bytes"],
                    file_type=mu["file_type"],
                    last_commit=mu["last_commit"],
                    last_indexed_at=mu["last_indexed_at"],
                    last_valid_from=mu["last_valid_from"],
                    last_episode_id=ep_ids[mu["ep_idx"]],
                    emitted_claims=mu["emitted_claims"],
                    status="active",
                )

            for md in manifest_deletes:
                self.engine.store.mark_code_manifest_deleted(
                    self._manifest_key(md["rel_path"]),
                    last_indexed_at=md["last_indexed_at"],
                    last_valid_from=md["last_valid_from"],
                    last_episode_id=ep_ids[md["ep_idx"]],
                    emitted_claims=[],
                )

        return report
