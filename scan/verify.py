"""Read-only drift & staleness verifier (`memorymesh verify`, Phase 5)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from memorymesh.core.engine import MemoryMesh
from memorymesh.scan import gitinfo
from memorymesh.scan.injection import InjectionHit, detect_injections
from memorymesh.scan.model import Scanner
from memorymesh.scan.predicates import PREDICATES
from memorymesh.scan.runner import scan_project
from memorymesh.scan.scanners import SCANNERS
from memorymesh.scope import qualify
from memorymesh.workspace import DEFAULT_IGNORE

_SCANNER_PREDS = frozenset(PREDICATES.keys())


@dataclass(frozen=True)
class DriftItem:
    kind: str  # "DRIFT" | "ORPHAN" | "UNTRACKED"
    subject: str
    predicate: str
    memory_value: str | None
    file_value: str | None
    file_path: str | None = None
    fact_id: str | None = None


@dataclass
class VerifyReport:
    project_id: str
    head: str | None = None
    last_commit: str | None = None
    commit_stale: bool = False
    drifts: list[DriftItem] = field(default_factory=list)
    injections: list[InjectionHit] = field(default_factory=list)
    open_disputes: int = 0
    unmapped_predicates: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.drifts and not self.injections and not self.commit_stale

    def as_dict(self) -> dict:
        return {
            "project_id": self.project_id,
            "ok": self.ok,
            "head": self.head,
            "last_commit": self.last_commit,
            "commit_stale": self.commit_stale,
            "drifts": [asdict(d) for d in self.drifts],
            "injections": [asdict(i) for i in self.injections],
            "open_disputes": self.open_disputes,
            "unmapped_predicates": self.unmapped_predicates,
        }


def verify_project(
    root: Path,
    project_id: str,
    mesh: MemoryMesh,
    *,
    ignore: Iterable[str] = DEFAULT_IGNORE,
    last_commit: str | None = None,
    scanners: Sequence[Scanner] = SCANNERS,
) -> VerifyReport:
    """Dry-run rescan comparing live files against active MemoryMesh facts (writes nothing)."""
    root = Path(root).resolve()
    head = gitinfo.head_commit(root)
    report = VerifyReport(
        project_id=project_id,
        head=head,
        last_commit=last_commit,
        commit_stale=bool(head and last_commit and head != last_commit),
    )

    scan_res = scan_project(root, project_id, ignore=ignore, scanners=scanners)

    # 1. Build live file map: (qualified_subject, predicate) -> list[(value, relpath)]
    live_map: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for fs in scan_res.files:
        for f in fs.findings:
            subj = qualify("project", project_id, f.local)
            live_map.setdefault((subj, f.predicate), []).append((f.value, fs.relpath))

    # 2. Load active/disputed facts for this project from MemoryStore
    prefix = f"project:{project_id}"
    all_facts = [
        f
        for f in mesh.store.list_facts()
        if str(f["entity_id"]) == prefix or str(f["entity_id"]).startswith(prefix + "/")
    ]
    active_scanner: dict[tuple[str, str], list[dict]] = {}
    unmapped: set[str] = set()
    disputes = 0
    for f in all_facts:
        if f["status"] == "DISPUTED":
            disputes += 1
        if str(f["predicate"]).startswith("unmapped:"):
            unmapped.add(str(f["predicate"]))
        if f["status"] in {"ACTIVE", "SUSPECT"} and f["predicate"] in _SCANNER_PREDS:
            active_scanner.setdefault((str(f["entity_id"]), str(f["predicate"])), []).append(f)

    report.open_disputes = disputes
    report.unmapped_predicates = sorted(unmapped)

    # 3. Compare live vs memory
    all_keys = sorted(set(live_map.keys()) | set(active_scanner.keys()))
    for subj, pred in all_keys:
        live_vals = live_map.get((subj, pred), [])
        mem_facts = active_scanner.get((subj, pred), [])
        live_set = {v for v, _ in live_vals}
        mem_set = {str(f["value"]) for f in mem_facts}

        if live_set and not mem_set:
            for val, rp in live_vals:
                report.drifts.append(DriftItem("UNTRACKED", subj, pred, None, val, rp, None))
        elif mem_set and not live_set:
            for f in mem_facts:
                report.drifts.append(DriftItem("ORPHAN", subj, pred, str(f["value"]), None, None, f["fact_id"]))
        elif live_set != mem_set:
            rp = live_vals[0][1] if live_vals else None
            fid = mem_facts[0]["fact_id"] if mem_facts else None
            report.drifts.append(
                DriftItem(
                    "DRIFT",
                    subj,
                    pred,
                    ", ".join(sorted(mem_set)),
                    ", ".join(sorted(live_set)),
                    rp,
                    fid,
                )
            )

    # 4. Scan markdown/doc files for prompt-injection payloads
    for rel in scan_res.all_paths:
        if rel.lower().endswith((".md", ".rst", ".txt", ".adoc")):
            try:
                text = (root / rel).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            report.injections.extend(detect_injections(text, path=rel))

    return report
