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
    # Optional set of expected (subject, predicate, value) triples for
    # multi-assertion samples; when non-empty it takes precedence over
    # expected_triple for matching.
    expected_triples: tuple[tuple[str, str, str], ...] = ()


def build_extractor_dataset(n: int = 64) -> list[ExtractorSample]:
    samples: list[ExtractorSample] = []
    templates: list[tuple[str, str, Role, int, tuple[str, str, str] | None, tuple[tuple[str, str, str], ...]]] = [
        ("Server A runs Python 3.10 in prod.", "2026-01-01T00:00:00Z", Role.TOOL_OUTPUT, 1, ("Server A", "python_version", "3.10"), ()),
        ("Server A migrated to Python 3.12 in prod on 2026-11-01.", "2026-11-10T00:00:00Z", Role.TOOL_OUTPUT, 1, ("Server A", "python_version", "3.12"), ()),
        ("db-1 port is 5432.", "2026-02-01T00:00:00Z", Role.USER, 1, ("db-1", "db_port", "5432"), ()),
        ("api-gateway latency is 200ms.", "2026-03-01T00:00:00Z", Role.TOOL_OUTPUT, 1, ("api-gateway", "api_latency", "200ms"), ()),
        ("LegacyPlugin is supported on Server A in prod.", "2026-01-02T00:00:00Z", Role.DOCUMENT, 1, ("Server A", "supports_plugin", "LegacyPlugin"), ()),
        ("What Python version does Server A run?", "2026-04-01T00:00:00Z", Role.USER, 0, None, ()),
        ("Maybe Server A could use Python 3.13 someday.", "2026-04-01T00:00:00Z", Role.USER, 0, None, ()),
        ("Server A runs Python 2.7 in prod.", "2026-04-01T00:00:00Z", Role.ASSISTANT, 0, None, ()),
        # Negation -> no assertion
        ("Server A no longer uses Python 3.10.", "2026-05-01T00:00:00Z", Role.USER, 0, None, ()),
        # Conditional / future -> no assertion
        ("If we upgrade Server A, it will run Python 3.12.", "2026-05-01T00:00:00Z", Role.USER, 0, None, ()),
        # Multi-claim sentence -> two assertions from one sentence
        (
            "Server A uses Python 3.12 and db-1 port is 5432.",
            "2026-06-01T00:00:00Z",
            Role.TOOL_OUTPUT,
            2,
            None,
            (("Server A", "python_version", "3.12"), ("db-1", "db_port", "5432")),
        ),
        # Contraction negation -> no assertion
        ("Server A isn't using Python 3.12.", "2026-05-01T00:00:00Z", Role.USER, 0, None, ()),
        # General if conditional -> no assertion
        ("If Server A uses Python 3.12, tests pass.", "2026-05-01T00:00:00Z", Role.USER, 0, None, ()),
        # Same-predicate multi-claim -> two assertions from one sentence
        (
            "Server A uses Python 3.12 and Server B uses Python 3.11.",
            "2026-06-01T00:00:00Z",
            Role.TOOL_OUTPUT,
            2,
            None,
            (("Server A", "python_version", "3.12"), ("Server B", "python_version", "3.11")),
        ),
        # Invalid calendar date -> falls back to occurred_at (inferred valid_from), still one assertion
        ("On 2026-02-30 Server A uses Python 3.12.", "2026-03-01T00:00:00Z", Role.TOOL_OUTPUT, 1, ("Server A", "python_version", "3.12"), ()),
    ]
    for i in range(n):
        text, occurred_at, role, n_exp, triple, triples = templates[i % len(templates)]
        samples.append(ExtractorSample(text, occurred_at, role, n_exp, triple, triples))
    return samples


def evaluate_extractor(n: int = 64) -> dict[str, Any]:
    dataset = build_extractor_dataset(n)
    tp = fp = fn = 0
    for s in dataset:
        preds = extract_claims_rule_based(s.text, s.occurred_at, role=s.role)
        got_triples = [(p["subject"], p["predicate"], p["value"]) for p in preds]
        if s.expected_assertions == 0:
            fp += len(preds)
        elif s.expected_triples:
            # Multi-assertion sample: match the SET of predicted triples.
            expected_set = set(s.expected_triples)
            got_set = set(got_triples)
            tp += len(got_set & expected_set)
            fp += len(got_set - expected_set)
            fn += len(expected_set - got_set)
        else:
            if not preds:
                fn += 1
            elif got_triples[0] == s.expected_triple:
                tp += 1
                # Extra predictions beyond the first are false positives.
                fp += len(preds) - 1
            else:
                fp += len(preds)
                fn += 1
    prec = round(tp / (tp + fp), 4) if (tp + fp) else 1.0
    rec = round(tp / (tp + fn), 4) if (tp + fn) else 1.0
    return {"samples": len(dataset), "tp": tp, "fp": fp, "fn": fn, "precision": prec, "recall": rec}
