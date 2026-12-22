"""Real-world style scenario transcripts for live MemoryMesh runs.

Each scenario is a list of transcript messages (role/text/occurred_at) plus the
recall queries we expect to answer correctly afterwards. These are NOT the
scripted unit fixtures — they are realistic messy work logs (deploys, incidents,
runbooks, on-call) ingested through the real capture pipeline.
"""

from __future__ import annotations


SCENARIOS: list[dict] = [
    {
        "name": "site_build_and_deploy",
        "messages": [
            {"role": "USER", "text": "We're building the marketing site on Next.js 15 with the app router.", "occurred_at": "2026-11-02T09:00:00Z"},
            {"role": "TOOL_OUTPUT", "text": "next --version -> 15.1.3. Node version on the build box is 22.11.0.", "occurred_at": "2026-11-02T09:05:00Z"},
            {"role": "USER", "text": "Deploy target is Vercel project 'marketing-site-prod', region iad1. Domain is www.example.com.", "occurred_at": "2026-11-02T09:20:00Z"},
            {"role": "ASSISTANT", "text": "I will set up the deployment...", "occurred_at": "2026-11-02T09:21:00Z"},
            {"role": "TOOL_OUTPUT", "text": "vercel deploy --prod succeeded. Build took 42s. Preview URL aliased to www.example.com.", "occurred_at": "2026-11-03T14:00:00Z"},
            {"role": "USER", "text": "On 2026-11-20 we switched the site from Next.js 15.1 to Next.js 15.2 after the image optimization fix.", "occurred_at": "2026-11-20T10:00:00Z"},
            {"role": "USER", "text": "Question: could we use Next 16 someday? Not decided yet.", "occurred_at": "2026-11-21T10:00:00Z"},
            {"role": "USER", "text": "The marketing site no longer uses the app router in staging; we are testing the pages router there.", "occurred_at": "2026-11-25T10:00:00Z"},
        ],
        "queries": [
            {"subject": "marketing site", "predicate": "framework", "expect_any": ["Next.js 15"]},
            {"subject": "marketing site", "predicate": "node_version", "expect_any": ["22.11.0"]},
            {"subject": "marketing site", "predicate": "deploy_target", "expect_any": ["Vercel"]},
        ],
    },
    {
        "name": "db_incident_and_runbook",
        "messages": [
            {"role": "TOOL_OUTPUT", "text": "db-1 (Postgres 16.2) primary in eu-west-1. Replica db-2 lagged 40s at 2026-12-01 03:00 UTC.", "occurred_at": "2026-12-01T03:10:00Z"},
            {"role": "USER", "text": "Incident INC-4821: db-1 connection pool exhausted at 2026-12-01 03:05 UTC. On-call was eng-alice.", "occurred_at": "2026-12-01T03:30:00Z"},
            {"role": "USER", "text": "Mitigation on 2026-12-01: failover to db-2 at 03:20 UTC. db-1 was restored and reattached as replica at 05:00 UTC.", "occurred_at": "2026-12-01T05:30:00Z"},
            {"role": "USER", "text": "Runbook: if db-1 pool is exhausted again, run 'pg_terminate_backend' on idle connections older than 5m.", "occurred_at": "2026-12-02T09:00:00Z"},
            {"role": "ASSISTANT", "text": "Noted, I'll remember that...", "occurred_at": "2026-12-02T09:01:00Z"},
        ],
        "queries": [
            {"subject": "db-1", "predicate": "database", "expect_any": ["Postgres 16.2"]},
            {"subject": "db-1", "predicate": "on_call", "expect_any": ["eng-alice"]},
        ],
    },
    {
        "name": "config_migration",
        "messages": [
            {"role": "USER", "text": "api-gateway rate limit is 1000 req/min in prod.", "occurred_at": "2026-10-01T00:00:00Z"},
            {"role": "USER", "text": "On 2026-11-15 we raised the api-gateway prod rate limit to 2500 req/min.", "occurred_at": "2026-11-15T00:00:00Z"},
            {"role": "TOOL_OUTPUT", "text": "staging rate limit for api-gateway is 500 req/min (unchanged).", "occurred_at": "2026-11-15T00:05:00Z"},
            {"role": "USER", "text": "Someone in slack said the limit is 5000 but that was never confirmed.", "occurred_at": "2026-11-16T00:00:00Z"},
        ],
        "queries": [
            {"subject": "api-gateway", "predicate": "rate_limit", "context": {"env": "prod"}, "expect_any": ["2500", "2500 req/min"]},
            {"subject": "api-gateway", "predicate": "rate_limit", "context": {"env": "staging"}, "expect_any": ["500", "500 req/min"]},
        ],
    },
]
