"""Alias-only entity resolution with ambiguity flagging (PRD §4.5)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


def _normalize_entity_token(name: str) -> str:
    """Lowercase and strip punctuation/separators for alias table lookup."""
    return re.sub(r"[^a-z0-9]+", "", name.strip().lower())


@dataclass(frozen=True)
class EntityResolution:
    entity_id: str
    canonical_name: str
    entity_type: str
    is_new: bool
    ambiguous_candidates: tuple[str, ...] = ()


class EntityResolver:
    """Strict alias-based entity resolver (never auto-merges by embedding similarity)."""

    def __init__(self, aliases_cfg: dict[str, Any]) -> None:
        self._entities: dict[str, dict[str, Any]] = {}
        self._lookup: dict[str, str] = {}
        raw_entities = aliases_cfg.get("entities", {})
        for canonical, meta in raw_entities.items():
            etype = str((meta or {}).get("type", "Unknown"))
            self._entities[canonical] = {"type": etype}
            self._lookup[_normalize_entity_token(canonical)] = canonical
            for alias in (meta or {}).get("aliases", []):
                self._lookup[_normalize_entity_token(str(alias))] = canonical

    def resolve(self, raw_name: str) -> EntityResolution:
        cleaned = raw_name.strip()
        norm = _normalize_entity_token(cleaned)
        canonical = self._lookup.get(norm)
        if canonical:
            return EntityResolution(
                entity_id=canonical,
                canonical_name=canonical,
                entity_type=self._entities[canonical]["type"],
                is_new=False,
            )

        # Check if an unknown string is an ambiguous prefix/substring of 2+ distinct known entities
        candidates = tuple(
            sorted(
                c
                for c in self._entities
                if norm and (norm in _normalize_entity_token(c) or _normalize_entity_token(c).startswith(norm))
            )
        )
        return EntityResolution(
            entity_id=cleaned,
            canonical_name=cleaned,
            entity_type="Unknown",
            is_new=True,
            ambiguous_candidates=candidates if len(candidates) > 1 else (),
        )
