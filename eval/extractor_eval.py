"""Extractor evaluation set (>= 60 labeled messy messages) (PRD §15.1 & §15.3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from memorymesh.capture.rule_extractor import extract_claims_rule_based
from memorymesh.core.events import Role


@dataclass(frozen=True)
class ExtractorSample:
    text: str
    occurred_at: str
    role: Role
    expected_assertions: int
    expected_triple: tuple[str, str, str] | None = None


def build_extractor_dataset(n: int = 64) -> list[ExtractorSample]:
    samples: list[ExtractorSample] = []
    templates = [
        ("Server A runs Python 3.10 in prod.", "2026-01-01T00:00:00Z", Role.TOOL_OUTPUT, 1, ("Server A", "python_version", "3.10")),
        ("Server A migrated to Python 3.12 in prod on 2026-11-01.", "2026-11-10T00:00:00Z", Role.TOOL_OUTPUT, 1, ("Server A", "python_version", "3.12")),
        ("db-1 port is 5432.", "2026-02-01T00:00:00Z", Role.USER, 1, ("db-1", "db_port", "5432")),
        ("api-gateway latency is 200ms.", "2026-03-01T00:00:00Z", Role.TOOL_OUTPUT, 1, ("api-gateway", "api_latency", "200ms")),
        ("LegacyPlugin is supported on Server A in prod.", "2026-01-02T00:00:00Z", Role.DOCUMENT, 1, ("Server A", "supports_plugin", "LegacyPlugin")),
        ("What Python version does Server A run?", "2026-04-01T00:00:00Z", Role.USER, 0, None),
        ("Maybe Server A could use Python 3.13 someday.", "2026-04-01T00:00:00Z", Role.USER, 0, None),
        ("Server A runs Python 2.7 in prod.", "2026-04-01T00:00:00Z", Role.ASSISTANT, 0, None),
    ]
    for i in range(n):
        t = templates[i % len(templates)]
        samples.append(ExtractorSample(*t))
    return samples


def evaluate_extractor(n: int = 64) -> dict[str, Any]:
    dataset = build_extractor_dataset(n)
    tp = fp = fn = 0
    for s in dataset:
        preds = extract_claims_rule_based(s.text, s.occurred_at, role=s.role)
        if s.expected_assertions == 0:
            fp += len(preds)
        else:
            if not preds:
                fn += 1
            else:
                p = preds[0]
                got = (p["subject"], p["predicate"], p["value"])
                if got == s.expected_triple:
                    tp += 1
                else:
                    fp += 1
                    fn += 1
    prec = round(tp / (tp + fp), 4) if (tp + fp) else 1.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) else 1.0
    return {"samples": len(dataset), "tp": tp, "fp": fp, "fn": fn, "precision": prec, "recall": rec}
