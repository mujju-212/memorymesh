"""Alias-only entity resolution with ambiguity flagging (PRD §4.5)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


def _normalize_entity_token(name: str) -> str:
    """Lowercase and strip punctuation/separators for alias table lookup."""
    return re.sub(r"[^a-z0-9]+", "", name.strip().lower())


def _sorted_tokens(name: str) -> tuple[str, ...]:
    """Split into lowercase alphanumeric tokens and sort for order-insensitive matching."""
    return tuple(sorted(tok for tok in re.split(r"[^a-z0-9]+", name.strip().lower()) if tok))


_SCOPED_ENTITY_RE = re.compile(r"^((?:workspace|project):[a-z0-9][a-z0-9_-]{0,62}/)(.+)$", re.S)


def _edit_distance(a: str, b: str) -> int:
    """Levenshtein edit distance with early exit when length difference > 2."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > 2:
        return 3
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        curr = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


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
        self._collisions: dict[str, tuple[str, ...]] = {}
        self._forms: dict[str, list[tuple[str, tuple[str, ...]]]] = {}
        self._raw_aliases: dict[str, list[str]] = {}
        self._cache: dict[str, EntityResolution] = {}
        raw_entities = aliases_cfg.get("entities", {})
        for canonical, meta in raw_entities.items():
            etype = str((meta or {}).get("type", "Unknown"))
            self._entities[canonical] = {"type": etype}
            raw_al = [str(a) for a in ((meta or {}).get("aliases") or [])]
            self._raw_aliases[canonical] = list(raw_al)
            forms = [canonical, *raw_al]
            self._forms[canonical] = []
            for form in forms:
                norm = _normalize_entity_token(form)
                if not norm:
                    continue
                self._forms[canonical].append((norm, _sorted_tokens(form)))
                if norm in self._collisions:
                    if canonical not in self._collisions[norm]:
                        self._collisions[norm] = tuple(sorted((*self._collisions[norm], canonical)))
                elif norm in self._lookup and self._lookup[norm] != canonical:
                    prev = self._lookup.pop(norm)
                    self._collisions[norm] = tuple(sorted((prev, canonical)))
                else:
                    self._lookup[norm] = canonical

    def resolve(self, raw_name: str) -> EntityResolution:
        cleaned = raw_name.strip()
        cached = self._cache.get(cleaned)
        if cached is not None:
            return cached
        if cleaned in self._entities:
            res = EntityResolution(
                entity_id=cleaned,
                canonical_name=cleaned,
                entity_type=self._entities[cleaned]["type"],
                is_new=False,
            )
            self._cache[cleaned] = res
            return res
        scoped_match = _SCOPED_ENTITY_RE.match(cleaned)
        if scoped_match and not _SCOPED_ENTITY_RE.match(scoped_match.group(2)):
            prefix, local = scoped_match.group(1), scoped_match.group(2)
            local_res = self.resolve(local)
            res = EntityResolution(
                entity_id=prefix + local_res.entity_id,
                canonical_name=prefix + local_res.canonical_name,
                entity_type=local_res.entity_type,
                is_new=local_res.is_new,
                ambiguous_candidates=tuple(prefix + c for c in local_res.ambiguous_candidates),
            )
            self._cache[cleaned] = res
            return res
        norm = _normalize_entity_token(cleaned)
        if norm in self._collisions:
            res = EntityResolution(
                entity_id=cleaned,
                canonical_name=cleaned,
                entity_type="Unknown",
                is_new=True,
                ambiguous_candidates=self._collisions[norm],
            )
            self._cache[cleaned] = res
            return res

        canonical = self._lookup.get(norm)
        if canonical:
            res = EntityResolution(
                entity_id=canonical,
                canonical_name=canonical,
                entity_type=self._entities[canonical]["type"],
                is_new=False,
            )
            self._cache[cleaned] = res
            return res

        # Check canonical names AND aliases for prefix/substring, token-reordering,
        # and edit-distance <= 2 ambiguity.
        q_tokens = _sorted_tokens(cleaned)
        prefix_candidates: set[str] = set()
        lexical_candidates: set[str] = set()
        for cand, forms in self._forms.items():
            for form_norm, form_tokens in forms:
                if norm and (norm in form_norm or form_norm.startswith(norm)):
                    prefix_candidates.add(cand)
                if len(q_tokens) >= 2 and q_tokens == form_tokens:
                    lexical_candidates.add(cand)
                if len(norm) >= 3 and len(form_norm) >= 3 and _edit_distance(norm, form_norm) <= 2:
                    lexical_candidates.add(cand)

        ambiguous: set[str] = set(lexical_candidates)
        if len(prefix_candidates) > 1:
            ambiguous.update(prefix_candidates)

        res = EntityResolution(
            entity_id=cleaned,
            canonical_name=cleaned,
            entity_type="Unknown",
            is_new=True,
            ambiguous_candidates=tuple(sorted(ambiguous)),
        )
        self._cache[cleaned] = res
        return res

    def register_alias(
        self,
        canonical_entity: str,
        alias: str,
        entity_type: str = "Unknown",
        *,
        force: bool = False,
    ) -> None:
        """Register a canonical entity or bind a new alias to it at runtime."""
        canon = canonical_entity.strip()
        al = alias.strip()
        # Detect collisions against other canonical entities before mutating state
        forms_to_bind = [f for f in (canon, al) if f]
        conflicting_norms: list[tuple[str, tuple[str, ...]]] = []
        for form in forms_to_bind:
            norm = _normalize_entity_token(form)
            if not norm:
                continue
            if norm in self._collisions:
                others = tuple(c for c in self._collisions[norm] if c != canon)
                if others:
                    conflicting_norms.append((norm, others))
            elif norm in self._lookup and self._lookup[norm] != canon:
                conflicting_norms.append((norm, (self._lookup[norm],)))

        if conflicting_norms and not force:
            norm, others = conflicting_norms[0]
            raise ValueError(
                f"Alias {al!r} (normalized {norm!r}) collides with existing entity "
                f"{others!r}; pass force=True to reassign"
            )

        # If force=True, cleanly detach reassigned alias from previous owner(s)
        if conflicting_norms and force:
            for norm, others in conflicting_norms:
                for prev_ent in others:
                    if prev_ent in self._forms:
                        self._forms[prev_ent] = [
                            entry for entry in self._forms[prev_ent] if entry[0] != norm
                        ]
                    if prev_ent in self._raw_aliases:
                        self._raw_aliases[prev_ent] = [
                            raw_a for raw_a in self._raw_aliases[prev_ent]
                            if _normalize_entity_token(raw_a) != norm
                        ]
                self._collisions.pop(norm, None)
                self._lookup.pop(norm, None)

        if canon not in self._entities:
            self._entities[canon] = {"type": entity_type}
            self._forms[canon] = []
            self._raw_aliases[canon] = []
        elif entity_type != "Unknown":
            self._entities[canon]["type"] = entity_type
        if al and al != canon and al not in self._raw_aliases.setdefault(canon, []):
            self._raw_aliases[canon].append(al)

        for form in forms_to_bind:
            norm = _normalize_entity_token(form)
            if not norm:
                continue
            entry = (norm, _sorted_tokens(form))
            if entry not in self._forms[canon]:
                self._forms[canon].append(entry)
            self._collisions.pop(norm, None)
            self._lookup[norm] = canon
        self._cache.clear()
