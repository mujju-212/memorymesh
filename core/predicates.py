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
    aliases: tuple[str, ...] = ()
    range: tuple[int, int] | None = None


def _norm_key(text: str) -> str:
    return " ".join(text.strip().lower().replace("_", " ").replace("-", " ").split())


class PredicateRegistry:
    """Resolves predicate names and aliases without silent guessing."""

    def __init__(self, predicates_cfg: dict[str, Any]) -> None:
        self._specs: dict[str, PredicateSpec] = {}
        self._lookup: dict[str, str] = {}
        raw_preds = predicates_cfg.get("predicates", {})
        for canonical, meta in raw_preds.items():
            meta = meta or {}
            raw_aliases = tuple(str(a) for a in (meta.get("aliases") or []))
            raw_range = meta.get("range")
            parsed_range: tuple[int, int] | None = None
            if isinstance(raw_range, (list, tuple)) and len(raw_range) == 2:
                parsed_range = (int(raw_range[0]), int(raw_range[1]))
            spec = PredicateSpec(
                name=canonical,
                cardinality=str(meta.get("cardinality", "single")),
                value_type=str(meta.get("type", "string")),
                unit=meta.get("unit"),
                mapped=True,
                aliases=raw_aliases,
                range=parsed_range,
            )
            self._specs[canonical] = spec
            self._lookup[_norm_key(canonical)] = canonical
            self._lookup[canonical.strip().lower()] = canonical
            for alias in raw_aliases:
                self._lookup[_norm_key(alias)] = canonical
                self._lookup[alias.strip().lower()] = canonical

    def resolve(self, raw_predicate: str) -> PredicateSpec:
        """Resolve a predicate string; unknown predicates become unmapped:<text> (multi-valued)."""
        key_exact = raw_predicate.strip().lower()
        key_norm = _norm_key(raw_predicate)
        canonical = self._lookup.get(key_exact) or self._lookup.get(key_norm)
        if canonical:
            return self._specs[canonical]
        unmapped_raw = raw_predicate.strip()
        if unmapped_raw.lower().startswith("unmapped:"):
            unmapped_raw = unmapped_raw[len("unmapped:"):]
        unmapped_norm = _norm_key(unmapped_raw)
        unmapped_name = f"unmapped:{unmapped_norm.replace(' ', '_')}"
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
