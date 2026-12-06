"""Env example files. Records variable NAMES only; the quote stops at '='."""
from __future__ import annotations

import re

from memorymesh.scan.model import Finding, ScanCtx

_ENV_FILES = {".env.example", ".env.sample", ".env.template", ".env.dist"}
_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=")


def is_env_example(relpath: str) -> bool:
    return relpath in _ENV_FILES


def scan_env_example(text: str, ctx: ScanCtx) -> list:
    out = []
    for no, raw in enumerate(text.splitlines(), 1):
        m = _LINE.match(raw)
        if m:
            out.append(Finding(f"env:{m.group(1)}", "env_var_declared", "true", m.group(0).strip(), no))
    return out
