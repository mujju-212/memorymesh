"""Pure diff of stored findings vs freshly scanned findings for one (file, scanner)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from memorymesh.registry import StoredFinding
from memorymesh.scan.model import Finding
from memorymesh.scan.predicates import MULTI_VALUED


def key_of(item: StoredFinding | Finding) -> tuple[str, str, str]:
    if isinstance(item, StoredFinding):
        return (item.subject_local, item.predicate, item.value)
    return (item.local, item.predicate, item.value)


@dataclass(frozen=True)
class ChangeSet:
    emit: tuple[Finding, ...]
    kept: tuple[StoredFinding, ...]
    updated: tuple[tuple[StoredFinding, Finding], ...]
    removed: tuple[StoredFinding, ...]
    added: tuple[Finding, ...]

    @property
    def has_work(self) -> bool:
        return bool(self.emit or self.removed)


def diff_findings(
    old: Iterable[StoredFinding], new: Iterable[Finding]
) -> ChangeSet:
    old_by = {key_of(o): o for o in old}
    new_by = {key_of(f): f for f in new}

    kept = tuple(o for k, o in old_by.items() if k in new_by)
    gone = [o for k, o in old_by.items() if k not in new_by]
    fresh = [f for k, f in new_by.items() if k not in old_by]

    fresh_by_slot: dict[tuple[str, str], list[Finding]] = {}
    for f in fresh:
        fresh_by_slot.setdefault((f.local, f.predicate), []).append(f)

    updated: list[tuple[StoredFinding, Finding]] = []
    removed: list[StoredFinding] = []
    used: set[tuple[str, str]] = set()
    for o in gone:
        slot = (o.subject_local, o.predicate)
        repl = fresh_by_slot.get(slot)
        if repl and o.predicate not in MULTI_VALUED and slot not in used:
            updated.append((o, repl[0]))
            used.add(slot)
        else:
            removed.append(o)

    added = tuple(f for f in fresh if (f.local, f.predicate) not in used)
    return ChangeSet(
        emit=tuple(fresh),
        kept=kept,
        updated=tuple(updated),
        removed=tuple(removed),
        added=added,
    )
