"""Decision candidates mined from commit messages. Output is advice for the agent, never a claim."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from memorymesh.scan import gitinfo

_DECISION = re.compile(
    r"\b("
    r"switch(?:ed|ing)? to|migrat(?:e|ed|es|ing)|replac(?:e|ed|es|ing)|adopt(?:ed|s|ing)?|"
    r"instead of|deprecat(?:e|ed|es|ing)|drop(?:ped|s|ping)? support|because|decid(?:e|ed|es|ing)"
    r")\b",
    re.I,
)
_BREAKING = re.compile(r"^[a-z]+(\([^)]*\))?!:|BREAKING[ -]CHANGE", re.I | re.M)


@dataclass(frozen=True)
class Commit:
    sha: str
    date: str
    subject: str
    body: str


def parse_log(raw: Optional[str]) -> list[Commit]:
    out: list[Commit] = []
    for rec in (raw or "").split("\x1e"):
        rec = rec.strip("\r\n")
        if not rec.strip():
            continue
        parts = (rec.split("\x1f") + ["", "", "", ""])[:4]
        sha, date, subject, body = (p.strip() for p in parts)
        if sha:
            out.append(Commit(sha, date, subject, body))
    return out


def candidates(commits: Iterable[Commit], scrub: Callable[[str], str]) -> list[dict]:
    out: list[dict] = []
    for c in commits:
        if c.subject.lower().startswith(("merge ", "revert ")):
            continue
        if scrub(c.subject) != c.subject:
            continue
        if _BREAKING.search(c.subject + "\n" + c.body):
            reason = "breaking change"
        else:
            m = _DECISION.search(c.subject)
            if not m:
                continue
            reason = m.group(0).lower()
        out.append(
            {
                "sha": c.sha[:12],
                "date": c.date,
                "subject": c.subject[:200],
                "reason": reason,
            }
        )
    return out


def mine(
    root: Path, since: Optional[str], scrub: Callable[[str], str], limit: int = 200
) -> list[dict]:
    return candidates(parse_log(gitinfo.log_since(root, since, limit)), scrub)
