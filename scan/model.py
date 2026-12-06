"""Shared types and text helpers for scanners (pure: no I/O, no database)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

MAX_QUOTE = 300
MAX_VALUE = 300


class ScanError(Exception):
    """A scanner could not understand a file (reported as an issue, never fatal)."""


@dataclass(frozen=True)
class Finding:
    local: str          # subject relative to the project; "" means the project itself
    predicate: str
    value: str
    quote: str          # exact single-line substring of the file
    line: Optional[int] = None


@dataclass(frozen=True)
class ScanCtx:
    project_id: str
    relpath: str        # POSIX path relative to the project root


@dataclass(frozen=True)
class Scanner:
    name: str
    version: str
    source_class: str   # SourceClass member name, e.g. "VERIFIED_TOOL"
    matches: Callable[[str], bool]
    run: Callable[[str, ScanCtx], list]


@dataclass(frozen=True)
class ScanIssue:
    path: str
    scanner: str
    message: str


class Out(list):
    """Finding collector: add() silently skips findings without a quote or value."""

    def add(self, local: str, predicate: str, value, hit) -> None:
        text = str(value).strip()
        if hit is not None and text:
            self.append(Finding(local, predicate, text, hit[1], hit[0]))


# ------------------------------------------------------------ quote locators
_HEADER = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(?:#.*)?$")


def locate(text: str, needle: str, start: int = 1):
    """(line_no, stripped_line) of the first line >= start containing needle's first line."""
    first = next((ln.strip() for ln in needle.splitlines() if ln.strip()), "")
    if not first:
        return None
    for no, line in enumerate(text.splitlines(), 1):
        if no >= start and first in line:
            return no, line.strip()[:MAX_QUOTE]
    return None


def locate_str(text: str, raw: str, start: int = 1):
    """Locate a string literal (either quote style); far more specific than a bare substring."""
    return locate(text, f'"{raw}"', start) or locate(text, f"'{raw}'", start)


def locate_section(text: str, prefix: str):
    for no, line in enumerate(text.splitlines(), 1):
        m = _HEADER.match(line)
        if m and (m.group(1) == prefix or m.group(1).startswith(prefix + ".")):
            return no, line.strip()[:MAX_QUOTE]
    return None


def locate_key(text: str, section: str, key: str):
    pat = re.compile(rf"^\s*{re.escape(key)}\s*=")
    current = ""
    for no, line in enumerate(text.splitlines(), 1):
        m = _HEADER.match(line)
        if m:
            current = m.group(1)
        elif current == section and pat.match(line):
            return no, line.strip()[:MAX_QUOTE]
    return None


def first_quote(*candidates):
    for c in candidates:
        if c is not None:
            return c
    return None


# ------------------------------------------------------------- requirements
_URL_START = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
_REQ = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*)$")
_SPEC_OK = re.compile(r"^[<>=!~,.*+0-9A-Za-z-]*$")


def canon_name(name: str) -> str:
    """PEP 503 normalisation."""
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_requirement(raw: str):
    """-> (canonical_name, spec) or None. Direct URLs become 'direct-reference' so that
    credentials embedded in a URL can never end up in memory."""
    body = raw.split(";", 1)[0].split(" #", 1)[0].strip()
    if not body or body[0] in "-./" or _URL_START.match(body):
        return None
    m = _REQ.match(body)
    if not m:
        return None
    name = canon_name(m.group(1))
    rest = m.group(2).strip()
    if "@" in rest or "://" in rest:
        return name, "direct-reference"
    if rest.startswith("(") and rest.endswith(")"):
        rest = rest[1:-1]
    spec = re.sub(r"\s+", "", rest) or "*"
    return (name, spec) if _SPEC_OK.match(spec) else None


def dep_subject(group: str, name: str) -> str:
    return f"dep.{group}:{name}"
