"""Smoke checks for external-benchmark metric and data adapters."""

from __future__ import annotations

import json

from memorymesh.eval.industry_benchmark import (
    _flatten_longmemeval_sessions,
    exact_match,
    rank_transcript_turns,
    run_longmemeval,
    token_f1,
)


def test_token_f1_handles_numeric_and_null_answers():
    assert token_f1("She ran 5 kilometers", 5) > 0
    assert token_f1("anything", None) == 0
    assert exact_match("The FastAPI!", "fastapi") == 1


def test_rank_transcript_turns_prefers_relevant_evidence():
    turns = [
        {"text": "Caroline joined the LGBTQ support group on 7 May 2023."},
        {"text": "Melanie likes gardening and baking."},
    ]
    ranked = rank_transcript_turns("When did Caroline go to the LGBTQ support group?", turns)
    assert "7 May 2023" in ranked[0]


def test_longmemeval_adapter_and_run(tmp_path):
    data = [{
        "question_id": "q1",
        "question_type": "single-session-user",
        "question": "What day did Caroline join the support group?",
        "answer": "7 May 2023",
        "haystack_sessions": [[
            {"role": "user", "content": "Caroline joined the support group on 7 May 2023."},
            {"role": "assistant", "content": "That sounds meaningful."},
        ]],
    }]
    turns = _flatten_longmemeval_sessions(data[0])
    assert len(turns) == 2
    path = tmp_path / "lme.json"
    path.write_text(json.dumps(data))
    result = run_longmemeval(path, use_llm=False)
    assert result["benchmark"] == "LongMemEval"
    assert result["n_questions"] == 1
    assert result["f1"] > 0
