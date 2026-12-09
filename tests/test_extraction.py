"""Extraction: rule-based offline, LLM default (mocked), fallback paths."""

from __future__ import annotations

import json
import os

import pytest

from memorymesh.capture.extractor import (
    extract_claims,
    extractor_mode,
    resolve_default_llm_fn,
)
from memorymesh.core.events import Role


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ["MEMORYMESH_LLM_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
              "MEMORYMESH_EXTRACTOR", "MEMORYMESH_LLM_BASE_URL"]:
        monkeypatch.delenv(k, raising=False)


def test_offline_rules_extract_templated():
    claims = extract_claims("Server A runs Python 3.10 in prod.",
                            "2026-01-01T00:00:00Z", role=Role.USER)
    assert len(claims) == 1
    assert claims[0]["value"] == "3.10"


def test_mock_llm_extracts_general_text():
    def mock_llm(prompt):
        return json.dumps([{
            "subject": "CampusConnect", "predicate": "framework", "value": "FastAPI",
            "context": {}, "event_type": "STATE", "time_phrase": None,
            "extraction_label": "EXTRACTED",
            "quote": "Our CampusConnect app uses FastAPI for the backend",
            "assertion": True,
        }])

    claims = extract_claims(
        "Our CampusConnect app uses FastAPI for the backend and PostgreSQL for the database.",
        "2026-01-01T00:00:00Z", role=Role.USER, llm_fn=mock_llm)
    assert len(claims) == 1
    assert claims[0]["value"] == "FastAPI"
    assert claims[0]["extractor_version"] == "llm-v1"


def test_llm_exception_falls_back_to_rules():
    def failing(prompt):
        raise RuntimeError("network down")

    claims = extract_claims("Server A runs Python 3.10 in prod.",
                            "2026-01-01T00:00:00Z", role=Role.USER, llm_fn=failing)
    assert len(claims) == 1
    assert claims[0]["value"] == "3.10"


def test_llm_garbage_falls_back_to_rules():
    claims = extract_claims("Server A runs Python 3.10 in prod.",
                            "2026-01-01T00:00:00Z", role=Role.USER,
                            llm_fn=lambda p: "not json {{{")
    assert len(claims) == 1


def test_llm_valid_empty_respected():
    claims = extract_claims("What Python version does Server A run?",
                            "2026-01-01T00:00:00Z", role=Role.USER,
                            llm_fn=lambda p: "[]")
    assert claims == []


def test_auto_resolves_configured_llm(monkeypatch):
    import memorymesh.llm as llm_mod

    monkeypatch.setenv("MEMORYMESH_LLM_API_KEY", "test-key")
    monkeypatch.setenv("MEMORYMESH_LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setattr(llm_mod, "chat_completion", lambda messages, **kw: json.dumps([{
        "subject": "Rahul", "predicate": "prefers", "value": "dark mode",
        "context": {}, "event_type": "STATE", "time_phrase": None,
        "extraction_label": "EXTRACTED", "quote": "Rahul prefers dark mode",
        "assertion": True,
    }]))
    assert resolve_default_llm_fn() is not None
    claims = extract_claims("Rahul prefers dark mode and works at Acme Corp.",
                            "2026-01-01T00:00:00Z", role=Role.USER)
    assert len(claims) == 1
    assert claims[0]["value"] == "dark mode"


def test_rules_mode_forces_offline(monkeypatch):
    monkeypatch.setenv("MEMORYMESH_EXTRACTOR", "rules")
    monkeypatch.setenv("MEMORYMESH_LLM_API_KEY", "test-key")
    assert extractor_mode() == "rules"
    assert resolve_default_llm_fn() is None


def test_no_keys_means_rules():
    assert extractor_mode() == "auto"
    assert resolve_default_llm_fn() is None
