"""Predicate registry and alias resolution (PRD §4.4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PredicateSpec:
    name: str
    cardinality: str  # "single" | "multi"
    value_type: str   # "semver" | "int" | "quantity" | "bool" | "string"
    unit: str | None = None
    mapped: bool = True


def _norm_key(text: str) -> str:
    return " ".join(text.strip().lower().replace("_", " ").replace("-", " ").split())


class PredicateRegistry:
    """Resolves predicate names and aliases without silent guessing."""

    def __init__(self, predicates_cfg: dict[str, Any]) -> None:
        self._specs: dict[str, PredicateSpec] = {}
        self._lookup: dict[str, str] = {}
        raw_preds = predicates_cfg.get("predicates", {})
        for canonical, meta in raw_preds.items():
            spec = PredicateSpec(
                name=canonical,
                cardinality=str(meta.get("cardinality", "single")),
                value_type=str(meta.get("type", "string")),
                unit=meta.get("unit"),
                mapped=True,
            )
            self._specs[canonical] = spec
            self._lookup[_norm_key(canonical)] = canonical
            self._lookup[canonical.strip().lower()] = canonical
            for alias in meta.get("aliases", []):
                self._lookup[_norm_key(str(alias))] = canonical
                self._lookup[str(alias).strip().lower()] = canonical

    def resolve(self, raw_predicate: str) -> PredicateSpec:
        """Resolve a predicate string; unknown predicates become unmapped:<text> (multi-valued)."""
        key_exact = raw_predicate.strip().lower()
        key_norm = _norm_key(raw_predicate)
        canonical = self._lookup.get(key_exact) or self._lookup.get(key_norm)
        if canonical:
            return self._specs[canonical]
        unmapped_name = f"unmapped:{key_norm.replace(' ', '_')}"
        return PredicateSpec(
            name=unmapped_name,
            cardinality="multi",
            value_type="string",
            unit=None,
            mapped=False,
        )

    def get(self, canonical_name: str) -> PredicateSpec:
        if canonical_name in self._specs:
            return self._specs[canonical_name]
        return self.resolve(canonical_name)
