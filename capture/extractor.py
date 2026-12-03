"""Pluggable LLM/offline extractor and transcript ingestion pipeline (PRD §9.4)."""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field

from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.capture.scrub import scrub_secrets
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EvidenceBasis, ExtractionLabel, Role, SourceClass, ensure_utc


class LLMExtractedClaim(BaseModel):
    subject: str
    predicate: str
    value: str
    context: dict[str, str] = Field(default_factory=dict)
    event_type: str = "STATE"
    time_phrase: str | None = None
    extraction_label: str = "INFERRED_STRONG"
    quote: str
    assertion: bool = True


def _ws_norm(s: str) -> str:
    return " ".join(s.split())


def extract_claims(
    text: str,
    occurred_at: datetime | str,
    role: Role = Role.DOCUMENT,
    llm_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Extract claims via optional LLM JSON extractor (T=0) or offline rule extractor."""
    if role == Role.ASSISTANT:
        return []

    occ = ensure_utc(occurred_at)
    if llm_fn is None:
        return extract_claims_rule_based(text, occ, role=role)

    prompt = (
        "Extract ONLY explicit factual assertions as JSON list of objects with keys: "
        "subject, predicate, value, context, event_type, time_phrase, extraction_label, quote, assertion. "
        "Set assertion=false for questions or hypotheticals. Use verbatim quote from text.\n\nText:\n"
        + text
    )
    raw_resp = llm_fn(prompt)
    # Strip markdown code fences (```json ... ```) before parsing
    stripped = re.sub(r"```(?:json)?\s*([\s\S]*?)```", r"\1", raw_resp).strip()
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        parsed = parsed.get("claims", []) if isinstance(parsed, dict) else []

    cleaned: list[dict[str, Any]] = []
    norm_source = _ws_norm(text)
    for item in parsed:
        obj = LLMExtractedClaim.model_validate(item)
        if not obj.assertion:
            continue
        if _ws_norm(obj.quote) not in norm_source:
            continue
        cleaned.append(
            {
                "subject": obj.subject,
                "predicate": obj.predicate,
                "value": obj.value,
                "context": obj.context,
                "event_type": obj.event_type,
                "valid_from": occ.isoformat(),
                "valid_from_explicit": bool(obj.time_phrase),
                "valid_to": None,
                "extraction_label": obj.extraction_label
                if obj.extraction_label in ExtractionLabel.__members__
                else ExtractionLabel.INFERRED_WEAK.value,
                "quote": obj.quote,
                "assertion": True,
                "extractor_version": "llm-v1",
            }
        )
    return cleaned


def ingest_transcript(
    mm: MemoryMesh,
    transcript_path: str | Path,
    agent_id: str = "claude-code@laptop",
    llm_fn: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Parse JSONL/JSON transcript, scrub secrets, skip assistant turns, and ingest claims."""
    p = Path(transcript_path)
    raw = p.read_text(encoding="utf-8")
    messages: list[dict[str, Any]] = []
    if p.suffix.lower() == ".jsonl":
        for line in raw.splitlines():
            if line.strip():
                messages.append(json.loads(line))
    else:
        data = json.loads(raw)
        messages = data if isinstance(data, list) else data.get("messages", [])

    ingested_claims: list[dict[str, Any]] = []
    skipped_assistant = 0
    for msg in messages:
        role_str = str(msg.get("role", "DOCUMENT")).upper()
        if role_str == "ASSISTANT":
            skipped_assistant += 1
            continue
        role = Role(role_str) if role_str in Role.__members__ else Role.DOCUMENT
        src_id = str(msg.get("source_id", "transcript"))
        src_cls_str = str(
            msg.get(
                "source_class",
                "EXTERNAL_UNTRUSTED" if role == Role.WEB else "AUTHORITATIVE_USER",
            )
        )
        src_cls = SourceClass(src_cls_str)
        occ = msg.get("occurred_at") or msg.get("timestamp") or "2026-01-01T00:00:00Z"
        clean_text = scrub_secrets(str(msg.get("text") or msg.get("content") or ""))

        ep_id = mm.add_episode(
            raw_text=clean_text,
            source_id=src_id,
            source_class=src_cls,
            agent_id=agent_id,
            role=role,
            occurred_at=occ,
        )
        claims = extract_claims(clean_text, occ, role=role, llm_fn=llm_fn)
        for c in claims:
            res = mm.remember(
                subject=c["subject"],
                predicate=c["predicate"],
                value=c["value"],
                quote=c["quote"],
                source_id=src_id,
                source_class=src_cls,
                agent_id=agent_id,
                role=role,
                context=c["context"],
                valid_from=c["valid_from"],
                valid_from_explicit=c["valid_from_explicit"],
                valid_to=c["valid_to"],
                event_type=c["event_type"],
                extraction_label=c["extraction_label"],
                evidence_basis=EvidenceBasis.OBSERVED if role == Role.TOOL_OUTPUT else EvidenceBasis.USER_STATED,
                episode_id=ep_id,
                extractor_version=c["extractor_version"],
                auto_replay=False,
            )
            ingested_claims.append(res)
    mm.replay()
    return {
        "episodes_processed": len(messages) - skipped_assistant,
        "skipped_assistant": skipped_assistant,
        "claims_ingested": len(ingested_claims),
        "results": ingested_claims,
    }
