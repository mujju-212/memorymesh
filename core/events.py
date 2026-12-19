"""Event and derived-state data models for MemoryMesh (PRD §4-5)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def ensure_utc(dt: datetime | str) -> datetime:
    """Parse or normalize a datetime to timezone-aware UTC."""
    if isinstance(dt, str):
        raw = dt.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_utc(dt: datetime | str) -> str:
    """Format a datetime deterministically in UTC ISO-8601 with fixed 6-digit microseconds.

    Always emitting microseconds keeps lexicographic string comparison consistent
    in SQLite ('.' < 'Z' would otherwise misorder e.g. "...00Z" vs "...00.000000Z").
    """
    norm = ensure_utc(dt)
    return norm.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"


class EventKind(str, Enum):
    EPISODE = "EPISODE"
    CLAIM = "CLAIM"
    RESOLUTION = "RESOLUTION"
    RETRACTION = "RETRACTION"
    TOMBSTONE = "TOMBSTONE"
    VERDICT = "VERDICT"


class SourceClass(str, Enum):
    SYSTEM_OF_RECORD = "SYSTEM_OF_RECORD"
    VERIFIED_TOOL = "VERIFIED_TOOL"
    AUTHORITATIVE_USER = "AUTHORITATIVE_USER"
    DOCUMENT = "DOCUMENT"
    UNVERIFIED_CHAT = "UNVERIFIED_CHAT"
    AGENT_INFERRED = "AGENT_INFERRED"
    EXTERNAL_UNTRUSTED = "EXTERNAL_UNTRUSTED"


class Role(str, Enum):
    TOOL_OUTPUT = "TOOL_OUTPUT"
    USER = "USER"
    ASSISTANT = "ASSISTANT"
    DOCUMENT = "DOCUMENT"
    WEB = "WEB"


class EventType(str, Enum):
    STATE = "STATE"
    UPDATE = "UPDATE"
    CORRECTION = "CORRECTION"


class ExtractionLabel(str, Enum):
    EXTRACTED = "EXTRACTED"
    INFERRED_STRONG = "INFERRED_STRONG"
    INFERRED_WEAK = "INFERRED_WEAK"
    AMBIGUOUS = "AMBIGUOUS"


EXTRACTION_SCORES: dict[ExtractionLabel, float] = {
    ExtractionLabel.EXTRACTED: 1.0,
    ExtractionLabel.INFERRED_STRONG: 0.85,
    ExtractionLabel.INFERRED_WEAK: 0.65,
    ExtractionLabel.AMBIGUOUS: 0.0,
}


class EvidenceBasis(str, Enum):
    OBSERVED = "OBSERVED"
    USER_STATED = "USER_STATED"
    INFERRED = "INFERRED"
    FROM_MEMORY_RECALL = "FROM_MEMORY_RECALL"


class FactStatus(str, Enum):
    ACTIVE = "ACTIVE"
    HISTORICAL = "HISTORICAL"
    RETRACTED = "RETRACTED"
    DISPUTED = "DISPUTED"
    REJECTED = "REJECTED"
    QUARANTINED = "QUARANTINED"
    SUSPECT = "SUSPECT"
    INVALIDATED_BY_CASCADE = "INVALIDATED_BY_CASCADE"


class Condition(BaseModel):
    """Condition-based dependency on a premise timeline (PRD §8.1)."""

    entity: str
    predicate: str
    context: dict[str, str] = Field(default_factory=dict)
    op: Literal["eq", "ne", "lt", "le", "gt", "ge", "in", "==", "!=", "<", "<=", ">", ">="] = "<="
    value: Any

    @field_validator("context", mode="before")
    @classmethod
    def _clean_context(cls, v: Any) -> dict[str, str]:
        if not v:
            return {}
        return {str(k).strip().lower(): str(val).strip() for k, val in v.items() if val is not None}


class EpisodePayload(BaseModel):
    episode_id: str = ""
    raw_text: str | None = None
    content_sha256: str | None = None
    agent_id: str
    source_id: str
    source_class: SourceClass
    role: Role = Role.DOCUMENT
    occurred_at: datetime
    session_id: str | None = None

    @field_validator("occurred_at", mode="before")
    @classmethod
    def _norm_occurred(cls, v: Any) -> datetime:
        return ensure_utc(v)

    @model_validator(mode="after")
    def _require_text_or_hash(self) -> "EpisodePayload":
        if self.raw_text is None and not self.content_sha256:
            raise ValueError("EpisodePayload requires either raw_text or content_sha256")
        return self


class ClaimPayload(BaseModel):
    claim_id: str = ""
    episode_id: str
    subject: str
    predicate: str
    value: str | None = None
    value_sha256: str | None = None
    polarity: bool = True
    context: dict[str, str] = Field(default_factory=dict)
    context_sha256: str | None = None
    event_type: EventType = EventType.STATE
    valid_from: datetime
    valid_from_explicit: bool = True
    valid_to: datetime | None = None
    extraction_label: ExtractionLabel = ExtractionLabel.EXTRACTED
    evidence_basis: EvidenceBasis = EvidenceBasis.OBSERVED
    quote: str | None = None
    quote_sha256: str | None = None
    depends_on: list[Condition] = Field(default_factory=list)
    recorded_at: datetime | None = None
    extractor_version: str = "manual-v1"
    source_id: str | None = None
    source_class: SourceClass | None = None
    agent_id: str | None = None

    @model_validator(mode="after")
    def _require_quote_or_hash(self) -> "ClaimPayload":
        if self.quote is None and not self.quote_sha256:
            raise ValueError("ClaimPayload requires either quote or quote_sha256")
        if self.value is None and not self.value_sha256:
            raise ValueError("ClaimPayload requires either value or value_sha256")
        return self

    @field_validator("context", mode="before")
    @classmethod
    def _clean_context(cls, v: Any) -> dict[str, str]:
        if not v:
            return {}
        return {str(k).strip().lower(): str(val).strip() for k, val in v.items() if val is not None}

    @field_validator("valid_from", mode="before")
    @classmethod
    def _norm_vf(cls, v: Any) -> datetime:
        return ensure_utc(v)

    @field_validator("valid_to", mode="before")
    @classmethod
    def _norm_vt(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return ensure_utc(v)

    @field_validator("recorded_at", mode="before")
    @classmethod
    def _norm_rec(cls, v: Any) -> datetime | None:
        if v is None:
            return None
        return ensure_utc(v)


class ResolutionPayload(BaseModel):
    resolution_id: str = ""
    winner_claim_id: str
    loser_claim_ids: list[str]
    reason: str
    resolver: str
    resolved_at: datetime

    @field_validator("resolved_at", mode="before")
    @classmethod
    def _norm_res(cls, v: Any) -> datetime:
        return ensure_utc(v)


class RetractionPayload(BaseModel):
    retraction_id: str = ""
    target_kind: Literal["EPISODE", "CLAIM", "AGENT"]
    target_id: str
    reason: str
    retracted_by: str
    retracted_at: datetime

    @field_validator("retracted_at", mode="before")
    @classmethod
    def _norm_ret(cls, v: Any) -> datetime:
        return ensure_utc(v)


class TombstonePayload(BaseModel):
    tombstone_id: str = ""
    episode_id: str
    reason: str
    redacted_by: str
    redacted_at: datetime

    @field_validator("redacted_at", mode="before")
    @classmethod
    def _norm_tomb(cls, v: Any) -> datetime:
        return ensure_utc(v)


class VerdictPayload(BaseModel):
    verdict_id: str = ""
    new_claim_id: str
    candidate_claim_id: str
    relation: Literal["EQUIVALENT", "REFINEMENT", "EXCLUSIVE", "INDEPENDENT"]
    model: str
    prompt_version: str
    rationale: str = ""


class EventEnvelope(BaseModel):
    event_id: str
    kind: EventKind
    payload: dict[str, Any]
    agent_id: str
    recorded_at: datetime
    seq: int | None = None
    origin: str = "local"

    @field_validator("recorded_at", mode="before")
    @classmethod
    def _norm_rec(cls, v: Any) -> datetime:
        return ensure_utc(v)
