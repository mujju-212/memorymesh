"""requirements*.txt and Python version pin files."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from memorymesh.scan.model import MAX_QUOTE, Finding, ScanCtx, dep_subject, parse_requirement

_REQ_FILE = re.compile(r"^requirements([-_.][A-Za-z0-9_.-]+)?\.txt$")


def is_requirements_file(relpath: str) -> bool:
    p = PurePosixPath(relpath)
    if len(p.parts) == 1:
        return bool(_REQ_FILE.match(p.name))
    return len(p.parts) == 2 and p.parts[0] in ("requirements", "requirement") and p.name.endswith(".txt")


def _group(relpath: str) -> str:
    p = PurePosixPath(relpath)
    if len(p.parts) == 2:
        stem = p.stem
    else:
        m = _REQ_FILE.match(p.name)
        stem = (m.group(1) or "").lstrip("-_.") if m else ""
    return re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-") or "main"


def scan_requirements(text: str, ctx: ScanCtx) -> list:
    group = _group(ctx.relpath)
    out = []
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith(("#", "-")):
            continue
        line = re.split(r"\s+--hash=", line)[0].rstrip("\\ ").strip()
        parsed = parse_requirement(line)
        if parsed is None:
            continue
        name, spec = parsed
        quote = re.split(r"[ @;]", line)[0] if spec == "direct-reference" else line
        out.append(Finding(dep_subject(group, name), "requirements_spec", spec,
                           quote[:MAX_QUOTE], no))
    return out


_VERSION = re.compile(r"^[0-9]+(\.[0-9]+)*[A-Za-z0-9.+-]*$")


def is_python_version_file(relpath: str) -> bool:
    return relpath in (".python-version", "runtime.txt")


def scan_python_version(text: str, ctx: ScanCtx) -> list:
    for no, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        version = re.sub(r"^python[-@ ]?", "", line, flags=re.I).strip()
        if _VERSION.match(version):
            return [Finding("", "python_version_pin", version, line[:MAX_QUOTE], no)]
        return []
    return []
