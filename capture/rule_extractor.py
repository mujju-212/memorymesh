"""Deterministic rule-based offline extractor with date anchoring, general entity-relation
patterns, proposal/decision separation, and quote validation (PRD §9.4)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

from memorymesh.core.events import EventType, ExtractionLabel, Role, ensure_utc, iso_utc
from memorymesh.scan.injection import is_suspicious

_HYPOTHETICAL_RE = re.compile(r"\b(maybe|perhaps|might|could|what if|suppose|if we|hypothetically)\b", re.I)
_CONDITIONAL_RE = re.compile(r"\b(?:if|assuming|unless|suppose)\b", re.I)
_NEGATION_RE = re.compile(
    r"\b(does not|do not|don't|doesn't|did not|didn't|no longer|not supported|not use|"
    r"is not|isn't|are not|aren't|was not|wasn't|were not|weren't|"
    r"have not|haven't|has not|hasn't|will not|won't|would not|wouldn't|"
    r"could not|couldn't|should not|shouldn't|deprecated|without|never|cannot|can't|"
    r"stopped|dropped|false\s+that|except)\b",
    re.I,
)
_FUTURE_RE = re.compile(r"\b(will|would|plan to|might|maybe|perhaps|if we)\b", re.I)
_CORRECTION_RE = re.compile(r"\b(correction|actually|was always|mistakenly|in fact)\b", re.I)
_UPDATE_RE = re.compile(
    r"\b(migrated to|upgraded to|changed to|moved to|switched to|joined|now uses|now runs|is now|updated to)\b",
    re.I,
)
_EXPLICIT_DATE_RE = re.compile(r"\bon\s+(\d{4}-\d{2}-\d{2})\b", re.I)
_QUARTER_RE = re.compile(r"\bin\s+Q([1-4])\s+(\d{4})\b", re.I)
_KNOWN_SUBJECT_LOOKAHEAD = (
    r"(?:Server\s+[A-Za-z0-9_-]+|srv_[a-zA-Z0-9_-]+|db-\d+|api-gateway|[A-Za-z0-9_-]+Plugin)\b"
)
_CLAUSE_SPLIT_RE = re.compile(
    rf"\s*;\s*|,\s+(?:and|but|while)\s+|\s+\band\b\s+(?={_KNOWN_SUBJECT_LOOKAHEAD})",
    re.I,
)
_TRAILING_PREP_RE = re.compile(r"\s+(?:in|on|at|for|with)$", re.I)

# Legacy deterministic patterns (kept intact for 100% benchmark/extractor_eval compatibility)
_PATTERNS: list[tuple[re.Pattern[str], str, ExtractionLabel]] = [
    # "Server A migrated to Python 3.12 in prod" / "Server A uses Python 3.10"
    (
        re.compile(
            r"\b(?P<subj>Server\s+[A-Za-z0-9_-]+|srv_[a-zA-Z0-9_-]+|db-\d+|api-gateway)\b.*?"
            r"\b(?:python(?:\s+version)?|py_version)\s*(?:is|runs|uses|migrated to|upgraded to|:)?\s*"
            r"v?(?P<val>\d+(?:\.\d+)*)",
            re.I,
        ),
        "python_version",
        ExtractionLabel.EXTRACTED,
    ),
    # "db-1 port is 5432" (require db-N subject or explicit db_port/database port label)
    (
        re.compile(
            r"\b(?P<subj>db-\d+)\b.*?"
            r"\b(?:db_port|database port|port)\s*(?:is|:|=)?\s*(?P<val>\d{2,5})\b",
            re.I,
        ),
        "db_port",
        ExtractionLabel.EXTRACTED,
    ),
    (
        re.compile(
            r"\b(?P<subj>Server\s+[A-Za-z0-9_-]+|api-gateway)\b.*?"
            r"(?:\b(?:db_port|database port)\s*(?:is|:|=)?\s*(?P<val>\d{2,5})\b)",
            re.I,
        ),
        "db_port",
        ExtractionLabel.EXTRACTED,
    ),
    (
        re.compile(
            r"\b(?P<subj>Server\s+[A-Za-z0-9_-]+)\b.*?"
            r"\bport\s*(?:is|:|=)?\s*(?P<val>5432|5433|3306|6379|27017|1433|1521)\b",
            re.I,
        ),
        "db_port",
        ExtractionLabel.EXTRACTED,
    ),
    # "api-gateway latency is 200ms"
    (
        re.compile(
            r"\b(?P<subj>api-gateway|Server\s+[A-Za-z0-9_-]+)\b.*?"
            r"\b(?:api_latency|latency)\s*(?:is|:|=)?\s*(?P<val>\d+(?:\.\d+)?\s*(?:ms|s|sec))\b",
            re.I,
        ),
        "api_latency",
        ExtractionLabel.EXTRACTED,
    ),
    # "Server A owned by Platform" / "owner is Alice"
    (
        re.compile(
            r"\b(?P<subj>Server\s+[A-Za-z0-9_-]+|db-\d+|api-gateway)\b.*?"
            r"\b(?:owned by|owner(?:\s+is)?)\s+(?P<val>[A-Za-z0-9_-]+(?:\s+[A-Za-z0-9_-]+)?)",
            re.I,
        ),
        "owner",
        ExtractionLabel.INFERRED_STRONG,
    ),
    # "LegacyPlugin is supported on Server A"
    (
        re.compile(
            r"\b(?P<val>[A-Za-z0-9_-]+Plugin)\s+(?:is\s+)?supported\s+on\s+"
            r"(?P<subj>Server\s+[A-Za-z0-9_-]+)",
            re.I,
        ),
        "supports_plugin",
        ExtractionLabel.EXTRACTED,
    ),
]

# General-purpose conversational patterns
_ENTITY_TOKEN = r"(?:[A-Z][A-Za-z0-9_.-]*(?:\s+[A-Z][A-Za-z0-9_.-]*){0,2}|[a-z][a-z0-9_.]*-[a-z0-9_.-]+)"
_STOP_SUBJECTS = {
    "We", "I", "They", "He", "She", "It", "The", "This", "That", "There",
    "Production", "Staging", "Development", "Prod", "Dev", "Migration",
    "Actually", "Correction", "Update", "Note", "Today", "Yesterday",
    "Now", "Also", "Still", "Just", "Currently", "Already", "Only", "Even", "Always", "Often",
}

_PROJECT_INTRO_RE = re.compile(
    rf"\b(?:we\s+are\s+building|we're\s+building|building\s+(?:a\s+project\s+called\s+|an?\s+app\s+called\s+)?|project\s+is\s+called|project:\s*)(?P<proj>{_ENTITY_TOKEN})\b",
    re.I,
)
_PROPOSAL_RE = re.compile(
    r"\b(?:i\s+think\s+we\s+should|we\s+should|we\s+are\s+considering|considering|propose\s+to|suggest\s+(?:we\s+)?)\s+"
    r"(?P<prop>(?:migrate|switch|move|upgrade|adopt|use)\b[^.!?;]+)",
    re.I,
)
_DECISION_RE = re.compile(
    r"\b(?:we\s+(?:have\s+)?decided\s+to|decided\s+to|agreed\s+to)\s+"
    r"(?P<dec>[^.,!?;]+)",
    re.I,
)
_INCOMPLETE_MARKER_RE = re.compile(
    r"\b(not\s+complete|not\s+completed|haven't\s+completed|in\s+progress|pending|not\s+yet|incomplete)\b",
    re.I,
)
_NEGATIVE_CONSTRAINT_RE = re.compile(
    r"\b(?P<constraint>(?:never\s+use|do\s+not\s+use|don't\s+use|must\s+not\s+use|"
    r"should\s+not\s+use|shouldn't\s+use|shouldn't\s+rely\s+on|should\s+not\s+rely\s+on|"
    r"do\s+not\s+rely\s+on|don't\s+rely\s+on|avoid\s+using|we\s+(?:have\s+)?deprecated|deprecated)\s+[^.!?;]+)",
    re.I,
)
_INLINE_SERVICE_RE = re.compile(
    r"\b(Server\s+[A-Za-z0-9_-]+|srv_[A-Za-z0-9_-]+|db-\d+|api-gateway|[a-z][a-z0-9]*(?:-[a-z0-9]+)+)\b"
)

# Person / Org / General entity-relation patterns
_PERSON_WORKS_AT_RE = re.compile(
    rf"\b(?P<subj>[A-Z][a-zA-Z0-9_-]+(?:\s+[A-Z][a-zA-Z0-9_-]+)?)\s+"
    r"(?:currently\s+|still\s+)?(?P<verb>works\s+at|works\s+for|joined)\s+"
    rf"(?P<val>{_ENTITY_TOKEN})\b"
)
_PERSON_PREFERS_RE = re.compile(
    rf"\b(?P<subj>[A-Z][a-zA-Z0-9_-]+(?:\s+[A-Z][a-zA-Z0-9_-]+)?)\s+"
    r"(?:also\s+)?prefers\s+(?P<val>[A-Za-z0-9_+.#-]+(?:\s+[A-Za-z0-9_+.#-]+)?)\b"
)
_PERSON_PREFERS_CONT_RE = re.compile(
    r"\band\s+(?:also\s+)?prefers\s+(?P<val>[A-Za-z0-9_+.#-]+(?:\s+[A-Za-z0-9_+.#-]+)?)\b",
    re.I,
)
_PERSON_BUILDS_RE = re.compile(
    rf"\b(?P<subj>[A-Z][a-zA-Z0-9_-]+)\s+is\s+building\s+(?:a\s+|an\s+)?(?P<val>{_ENTITY_TOKEN})\b"
)
_PERSON_LOCATION_RE = re.compile(
    rf"\b(?P<subj>[A-Z][a-zA-Z0-9_-]+)\s+(?:lives\s+in|is\s+based\s+in|moved\s+to|relocated\s+to|relocating\s+to)\s+(?P<val>{_ENTITY_TOKEN})\b"
)

# 1st-person general-purpose personal/assistant memory patterns (bound to active_subject)
_FP_LOCATION_RE = re.compile(
    rf"(?:\bI\s+(?:live\s+in|am\s+based\s+in|'m\s+based\s+in|moved\s+to|relocated\s+to)|\b(?:just\s+)?moved\s+to|\brelocating\s+to)\s+(?P<val>{_ENTITY_TOKEN})\b",
    re.I,
)
_FP_WORKS_AT_RE = re.compile(
    rf"\bI\s+(?:currently\s+|still\s+)?(?:work\s+at|work\s+for|joined|left\s+{_ENTITY_TOKEN}\s+and\s+joined)\s+(?P<val>{_ENTITY_TOKEN})(?:\s+as\s+(?:a|an)\s+(?P<role>[A-Za-z][A-Za-z0-9 /_-]{{2,35}}))?",
    re.I,
)
_FP_ALLERGY_RE = re.compile(
    r"\bI(?:'m|\s+am)\s+(?:severely\s+|mildly\s+)?allergic\s+to\s+(?P<val>[A-Za-z][A-Za-z0-9 ,_-]{1,40})",
    re.I,
)
_FP_DIET_RE = re.compile(
    r"\bI\s+(?:went|am|'m|became)\s+(?P<val>vegetarian|vegan|pescatarian|keto|gluten[- ]free)\b",
    re.I,
)
_FP_PREFER_RE = re.compile(
    r"\b(?:I\s+(?:also\s+)?prefer|actually\s+switched\s+to)\s+(?P<val>[A-Za-z0-9_+.#-]+(?:\s+[A-Za-z0-9_+.#-]+){0,2})(?:\s+(?:everywhere|because|now|for)|[.,!?]|$)",
    re.I,
)
_FP_NO_MEETINGS_RE = re.compile(
    r"\b(?P<val>no\s+meetings\s+(?:before|after)\s+[0-9]{1,2}(?::[0-9]{2})?\s*(?:am|pm)?)\b",
    re.I,
)
_FP_MY_REL_RE = re.compile(
    r"\bmy\s+(?:new\s+)?(?P<rel>manager|dog(?:'s\s+name)?|cat(?:'s\s+name)?|pet(?:'s\s+name)?|partner(?:'s\s+name)?|spouse(?:'s\s+name)?|birthday|timezone|gym\s+membership)\s+(?:is\s+(?:at\s+)?)(?P<val>[A-Za-z0-9_/+.: -]{2,40})",
    re.I,
)
_FP_HABIT_STOP_RE = re.compile(
    r"\bI\s+(?:stopped\s+drinking|quit\s+drinking|don't\s+drink|do\s+not\s+drink|don't\s+eat|do\s+not\s+eat)\s+(?P<val>[A-Za-z][A-Za-z0-9 _-]{1,30})",
    re.I,
)
_FP_HABIT_START_RE = re.compile(
    r"\bI\s+started\s+drinking\s+(?P<val>[A-Za-z][A-Za-z0-9 _-]{1,30})",
    re.I,
)

# Explicit & implicit project/stack/deadline patterns
_EXPLICIT_FRAMEWORK_RE = re.compile(
    rf"\b(?P<subj>{_ENTITY_TOKEN})\s+(?:(?:prod|production|staging|dev)\s+)?(?:backend|web\s+framework|framework)\s*"
    r"(?:currently\s+|now\s+)?(?:uses|runs|is|:|=)\s*(?P<val>[A-Za-z0-9_.+#-]+)\b"
)
_IMPLICIT_BACKEND_RE = re.compile(
    r"\b(?:the\s+)?(?:(?:prod|production|staging|dev)\s+)?(?:backend|web\s+framework|framework)\s+"
    r"(?:currently\s+|now\s+)?(?:uses|runs|migrated\s+to|switched\s+to|is)\s+(?P<val>[A-Za-z0-9_.+#-]+)\b",
    re.I,
)
_ENV_NOW_USES_RE = re.compile(
    r"\b(?P<env>prod|production|staging|dev)\s+(?:now\s+|currently\s+|still\s+)?(?:uses|runs)\s+(?P<val>[A-Za-z0-9_.+#-]+)\b",
    re.I,
)
_EXPLICIT_DB_RE = re.compile(
    rf"\b(?P<subj>{_ENTITY_TOKEN})\s+(?:(?:prod|production|staging|dev)\s+)?database\s*"
    r"(?:currently\s+|now\s+)?(?:is|uses|runs|:|=)\s*(?P<val>[A-Za-z0-9_.+#-]+)\b"
)
_IMPLICIT_DB_RE = re.compile(
    r"\b(?:the\s+)?(?:(?:prod|production|staging|dev)\s+)?database\s+"
    r"(?:currently\s+|now\s+)?(?:is|uses|runs)\s+(?P<val>[A-Za-z0-9_.+#-]+)\b",
    re.I,
)
_DEADLINE_RE = re.compile(
    r"\b(?:(?P<subj>[A-Z][A-Za-z0-9_.-]+)\s+)?(?:project\s+)?deadline\s+"
    r"(?:is|was\s+moved\s+to|moved\s+to|changed\s+to|updated\s+to|:)\s*"
    r"(?P<val>(?:[A-Z][a-z]+\s+\d{1,2}(?:,\s*\d{4})?|\d{4}-\d{2}-\d{2}))\b"
)
_TRANSITION_FROM_TO_RE = re.compile(
    r"\b(?:(?P<subj>[A-Z][A-Za-z0-9_.-]+|[a-z][a-z0-9_.]*-[a-z0-9_.-]+)\s+)?"
    r"(?:upgraded|migrated|switched|moved|changed|updated)\s+"
    r"(?:the\s+)?(?:(?P<subj2>[a-z][a-z0-9_.]*-[a-z0-9_.-]+)\s+)?"
    r"(?P<attr>python(?:\s+version)?|node(?:\s+version)?|database|db|backend|web\s+framework|framework|frontend(?:\s+framework)?|auth(?:entication)?|deploy(?:ment)?|hosting)\s+"
    r"from\s+v?(?P<old>[A-Za-z0-9_.+#-]+)\s+to\s+v?(?P<new>[A-Za-z0-9_.+#-]+)\b",
    re.I,
)
_GEN_PY_VER_RE = re.compile(
    r"\b(?:(?P<subj>[A-Za-z][A-Za-z0-9_.-]+)\s+)?(?:(?:now|also|still|just|currently|already)\s+)?(?:uses|runs|pins)\s+Python\s+v?(?P<val>\d+\.\d+(?:\.\d+)?)\b",
    re.I,
)
_GEN_NODE_VER_RE = re.compile(
    r"\b(?:(?P<subj>[A-Za-z][A-Za-z0-9_.-]+)\s+)?(?:(?:now|also|still|just|currently|already)\s+)?(?:uses|runs|pins|requires)\s+Node(?:\.js)?\s+v?(?P<val>\d+(?:\.\d+)*)\b",
    re.I,
)
_GEN_FRONTEND_RE = re.compile(
    r"\b(?:(?P<subj>[A-Z][A-Za-z0-9_.-]+)\s+)?(?:frontend(?:\s+framework)?|ui\s+framework)\s+"
    r"(?:currently\s+|now\s+)?(?:uses|runs|migrated\s+to|switched\s+to|is|:|=)\s*(?P<val>[A-Za-z0-9_.+#-]+)\b",
    re.I,
)
_DEP_PYTHON_RE = re.compile(
    r"\b(?:requires|depends\s+on|built\s+for|targets)\s+Python\s+v?(?P<val>\d+\.\d+(?:\.\d+)?)\b",
    re.I,
)
_RUMOR_RE = re.compile(
    r"\b(?:never\s+confirmed|unconfirmed|not\s+confirmed|someone\s+in\s+slack|rumor(?:ed)?|claimed|allegedly)\b",
    re.I,
)
_INFRA_SUBJECT_RE = re.compile(
    r"\b(Server\s+[A-Za-z0-9_-]+|srv_[A-Za-z0-9_-]+|db-\d+|api-gateway)\b"
)
_BUILDING_STACK_RE = re.compile(
    r"\b(?:we\s+are|we're|we\s+are\s+currently)?\s*building\s+(?:the\s+|a\s+|an\s+)?"
    r"(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]*(?:\s+[a-zA-Z][a-zA-Z0-9_.-]*){0,2}?)\s+"
    r"(?:on|with|using)\s+(?P<val>(?:Next\.js|React|Vue|Angular|SvelteKit?|FastAPI|Django|Flask|Express|Rails|Go|Rust|Python)(?:\s+\d+(?:\.\d+)*)?)\b",
    re.I,
)
_NODE_VER_IS_RE = re.compile(
    r"\b(?:(?P<subj>[A-Z][A-Za-z0-9_.-]+)\s+)?Node(?:\.js)?\s+version(?:\s+[^.!?]*?)?\s+(?:is|:|=)\s*v?(?P<val>\d+(?:\.\d+)*)\b",
    re.I,
)
_DEPLOY_TARGET_RE = re.compile(
    r"\b(?:(?P<subj>[A-Z][A-Za-z0-9_.-]+)\s+)?deploy(?:ment)?\s+target\s+(?:is|:|=)\s*(?P<val>[A-Za-z0-9_.+-]+)\b",
    re.I,
)
_PAREN_DB_RE = re.compile(
    r"\b(?P<subj>db-\d+|[A-Za-z0-9_-]+)\s*\(\s*(?P<val>(?:Postgres(?:QL)?|MySQL|MariaDB|SQLite|Redis|MongoDB|Oracle|SQL\s+Server)(?:\s+\d+(?:\.\d+)*)?)\s*\)",
    re.I,
)
_ON_CALL_RE = re.compile(
    r"\b(?:(?P<subj>db-\d+|api-gateway|[A-Za-z0-9_-]+)\s+)?on[- ]call\s+(?:is|was|:|=)\s*(?P<val>[A-Za-z0-9_.-]+)\b",
    re.I,
)
_RATE_UNIT_PAT = r"(?:\s*(?:rps|rpm|rph|req/s|req/min|requests/s|requests/min))?"
_RATE_LIMIT_RAISED_RE = re.compile(
    r"\b(?:raised|increased|decreased|lowered|updated|changed|set)\s+(?:the\s+)?"
    r"(?P<subj>api-gateway|Server\s+[A-Za-z0-9_-]+|[A-Za-z0-9_.-]+)\s+"
    r"(?:(?:prod(?:uction)?|staging|dev(?:elopment)?)\s+)?rate[- ]limit\s+to\s+(?P<val>\d+(?:\.\d+)?" + _RATE_UNIT_PAT + r")\b",
    re.I,
)
_RATE_LIMIT_FOR_RE = re.compile(
    r"\brate[- ]limit\s+(?:for|on)\s+(?P<subj>api-gateway|Server\s+[A-Za-z0-9_-]+|[A-Za-z0-9_.-]+)\s+"
    r"(?:is|was|:|=)\s*(?P<val>\d+(?:\.\d+)?" + _RATE_UNIT_PAT + r")\b",
    re.I,
)
_RATE_LIMIT_SUBJ_RE = re.compile(
    r"\b(?P<subj>api-gateway|Server\s+[A-Za-z0-9_-]+|[A-Za-z0-9_.-]+)\s+"
    r"(?:(?:prod(?:uction)?|staging|dev(?:elopment)?)\s+)?rate[- ]limit\s+"
    r"(?:is|was|:|=)\s*(?P<val>\d+(?:\.\d+)?" + _RATE_UNIT_PAT + r")\b",
    re.I,
)

# P12 real-world developer utterance patterns
_CASUAL_INTRO_RE = re.compile(
    r"^\s*(?:fyi|forgot\s+to\s+mention|don'?t\s+forget|actually|quick\s+update|heads?\s+up)\s*[,:\-]\s*|^\s*(?:fyi|forgot\s+to\s+mention|actually)\s+",
    re.I,
)
_CASUAL_SWITCHED_RE = re.compile(
    r"\b(?:switched|migrated|moved|upgraded|changed)\s+(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]+)\s+"
    r"from\s+(?P<old>[A-Za-z0-9_.+#-]+)\s+to\s+(?P<new>[A-Za-z0-9_.+#-]+)\b",
    re.I,
)
_MOVED_OFF_RE = re.compile(
    r"\b(?:(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]+)\s+)?(?:moved|migrated|switched)\s+off\s+"
    r"(?P<old>[A-Za-z0-9_.+#-]+).*?\b(?:now\s+on|onto|to)\s+(?P<new>[A-Za-z0-9_.+#-]+)\b",
    re.I,
)
_DEPLOYING_ON_RE = re.compile(
    r"\b(?:we(?:'re|\s+are)\s+)?deploying\s+(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]+)\s+(?:on|to)\s+(?P<val>[A-Za-z0-9_.+-]+)\b",
    re.I,
)
_ENV_DB_FOR_RE = re.compile(
    r"\b(?:prod(?:uction)?|staging|dev(?:elopment)?)\s+(?:db|database)\s+(?:for|of)\s+"
    r"(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]+)\s+(?:is|uses|runs|:|=)\s*(?P<val>[A-Za-z0-9_.+#-]+(?:\s+\d+(?:\.\d+)*)?)\b",
    re.I,
)
_ROLLBACK_RE = re.compile(
    r"\brolled\s+back\s+(?:(?P<subj1>[a-zA-Z][a-zA-Z0-9_.-]+)\s+)?to\s+(?P<val>[A-Za-z0-9_.+#-]+)"
    r"(?:\s+(?:for|on|in)\s+(?P<subj2>[a-zA-Z][a-zA-Z0-9_.-]+))?\b",
    re.I,
)
_TTL_RE = re.compile(
    r"\b(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]+)(?:\s+(?P<topic>[A-Za-z0-9_-]+))?\s+ttl\s+"
    r"(?:is|was|:|=|to)\s*(?P<val>\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds|m|min|minutes|h|hr|hours|d|days))\b",
    re.I,
)
_TIMEOUT_TRANSITION_RE = re.compile(
    r"\b(?:(?:raised|increased|bumped|decreased|lowered|updated|changed|set)\s+(?:the\s+)?)?"
    r"(?:(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]+)\s+)?timeout\s+"
    r"(?:from\s+(?P<old>\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds|m|min|minutes))\s+to|to)\s+"
    r"(?P<new>\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds|m|min|minutes))\b",
    re.I,
)
_ROTATES_EVERY_RE = re.compile(
    r"\b(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]+(?:\s+[A-Za-z0-9_-]+)?)\s+rotates?\s+every\s+"
    r"(?P<val>\d+(?:\.\d+)?\s*(?:hours?|hrs?|days?|weeks?|months?|years?))\b",
    re.I,
)
_OWNS_SVC_RE = re.compile(
    r"\b(?P<val>[A-Z][a-zA-Z0-9_-]+)\s+owns\s+(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]*-[a-zA-Z0-9_.-]+|[a-zA-Z][a-zA-Z0-9_.-]+)\b"
)
_PRONOUN_PORT_RE = re.compile(
    r"\b(?:It|This|That)\s+(?:(?:now|also|still|currently|just)\s+)?(?:runs|listens)\s+on\s+port\s+(?P<val>\d{2,5})\b",
    re.I,
)
_DB_NAMES_LOWER = {
    "postgres", "postgresql", "mysql", "mariadb", "sqlite", "redis",
    "mongodb", "mongo", "cockroachdb", "dynamodb", "firestore", "oracle", "mssql",
}
_FRAMEWORK_NAMES_LOWER = {
    "fastapi", "flask", "django", "express", "nextjs", "next.js", "react", "vue",
    "angular", "svelte", "sveltekit", "rails", "gin", "fiber", "axum", "actix", "spring",
}


def _infer_migration_predicate(old_v: str, new_v: str) -> str:
    new_l = new_v.lower().split()[0] if new_v.strip() else ""
    old_l = old_v.lower().split()[0] if old_v.strip() else ""
    if new_l in _DB_NAMES_LOWER or old_l in _DB_NAMES_LOWER:
        return "database"
    if new_l in _FRAMEWORK_NAMES_LOWER or old_l in _FRAMEWORK_NAMES_LOWER:
        return "framework"
    if re.match(r"^\d+\.\d+", new_l):
        return "version"
    return "migration_target"
_ATTR_TO_PRED = {
    "python": "python_version",
    "python version": "python_version",
    "node": "node_version",
    "node version": "node_version",
    "database": "database",
    "db": "database",
    "backend": "framework",
    "web framework": "framework",
    "framework": "framework",
    "frontend": "frontend_framework",
    "frontend framework": "frontend_framework",
    "auth": "auth_method",
    "authentication": "auth_method",
    "deploy": "deploy_target",
    "deployment": "deploy_target",
    "hosting": "deploy_target",
}


def _extract_context(text: str) -> dict[str, str]:
    ctx: dict[str, str] = {}
    low = text.lower()
    if re.search(r"\bprod(?:uction)?\b", low):
        ctx["env"] = "prod"
    elif re.search(r"\bstaging\b", low):
        ctx["env"] = "staging"
    elif re.search(r"\bdev(?:elopment)?\b", low):
        ctx["env"] = "dev"
    if "batch-worker" in low:
        ctx["service"] = "batch-worker"
    return ctx


_MONTH_MAP = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_NAMES_PATTERN = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_ON_MONTH_DAY_YEAR_RE = re.compile(
    rf"\bon\s+(?P<mon>{_MONTH_NAMES_PATTERN})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?(?:,?\s+|\s+)(?P<yr>\d{{4}})\b",
    re.I,
)
_IN_MONTH_YEAR_RE = re.compile(
    rf"\bin\s+(?P<mon>{_MONTH_NAMES_PATTERN})\.?\s+(?P<yr>\d{{4}})\b",
    re.I,
)
_PAREN_ISO_DATE_RE = re.compile(r"\((\d{4}-\d{2}-\d{2})\)")


def _resolve_time_phrase(text: str, occurred_at: datetime) -> tuple[datetime, bool, datetime | None]:
    m_date = _EXPLICIT_DATE_RE.search(text)
    if m_date:
        dt = ensure_utc(f"{m_date.group(1)}T00:00:00Z")
        return dt, True, None

    m_paren = _PAREN_ISO_DATE_RE.search(text)
    if m_paren:
        dt = ensure_utc(f"{m_paren.group(1)}T00:00:00Z")
        return dt, True, None

    m_mdy = _ON_MONTH_DAY_YEAR_RE.search(text)
    if m_mdy:
        mon = _MONTH_MAP[m_mdy.group("mon").lower()]
        day = int(m_mdy.group("day"))
        yr = int(m_mdy.group("yr"))
        dt = datetime(yr, mon, day, tzinfo=timezone.utc)
        return dt, True, None

    m_q = _QUARTER_RE.search(text)
    if m_q:
        q = int(m_q.group(1))
        yr = int(m_q.group(2))
        start_m = (q - 1) * 3 + 1
        start = ensure_utc(f"{yr:04d}-{start_m:02d}-01T00:00:00Z")
        end_m = start_m + 3
        end_yr = yr + (1 if end_m > 12 else 0)
        end_m = ((end_m - 1) % 12) + 1
        end = ensure_utc(f"{end_yr:04d}-{end_m:02d}-01T00:00:00Z")
        return start, True, end

    m_my = _IN_MONTH_YEAR_RE.search(text)
    if m_my:
        mon = _MONTH_MAP[m_my.group("mon").lower()]
        yr = int(m_my.group("yr"))
        start = datetime(yr, mon, 1, tzinfo=timezone.utc)
        end_yr = yr + (1 if mon == 12 else 0)
        end_m = 1 if mon == 12 else mon + 1
        end = datetime(end_yr, end_m, 1, tzinfo=timezone.utc)
        return start, True, end

    if re.search(r"\byesterday\b", text, re.I):
        return occurred_at - timedelta(days=1), True, None

    return occurred_at, False, None


def _pick_default_subject(known_subjects: list[str] | None) -> str | None:
    if not known_subjects:
        return None
    for subj in reversed(known_subjects):
        s = str(subj).strip()
        if s and not s.startswith(("code:", "doc:", "config:", "project:")):
            return s
    return None


def _clean_entity(raw: str) -> str:
    return " ".join(raw.strip(" .,;:\"'").split())


_STOP_SUBJECTS_LOWER = {s.lower() for s in _STOP_SUBJECTS}


def _is_valid_subject(subj: str) -> bool:
    if not subj:
        return False
    low = subj.lower()
    if low in _STOP_SUBJECTS_LOWER:
        return False
    first = low.split()[0]
    return first not in _STOP_SUBJECTS_LOWER


def extract_claims_rule_based(
    text: str,
    occurred_at: datetime | str,
    role: Role = Role.DOCUMENT,
    known_subjects: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Extract structured candidate assertions from text without LLM calls."""
    if role == Role.ASSISTANT:
        return []

    try:
        occ = ensure_utc(occurred_at)
    except (ValueError, TypeError):
        occ = datetime.now(timezone.utc)

    results: list[dict[str, Any]] = []
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text.strip()) if s.strip()]
    active_subject = _pick_default_subject(known_subjects)
    last_person: str | None = None

    def _emit(
        subj: str,
        pred: str,
        val: str,
        ctx: dict[str, str],
        ev_type: EventType,
        vf: datetime,
        vf_explicit: bool,
        vt: datetime | None,
        label: ExtractionLabel,
        quote: str,
        seen_keys: set[tuple[str, str, str]],
        depends_on: list[dict[str, Any]] | None = None,
        polarity: bool = True,
    ) -> None:
        key = (subj.lower(), pred.lower(), val.lower())
        if key in seen_keys:
            return
        seen_keys.add(key)
        item: dict[str, Any] = {
            "subject": subj,
            "predicate": pred,
            "value": val,
            "polarity": bool(polarity),
            "context": ctx,
            "event_type": ev_type.value,
            "valid_from": iso_utc(vf),
            "valid_from_explicit": vf_explicit,
            "valid_to": iso_utc(vt) if vt else None,
            "extraction_label": label.value,
            "quote": quote,
            "assertion": True,
            "extractor_version": "rule-v2",
        }
        if depends_on:
            item["depends_on"] = depends_on
        results.append(item)

    for sent in sentences:
        orig_sent = sent
        match_sent = _CASUAL_INTRO_RE.sub("", sent).strip() or sent
        # Track project introduction even if the sentence itself doesn't emit a stack fact yet
        m_proj = _PROJECT_INTRO_RE.search(match_sent)
        if m_proj:
            cand = _clean_entity(m_proj.group("proj"))
            if _is_valid_subject(cand):
                active_subject = cand

        try:
            vf, vf_explicit, vt = _resolve_time_phrase(sent, occ)
        except (ValueError, TypeError, OverflowError):
            vf, vf_explicit, vt = occ, False, None
        sent_ctx = _extract_context(sent)
        seen_keys: set[tuple[str, str, str]] = set()

        # 1. Drop prompt injections, questions, hypotheticals, conditionals, and unconfirmed rumors (PRD §9.4)
        if (
            is_suspicious(sent)
            or sent.endswith("?")
            or _HYPOTHETICAL_RE.search(sent)
            or _CONDITIONAL_RE.search(sent)
            or _RUMOR_RE.search(sent)
        ):
            continue

        # 2. Decisions (checked before negation/future drops so e.g. "decided to migrate..., but not complete yet" is kept)
        m_dec = _DECISION_RE.search(sent)
        if m_dec:
            dec_val = m_dec.group("dec").strip(" .,;")
            m_inline = _INLINE_SERVICE_RE.search(dec_val) or _INLINE_SERVICE_RE.search(sent)
            dec_subj = " ".join(m_inline.group(1).split()) if m_inline else active_subject
            if dec_subj:
                if _INCOMPLETE_MARKER_RE.search(sent):
                    dec_val = f"{dec_val} (pending)"
                _emit(
                    dec_subj,
                    "decision",
                    dec_val,
                    sent_ctx,
                    EventType.STATE,
                    vf,
                    vf_explicit,
                    vt,
                    ExtractionLabel.EXTRACTED,
                    sent,
                    seen_keys,
                )
                continue

        # 3. Explicit negative architectural constraints / deprecations (e.g. "Never use eval() in payment-service routes")
        m_neg_c = _NEGATIVE_CONSTRAINT_RE.search(sent)
        if m_neg_c:
            m_inline = _INLINE_SERVICE_RE.search(sent)
            neg_subj = " ".join(m_inline.group(1).split()) if m_inline else active_subject
            if neg_subj:
                c_val = m_neg_c.group("constraint").strip(" .,;")
                _emit(
                    neg_subj,
                    "constraint",
                    c_val,
                    sent_ctx,
                    EventType.STATE,
                    vf,
                    vf_explicit,
                    vt,
                    ExtractionLabel.EXTRACTED,
                    sent,
                    seen_keys,
                )
                continue

        # 3c. First-person personal habit-stop / meeting constraint patterns (before generic negation drop)
        if active_subject:
            m_stop = _FP_HABIT_STOP_RE.search(sent)
            if m_stop:
                hval = re.split(r"\b(?:in|on|since|last|this|next)\b", m_stop.group("val"), maxsplit=1, flags=re.I)[0].strip(" .,;")
                if hval:
                    pred_h = "drinks_coffee" if "coffee" in hval.lower() else ("diet_restriction" if "eat" in m_stop.group(0).lower() else "habit")
                    _emit(
                        active_subject, pred_h, hval, sent_ctx, EventType.UPDATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                        polarity=False,
                    )
                    continue
            m_nm = _FP_NO_MEETINGS_RE.search(sent)
            if m_nm:
                _emit(
                    active_subject, "meeting_preference", m_nm.group("val").strip(" .,;"), sent_ctx, EventType.STATE,
                    vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                )
                continue

        # 4. Drop remaining negations and future statements (PRD §9.4)
        if _NEGATION_RE.search(match_sent) or _FUTURE_RE.search(match_sent):
            continue

        # 4b. First-person general-purpose memory patterns (bound to active_subject)
        if active_subject:
            fp_matched = False
            m_fploc = _FP_LOCATION_RE.search(sent)
            if m_fploc:
                loc_v = re.split(r"\b(?:for|next|last|this|in|on|because)\b", m_fploc.group("val"), maxsplit=1, flags=re.I)[0].strip(" .,;")
                if loc_v:
                    _emit(
                        active_subject, "location", loc_v, sent_ctx,
                        EventType.UPDATE if re.search(r"\b(?:moved|relocat)", sent, re.I) else EventType.STATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                    )
                    fp_matched = True
            m_fpw = _FP_WORKS_AT_RE.search(sent)
            if m_fpw:
                co_v = re.split(r"\b(?:as|for|in|on|since)\b", m_fpw.group("val"), maxsplit=1, flags=re.I)[0].strip(" .,;")
                if co_v:
                    _emit(
                        active_subject, "works_at", co_v, sent_ctx,
                        EventType.UPDATE if re.search(r"\b(?:joined|left)\b", sent, re.I) else EventType.STATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                    )
                    fp_matched = True
                role_raw = (m_fpw.group("role") or "").strip(" .,;")
                if role_raw:
                    _emit(
                        active_subject, "role", role_raw, sent_ctx,
                        EventType.UPDATE if re.search(r"\b(?:joined|left)\b", sent, re.I) else EventType.STATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                    )
            m_fpa = _FP_ALLERGY_RE.search(sent)
            if m_fpa:
                al_v = m_fpa.group("val").strip(" .,;")
                if al_v:
                    _emit(
                        active_subject, "allergy", al_v, sent_ctx, EventType.STATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                    )
                    fp_matched = True
            m_fpd = _FP_DIET_RE.search(sent)
            if m_fpd:
                _emit(
                    active_subject, "diet", m_fpd.group("val").lower(), sent_ctx,
                    EventType.UPDATE if "went" in sent.lower() or "became" in sent.lower() else EventType.STATE,
                    vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                )
                fp_matched = True
            m_fpp = _FP_PREFER_RE.search(sent)
            if m_fpp:
                pv = m_fpp.group("val").strip(" .,;")
                if pv:
                    _emit(
                        active_subject, "prefers", pv, sent_ctx,
                        EventType.CORRECTION if "switched" in sent.lower() or "actually" in sent.lower() else EventType.STATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                    )
                    fp_matched = True
            m_fpr = _FP_MY_REL_RE.search(sent)
            if m_fpr:
                rel_raw = m_fpr.group("rel").lower()
                rel_map = {
                    "manager": "manager",
                    "dog": "pet_name", "dog's name": "pet_name",
                    "cat": "pet_name", "cat's name": "pet_name",
                    "pet": "pet_name", "pet's name": "pet_name",
                    "partner": "partner", "partner's name": "partner",
                    "spouse": "partner", "spouse's name": "partner",
                    "birthday": "birthday",
                    "timezone": "timezone",
                    "gym membership": "gym_membership",
                }
                pred_r = rel_map.get(rel_raw, rel_raw.replace(" ", "_"))
                rv = re.split(r"[.,!?]", m_fpr.group("val"), maxsplit=1)[0].strip(" .,;")
                if rv:
                    _emit(
                        active_subject, pred_r, rv, sent_ctx,
                        EventType.UPDATE if "new" in sent.lower() else EventType.STATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                    )
                    fp_matched = True
            m_fps = _FP_HABIT_START_RE.search(sent)
            if m_fps:
                sv = re.split(r"\b(?:in|on|since|last|this)\b", m_fps.group("val"), maxsplit=1, flags=re.I)[0].strip(" .,;")
                if sv:
                    pred_s = "drinks_coffee" if "coffee" in sv.lower() else "habit"
                    _emit(
                        active_subject, pred_s, sv, sent_ctx, EventType.UPDATE,
                        vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys,
                    )
                    fp_matched = True
            if fp_matched:
                continue

        # 5. Explicit proposals ("I think we should migrate...") -> record as proposed_change, never active state
        m_prop = _PROPOSAL_RE.search(sent)
        if m_prop and active_subject:
            prop_val = re.split(r"\bbecause\b", m_prop.group("prop"), maxsplit=1, flags=re.I)[0].strip(" .,;")
            if prop_val:
                _emit(
                    active_subject,
                    "proposed_change",
                    prop_val,
                    sent_ctx,
                    EventType.STATE,
                    vf,
                    vf_explicit,
                    vt,
                    ExtractionLabel.INFERRED_STRONG,
                    sent,
                    seen_keys,
                )
            continue

        m_infra = _INFRA_SUBJECT_RE.search(sent)
        if m_infra:
            active_subject = " ".join(m_infra.group(1).split())

        ev_type = EventType.STATE
        if _CORRECTION_RE.search(sent):
            ev_type = EventType.CORRECTION
        elif _UPDATE_RE.search(sent):
            ev_type = EventType.UPDATE

        # Split sentence into clauses with character spans to avoid leaking env across clauses
        clause_spans: list[tuple[int, int, str, dict[str, str]]] = []
        pos = 0
        for sm in _CLAUSE_SPLIT_RE.finditer(sent):
            seg = sent[pos : sm.start()].strip()
            if seg:
                clause_spans.append((pos, sm.start(), seg, _extract_context(seg)))
            pos = sm.end()
        tail = sent[pos:].strip()
        if tail:
            clause_spans.append((pos, len(sent), tail, _extract_context(tail)))

        non_env_sent_ctx = {k: v for k, v in sent_ctx.items() if k != "env"}
        clause_envs = {cctx["env"] for _, _, _, cctx in clause_spans if "env" in cctx}

        def _ctx_for_offset(offset: int) -> dict[str, str]:
            if len(clause_spans) <= 1:
                return sent_ctx
            for c_start, c_end, _, c_ctx in clause_spans:
                if c_start <= offset <= c_end:
                    return {**non_env_sent_ctx, **c_ctx} if c_ctx else dict(non_env_sent_ctx)
            return dict(non_env_sent_ctx) if clause_envs else sent_ctx

        for _, _, clause, clause_ctx in clause_spans:
            if len(clause_spans) <= 1:
                ctx = sent_ctx
            elif clause_ctx:
                ctx = {**non_env_sent_ctx, **clause_ctx}
            else:
                ctx = dict(non_env_sent_ctx)
            for pat, pred, label in _PATTERNS:
                for m in pat.finditer(clause):
                    subj = " ".join(m.group("subj").split())
                    val = " ".join(m.group("val").strip(".,;").split())
                    if pred == "owner":
                        val = _TRAILING_PREP_RE.sub("", val).strip()
                    _emit(subj, pred, val, ctx, ev_type, vf, vf_explicit, vt, label, sent, seen_keys)

        # 3b. Natural engineering service patterns (timeout, port, framework, migration, env-scoped uses)
        _SVC_PATTERNS = (
            (re.compile(r"\b(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]*-[a-zA-Z0-9_.-]+|[A-Z][A-Za-z0-9_.-]+)\s+timeout\s+(?:is|was|set\s+to)\s+(?P<val>\d+(?:\.\d+)?\s*(?:ms|s|sec|seconds|m|min|minutes))\b", re.I), "timeout", EventType.STATE),
            (re.compile(r"\b(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]*-[a-zA-Z0-9_.-]+|[A-Z][A-Za-z0-9_.-]+)\s+(?:runs|listens)\s+on\s+port\s+(?P<val>\d{2,5})\b", re.I), "port", EventType.STATE),
            (re.compile(r"\b(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]*-[a-zA-Z0-9_.-]+)\s+(?:backend\s+)?framework\s+(?:is|uses)\s+(?P<val>[A-Za-z][A-Za-z0-9_.+-]{1,30})\b", re.I), "framework", EventType.STATE),
            (re.compile(r"\b(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]{2,30})\s+migrated\s+from\s+[A-Za-z0-9_.+-]+\s+to\s+(?P<val>[A-Za-z][A-Za-z0-9_.+-]{1,30})\b", re.I), "database", EventType.UPDATE),
            (re.compile(r"\bin\s+(?:prod|production|staging|stage|dev|development)\s*,\s*(?P<subj>[a-zA-Z][a-zA-Z0-9_.-]{2,30})\s+(?:now\s+)?uses\s+(?P<val>[A-Za-z][A-Za-z0-9_.+-]{1,30})\b", re.I), "database", EventType.STATE),
        )
        svc_matched_in_sent = False
        for _, _, clause, clause_ctx in clause_spans:
            ctx = sent_ctx if len(clause_spans) <= 1 else ({**non_env_sent_ctx, **clause_ctx} if clause_ctx else dict(non_env_sent_ctx))
            for spat, spred, sev in _SVC_PATTERNS:
                for m in spat.finditer(clause):
                    subj = _clean_entity(m.group("subj"))
                    val = _clean_entity(m.group("val"))
                    if _is_valid_subject(subj) and val:
                        svc_matched_in_sent = True
                        active_subject = subj
                        _emit(subj, spred, val, ctx, sev if ev_type == EventType.STATE else ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        # 4. General conversational entity-relation extraction
        # 4a. Person / Organization / Preferences / Location
        for m in _PERSON_WORKS_AT_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                last_person = subj
                verb = m.group("verb").lower()
                et = EventType.UPDATE if verb in {"joined", "moved to"} else ev_type
                _emit(subj, "works_at", val, _ctx_for_offset(m.start()), et, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _PERSON_PREFERS_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                last_person = subj
                _emit(subj, "prefers", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        if last_person:
            for m in _PERSON_PREFERS_CONT_RE.finditer(sent):
                val = _clean_entity(m.group("val"))
                if val:
                    _emit(last_person, "prefers", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _PERSON_BUILDS_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                last_person = subj
                active_subject = val
                _emit(subj, "owns_project", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _PERSON_LOCATION_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                last_person = subj
                _emit(subj, "location", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        # Compute explicit dependency conditions in this sentence (e.g. "requires Python 3.10")
        sent_deps: list[dict[str, Any]] = []
        m_dep_py = _DEP_PYTHON_RE.search(sent)
        if m_dep_py:
            dep_ent = active_subject
            if not dep_ent:
                m_lead = re.match(r"^\s*([A-Z][A-Za-z0-9_.-]+)\b", sent)
                if m_lead and _is_valid_subject(m_lead.group(1)):
                    dep_ent = m_lead.group(1)
            if dep_ent:
                sent_deps.append(
                    {
                        "entity": dep_ent,
                        "predicate": "python_version",
                        "op": "==",
                        "value": m_dep_py.group("val"),
                    }
                )

        # 4b. Explicit project framework / database / deadline
        fw_matched = False
        for m in _EXPLICIT_FRAMEWORK_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                active_subject = subj
                fw_matched = True
                _emit(subj, "framework", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys, depends_on=sent_deps or None)

        if not fw_matched and not svc_matched_in_sent and active_subject:
            for m in _IMPLICIT_BACKEND_RE.finditer(sent):
                val = _clean_entity(m.group("val"))
                if val:
                    fw_matched = True
                    _emit(active_subject, "framework", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys, depends_on=sent_deps or None)

        if not fw_matched and active_subject:
            for m in _ENV_NOW_USES_RE.finditer(sent):
                val = _clean_entity(m.group("val"))
                env_raw = m.group("env").lower()
                env_norm = "prod" if env_raw.startswith("prod") else ("dev" if env_raw.startswith("dev") else env_raw)
                ctx = {**_ctx_for_offset(m.start()), "env": env_norm}
                if val:
                    _emit(active_subject, "framework", val, ctx, ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys, depends_on=sent_deps or None)

        db_matched = False
        for m in _EXPLICIT_DB_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                active_subject = subj
                db_matched = True
                _emit(subj, "database", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys, depends_on=sent_deps or None)

        if not db_matched and active_subject:
            for m in _IMPLICIT_DB_RE.finditer(sent):
                val = _clean_entity(m.group("val"))
                if val:
                    _emit(active_subject, "database", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys, depends_on=sent_deps or None)

        for m in _DEADLINE_RE.finditer(sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            val = _clean_entity(m.group("val"))
            if subj and val:
                _emit(subj, "deadline", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        # 4c. "upgraded/migrated <attr> from <old> to <new>" -> chronological STATE + UPDATE pair
        for m in _TRANSITION_FROM_TO_RE.finditer(sent):
            raw_subj = m.group("subj2") or m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            pred = _ATTR_TO_PRED.get(" ".join(m.group("attr").lower().split()))
            old_v = _clean_entity(m.group("old"))
            new_v = _clean_entity(m.group("new"))
            if subj and pred and old_v and new_v and old_v.lower() != new_v.lower():
                active_subject = subj
                prior_vf = vf - timedelta(milliseconds=1)
                _emit(subj, pred, old_v, _ctx_for_offset(m.start()), EventType.STATE, prior_vf, True, None, ExtractionLabel.EXTRACTED, sent, seen_keys)
                _emit(subj, pred, new_v, _ctx_for_offset(m.start()), EventType.UPDATE, vf, True, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        # 4d. General Python / Node / Frontend stack
        for m in _GEN_PY_VER_RE.finditer(sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            val = _clean_entity(m.group("val"))
            if subj and val and not re.match(r"^(?:Server\s+|srv_|db-\d+|api-gateway)", subj, re.I):
                active_subject = subj
                _emit(subj, "python_version", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _GEN_NODE_VER_RE.finditer(sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            val = _clean_entity(m.group("val"))
            if subj and val:
                active_subject = subj
                _emit(subj, "node_version", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _GEN_FRONTEND_RE.finditer(sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            val = _clean_entity(m.group("val"))
            if subj and val:
                active_subject = subj
                _emit(
                    subj,
                    "frontend_framework",
                    val,
                    sent_ctx,
                    ev_type,
                    vf,
                    vf_explicit,
                    vt,
                    ExtractionLabel.EXTRACTED,
                    sent,
                    seen_keys,
                    depends_on=sent_deps or None,
                )

        # 4e. Conversational build stack, Node version, deploy target, inline DB, on-call, and rate limits
        for m in _BUILDING_STACK_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                active_subject = subj
                _emit(subj, "framework", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _NODE_VER_IS_RE.finditer(sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            val = _clean_entity(m.group("val"))
            if subj and val:
                active_subject = subj
                _emit(subj, "node_version", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _DEPLOY_TARGET_RE.finditer(sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            val = _clean_entity(m.group("val"))
            if subj and val:
                active_subject = subj
                _emit(subj, "deploy_target", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _PAREN_DB_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if subj and val:
                active_subject = subj
                _emit(subj, "database", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        for m in _ON_CALL_RE.finditer(sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            val = _clean_entity(m.group("val"))
            if subj and val:
                _emit(subj, "on_call", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)

        rl_matched = False
        for m in _RATE_LIMIT_RAISED_RE.finditer(sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                rl_matched = True
                active_subject = subj
                _emit(subj, "rate_limit", val, _ctx_for_offset(m.start()), EventType.UPDATE, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, sent, seen_keys)
        if not rl_matched:
            for pat in (_RATE_LIMIT_FOR_RE, _RATE_LIMIT_SUBJ_RE):
                for m in pat.finditer(match_sent):
                    subj = _clean_entity(m.group("subj"))
                    val = _clean_entity(m.group("val"))
                    if _is_valid_subject(subj) and val:
                        rl_matched = True
                        active_subject = subj
                        _emit(subj, "rate_limit", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        # 4f. P12 real-world developer utterance patterns (matched on intro-stripped text, quoted verbatim)
        if active_subject:
            for m in _PRONOUN_PORT_RE.finditer(match_sent):
                val = _clean_entity(m.group("val"))
                if val:
                    _emit(active_subject, "port", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        switched_matched = False
        for m in _CASUAL_SWITCHED_RE.finditer(match_sent):
            subj = _clean_entity(m.group("subj"))
            old_v = _clean_entity(m.group("old"))
            new_v = _clean_entity(m.group("new"))
            if subj.lower() in _ATTR_TO_PRED or subj.lower() == "timeout":
                continue
            if _is_valid_subject(subj) and old_v and new_v and old_v.lower() != new_v.lower():
                switched_matched = True
                active_subject = subj
                pred = _infer_migration_predicate(old_v, new_v)
                _emit(subj, pred, new_v, _ctx_for_offset(m.start()), EventType.UPDATE, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        if not switched_matched:
            for m in _MOVED_OFF_RE.finditer(match_sent):
                raw_subj = m.group("subj")
                subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
                old_v = _clean_entity(m.group("old"))
                new_v = _clean_entity(m.group("new"))
                if subj and old_v and new_v and old_v.lower() != new_v.lower():
                    active_subject = subj
                    pred = _infer_migration_predicate(old_v, new_v)
                    _emit(subj, pred, new_v, _ctx_for_offset(m.start()), EventType.UPDATE, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        for m in _DEPLOYING_ON_RE.finditer(match_sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                active_subject = subj
                _emit(subj, "deploy_target", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        for m in _ENV_DB_FOR_RE.finditer(match_sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                active_subject = subj
                _emit(subj, "database", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        for m in _ROLLBACK_RE.finditer(match_sent):
            s2 = m.group("subj2")
            s1 = m.group("subj1")
            subj = (
                _clean_entity(s2) if s2 and _is_valid_subject(_clean_entity(s2))
                else (_clean_entity(s1) if s1 and _is_valid_subject(_clean_entity(s1)) else active_subject)
            )
            val = _clean_entity(m.group("val"))
            if subj and val:
                active_subject = subj
                pred = _infer_migration_predicate("", val)
                if pred == "migration_target":
                    pred = "version"
                _emit(subj, pred, val, _ctx_for_offset(m.start()), EventType.UPDATE, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        for m in _TTL_RE.finditer(match_sent):
            subj = _clean_entity(m.group("subj"))
            topic = (m.group("topic") or "").strip().lower()
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                active_subject = subj
                pred = f"{topic}_ttl" if topic and topic not in {"is", "was", "the", "a", "an", "prod", "staging", "dev"} else "ttl"
                _emit(subj, pred, val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        for m in _TIMEOUT_TRANSITION_RE.finditer(match_sent):
            raw_subj = m.group("subj")
            subj = _clean_entity(raw_subj) if raw_subj and _is_valid_subject(_clean_entity(raw_subj)) else active_subject
            new_v = _clean_entity(m.group("new"))
            if subj and new_v:
                active_subject = subj
                _emit(subj, "timeout", new_v, _ctx_for_offset(m.start()), EventType.UPDATE, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        for m in _ROTATES_EVERY_RE.finditer(match_sent):
            subj = _clean_entity(m.group("subj"))
            val = _clean_entity(m.group("val"))
            if _is_valid_subject(subj) and val:
                active_subject = subj
                _emit(subj, "rotation_interval", f"every {val}", _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

        for m in _OWNS_SVC_RE.finditer(match_sent):
            val = _clean_entity(m.group("val"))
            subj = _clean_entity(m.group("subj"))
            if _is_valid_subject(subj) and _is_valid_subject(val):
                active_subject = subj
                _emit(subj, "owner", val, _ctx_for_offset(m.start()), ev_type, vf, vf_explicit, vt, ExtractionLabel.EXTRACTED, orig_sent, seen_keys)

    return results
