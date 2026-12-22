# Real-World Scenario Run Report

LLM extraction: offline rule extractor

| Scenario | Episodes | Skipped (assistant) | Claims | Query hits |
|---|---|---|---|---|
| site_build_and_deploy | 7 | 1 | 3 | 3/3 |
| db_incident_and_runbook | 4 | 1 | 2 | 2/2 |
| config_migration | 4 | 0 | 3 | 2/2 |

**Overall query accuracy: 7/7**

## site_build_and_deploy
- `marketing site` / `framework` ctx=None -> got=['Next.js 15'] abstain=False hit=True
- `marketing site` / `node_version` ctx=None -> got=['22.11.0'] abstain=False hit=True
- `marketing site` / `deploy_target` ctx=None -> got=['Vercel'] abstain=False hit=True

## db_incident_and_runbook
- `db-1` / `database` ctx=None -> got=['Postgres 16.2'] abstain=False hit=True
- `db-1` / `on_call` ctx=None -> got=['eng-alice'] abstain=False hit=True

## config_migration
- `api-gateway` / `rate_limit` ctx={'env': 'prod'} -> got=['2500 req/min'] abstain=False hit=True
- `api-gateway` / `rate_limit` ctx={'env': 'staging'} -> got=['500 req/min'] abstain=False hit=True
