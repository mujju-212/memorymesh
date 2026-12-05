"""Trust calculation, agent ceiling enforcement, quarantine, and confidence math (PRD §6)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from memorymesh.core.config_loader import PolicyConfig
from memorymesh.core.events import EXTRACTION_SCORES, ExtractionLabel, Role, SourceClass


@dataclass(frozen=True)
class TrustResult:
    trust: float
    quarantined: bool
    quarantine_reason: str | None = None


class TrustEngine:
    """Computes effective trust and heuristic ordinal confidence."""

    def __init__(self, cfg: PolicyConfig) -> None:
        self.cfg = cfg
        self._class_cfg = cfg.trust.get("source_classes", {})
        self._sources_cfg = cfg.sources.get("sources", {})
        self._failed_sources = set(cfg.sources.get("failed_sources", []) or [])
        self._agents_cfg = cfg.agents.get("agents", {})

    def effective_trust(
        self,
        source_id: str,
        source_class: SourceClass,
        agent_id: str,
        role: Role | None = None,
    ) -> TrustResult:
        """Compute min(class_trust, source_override, agent_ceiling) and quarantine state."""
        sc_key = source_class.value
        sc_entry = self._class_cfg.get(sc_key, {"trust": 0.30, "quarantined": False})
        class_trust = float(sc_entry.get("trust", 0.30))
        quarantined = bool(sc_entry.get("quarantined", False))
        q_reason: str | None = "source_class_quarantined" if quarantined else None

        if role == Role.WEB:
            quarantined = True
            q_reason = q_reason or "web_role_quarantined"

        if source_id in self._failed_sources:
            quarantined = True
            q_reason = "failed_source"

        # Per-source trust override (optional cap)
        src_entry = self._sources_cfg.get(source_id, {}) or {}
        if "source_class" in src_entry and src_entry["source_class"] in self._class_cfg:
            src_class_trust = float(self._class_cfg[src_entry["source_class"]].get("trust", class_trust))
            class_trust = min(class_trust, src_class_trust)
        source_override = float(src_entry["trust"]) if "trust" in src_entry else class_trust

        # Agent trust ceiling (PRD §6.1: unknown agents capped at 0.80 so they cannot spoof SoR)
        agent_entry = self._agents_cfg.get(agent_id)
        if agent_entry is not None:
            agent_ceiling = float(agent_entry.get("max_trust", 0.80))
        else:
            agent_ceiling = 0.80

        eff = round(min(class_trust, source_override, agent_ceiling), 6)
        return TrustResult(trust=eff, quarantined=quarantined, quarantine_reason=q_reason)

    def can_resolve(self, agent_id: str) -> bool:
        entry = self._agents_cfg.get(agent_id, {}) or {}
        return bool(entry.get("can_resolve", False))

    def is_source_class_allowed(self, agent_id: str, source_class: SourceClass) -> bool:
        entry = self._agents_cfg.get(agent_id)
        if entry is None:
            return source_class != SourceClass.SYSTEM_OF_RECORD
        allowed = entry.get("allowed_source_classes", [])
        return not allowed or source_class.value in allowed


def compute_confidence(
    trust: float,
    extraction_label: ExtractionLabel,
    independent_corroborations: int = 0,
    unresolved_contradictions: int = 0,
    premise_confidences: list[float] | None = None,
) -> float:
    """Heuristic ordinal confidence score (PRD §6.3)."""
    extraction_score = EXTRACTION_SCORES[extraction_label]
    base = 0.6 * trust + 0.4 * extraction_score
    corr_bonus = 0.05 * min(max(independent_corroborations, 0), 4)
    contra_penalty = 0.15 * max(unresolved_contradictions, 0)
    local = max(0.0, min(1.0, base + corr_bonus - contra_penalty))
    if premise_confidences:
        return round(max(0.0, min(1.0, min([local, *premise_confidences]))), 6)
    return round(local, 6)


def apply_temporal_decay(
    confidence: float,
    recorded_at: datetime,
    reference_time: datetime,
    half_life_days: float | None,
) -> tuple[float, float]:
    """Return (decayed_confidence, age_days) using exponential half-life decay."""
    age_days = max(0.0, (reference_time - recorded_at).total_seconds() / 86400.0)
    if half_life_days is None or half_life_days <= 0 or age_days <= 0.0:
        return round(confidence, 6), round(age_days, 2)
    decayed = confidence * (0.5 ** (age_days / half_life_days))
    return round(max(0.0, min(1.0, decayed)), 6), round(age_days, 2)
