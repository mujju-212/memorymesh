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
    half_life_days: float | None = None
    stale_threshold: float = 0.50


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
                half_life_days=float(meta["half_life_days"]) if meta.get("half_life_days") is not None else None,
                stale_threshold=float(meta.get("stale_threshold", 0.50)),
            )
            self._specs[canonical] = spec
            self._lookup[_norm_key(canonical)] = canonical
            self._lookup[canonical.strip().lower()] = canonical
            for alias in raw_aliases:
                self._lookup[_norm_key(alias)] = canonical
                self._lookup[alias.strip().lower()] = canonical

    def resolve(self, raw_predicate: str) -> PredicateSpec:
        """Resolve a predicate string; unknown predicates become unmapped:<text> with inferred type."""
        key_exact = raw_predicate.strip().lower()
        key_norm = _norm_key(raw_predicate)
        canonical = self._lookup.get(key_exact) or self._lookup.get(key_norm)
        if canonical:
            return self._specs[canonical]
        unmapped_raw = raw_predicate.strip()
        if unmapped_raw.lower().startswith("unmapped:"):
            unmapped_raw = unmapped_raw[len("unmapped:"):]
        unmapped_norm = _norm_key(unmapped_raw)
        # If the stripped name matches a promoted/registered predicate, resolve to it
        promoted = self._lookup.get(unmapped_raw.lower()) or self._lookup.get(unmapped_norm)
        if promoted:
            return self._specs[promoted]
        unmapped_name = f"unmapped:{unmapped_norm.replace(' ', '_')}"
        tokens = set(unmapped_norm.split())
        if "version" in tokens or unmapped_norm.endswith("ver"):
            inferred_type = "semver"
        elif tokens & {"port", "count", "limit", "size", "connections", "replicas", "workers", "threads"}:
            inferred_type = "int"
        elif tokens & {"enabled", "disabled", "active", "readonly", "compliant"} or unmapped_norm.startswith(("is ", "has ")):
            inferred_type = "bool"
        else:
            inferred_type = "string"
        return PredicateSpec(
            name=unmapped_name,
            cardinality="single",
            value_type=inferred_type,
            unit=None,
            mapped=False,
        )

    def get(self, canonical_name: str) -> PredicateSpec:
        if canonical_name in self._specs:
            return self._specs[canonical_name]
        return self.resolve(canonical_name)

    def register_predicate(
        self,
        name: str,
        cardinality: str = "single",
        value_type: str = "string",
        unit: str | None = None,
        aliases: tuple[str, ...] | list[str] = (),
        half_life_days: float | None = None,
        stale_threshold: float = 0.50,
    ) -> PredicateSpec:
        """Register or promote a predicate at runtime."""
        canonical = name.strip()
        if canonical.lower().startswith("unmapped:"):
            canonical = canonical[len("unmapped:"):]
        norm_aliases = tuple(str(a).strip() for a in aliases if str(a).strip())
        spec = PredicateSpec(
            name=canonical,
            cardinality=cardinality,
            value_type=value_type,
            unit=unit,
            mapped=True,
            aliases=norm_aliases,
            half_life_days=half_life_days,
            stale_threshold=stale_threshold,
        )
        self._specs[canonical] = spec
        self._lookup[_norm_key(canonical)] = canonical
        self._lookup[canonical.lower()] = canonical
        for al in norm_aliases:
            self._lookup[_norm_key(al)] = canonical
            self._lookup[al.lower()] = canonical
        return spec
