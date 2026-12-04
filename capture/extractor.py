"""Pluggable LLM/offline extractor and transcript ingestion pipeline (PRD §9.4)."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, Field

from memorymesh.capture.rule_extractor import _resolve_time_phrase, extract_claims_rule_based
from memorymesh.capture.scrub import scrub_secrets
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import (
    EventType,
    EvidenceBasis,
    ExtractionLabel,
    Role,
    SourceClass,
    ensure_utc,
    iso_utc,
)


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


def _extract_message_text(msg: dict[str, Any]) -> str:
    raw_content = msg.get("text")
    if raw_content is None:
        raw_content = msg.get("content")
    if isinstance(raw_content, list):
        parts: list[str] = []
        for block in raw_content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(parts)
    if raw_content is None:
        return ""
    return str(raw_content)


def extract_claims(
    text: str,
    occurred_at: datetime | str,
    role: Role = Role.DOCUMENT,
    llm_fn: Callable[[str], str] | None = None,
) -> list[dict[str, Any]]:
    """Extract claims via optional LLM JSON extractor (T=0) or offline rule extractor."""
    if role == Role.ASSISTANT:
        return []

    try:
        occ = ensure_utc(occurred_at)
    except (ValueError, TypeError):
        occ = datetime.now(timezone.utc)

    if llm_fn is None:
        return extract_claims_rule_based(text, occ, role=role)

    prompt = (
        "Extract ONLY explicit factual assertions as JSON list of objects with keys: "
        "subject, predicate, value, context, event_type, time_phrase, extraction_label, quote, assertion. "
        "Set assertion=false for questions or hypotheticals. Use verbatim quote from text.\n\nText:\n"
        + text
    )
    raw_resp = llm_fn(prompt)
    # Extract JSON from markdown code fences even when prose surrounds the fence
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw_resp)
    stripped = m.group(1).strip() if m else raw_resp.strip()
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        parsed = parsed.get("claims", []) if isinstance(parsed, dict) else []
    if not isinstance(parsed, list):
        return []

    cleaned: list[dict[str, Any]] = []
    norm_source = _ws_norm(text)
    for item in parsed:
        try:
            obj = LLMExtractedClaim.model_validate(item)
        except Exception:
            continue
        if not obj.assertion:
            continue
        if _ws_norm(obj.quote) not in norm_source:
            continue

        ev_type = obj.event_type if obj.event_type in EventType.__members__ else EventType.STATE.value
        vf, vf_explicit, vt = occ, False, None
        if obj.time_phrase:
            try:
                vf, vf_explicit, vt = _resolve_time_phrase(obj.time_phrase, occ)
                if not vf_explicit:
                    tp = obj.time_phrase.strip()
                    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", tp):
                        vf = ensure_utc(f"{tp}T00:00:00Z")
                        vf_explicit = True
                    elif re.fullmatch(r"Q([1-4])\s+(\d{4})", tp, re.I):
                        vf, vf_explicit, vt = _resolve_time_phrase(f"in {tp}", occ)
                    else:
                        vf = ensure_utc(tp)
                        vf_explicit = True
            except (ValueError, TypeError, OverflowError):
                vf, vf_explicit, vt = occ, False, None

        cleaned.append(
            {
                "subject": obj.subject,
                "predicate": obj.predicate,
                "value": obj.value,
                "context": obj.context,
                "event_type": ev_type,
                "valid_from": iso_utc(vf),
                "valid_from_explicit": vf_explicit,
                "valid_to": iso_utc(vt) if vt else None,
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
    rejected_msgs: list[dict[str, Any]] = []

    if p.suffix.lower() == ".jsonl":
        for line_no, line in enumerate(raw.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                parsed_line = json.loads(line)
            except json.JSONDecodeError as exc:
                rejected_msgs.append({"line": line_no, "error": "malformed_json", "detail": str(exc)})
                continue
            if not isinstance(parsed_line, dict):
                rejected_msgs.append({"line": line_no, "error": "malformed_message", "detail": "expected JSON object"})
                continue
            messages.append(parsed_line)
    else:
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            return {
                "episodes_processed": 0,
                "skipped_assistant": 0,
                "claims_ingested": 0,
                "results": [],
                "rejected": [{"error": "malformed_json", "detail": str(exc)}],
            }
        raw_msgs = data if isinstance(data, list) else (data.get("messages", []) if isinstance(data, dict) else [])
        if not isinstance(raw_msgs, list):
            raw_msgs = []
        for idx, item in enumerate(raw_msgs):
            if not isinstance(item, dict):
                rejected_msgs.append({"index": idx, "error": "malformed_message", "detail": "expected JSON object"})
                continue
            messages.append(item)

    rejected_count = sum(
        1
        for f in mm.store.list_facts(statuses=["REJECTED"])
        if (ep := mm.store.get_event(f["episode_id"])) is not None and ep.agent_id == agent_id
    )

    ingested_claims: list[dict[str, Any]] = []
    skipped_assistant = 0
    episodes_processed = 0

    for msg in messages:
        role_str = str(msg.get("role", "DOCUMENT")).upper()
        if role_str == "ASSISTANT":
            skipped_assistant += 1
            continue

        clean_text = scrub_secrets(_extract_message_text(msg))
        if not clean_text.strip():
            continue

        role = Role(role_str) if role_str in Role.__members__ else Role.DOCUMENT
        src_id = str(msg.get("source_id", "transcript"))
        src_cls_str = str(
            msg.get(
                "source_class",
                "EXTERNAL_UNTRUSTED" if role == Role.WEB else "AUTHORITATIVE_USER",
            )
        )
        try:
            src_cls = SourceClass(src_cls_str)
        except ValueError:
            rejected_msgs.append({"error": "invalid_source_class", "source_class": src_cls_str})
            continue

        if not mm.trust_engine.is_source_class_allowed(agent_id, src_cls):
            rejected_msgs.append(
                {
                    "error": "source_class_not_allowed",
                    "agent_id": agent_id,
                    "source_class": src_cls.value,
                }
            )
            continue

        if rejected_count >= mm.cfg.max_rejected_per_agent:
            rejected_msgs.append(
                {
                    "error": "rate_limit_exceeded",
                    "agent_id": agent_id,
                    "rejected_count": rejected_count,
                }
            )
            continue

        episodes_processed += 1

        occ_raw = msg.get("occurred_at") or msg.get("timestamp") or "2026-01-01T00:00:00Z"
        try:
            ensure_utc(occ_raw)
            occ = occ_raw
        except (ValueError, TypeError):
            occ = "2026-01-01T00:00:00Z"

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

    if ingested_claims:
        mm.replay()
        for item in ingested_claims:
            cid = item["claim_id"]
            fact = mm.store.get_fact(cid)
            decisions = mm.store.list_decisions(claim_id=cid)
            item["fact_status"] = fact["status"] if fact else None
            item["decision"] = decisions[0] if decisions else None

    return {
        "episodes_processed": episodes_processed,
        "skipped_assistant": skipped_assistant,
        "claims_ingested": len(ingested_claims),
        "results": ingested_claims,
        "rejected": rejected_msgs,
    }
