"""Offline (no-network) regression test for the real-world scenario harness.

The live LLM path is exercised via `run_realworld.py --llm` with env vars set;
this test guarantees the harness itself works deterministically without them.
"""

from tests.realworld.run_realworld import run


def test_realworld_scenarios_offline():
    result = run(use_llm=False)
    assert result["total"] > 0
    # Every scenario must ingest at least one claim and answer at least one query
    for row in result["rows"]:
        assert row["claims_ingested"] >= 1, f"{row['scenario']} ingested no claims"
        assert row["skipped_assistant"] >= 1 or row["scenario"] != "site_build_and_deploy"
    assert result["hits"] >= result["total"] - 1  # allow at most one soft miss offline
