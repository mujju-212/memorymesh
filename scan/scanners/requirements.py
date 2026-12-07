"""requirements*.txt and Python version pin files."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from memorymesh.scan.model import MAX_QUOTE, Finding, ScanCtx, dep_subject, parse_requirement

_REQ_FILE = re.compile(r"^requirements([-_.][A-Za-z0-9_.-]+)?\.txt$")


_NON_CODE_DIRS = frozenset({"docs", "doc", "documentation", "examples", "example", "tests", "test", "fixtures", "testdata"})


def is_requirements_file(relpath: str) -> bool:
    p = PurePosixPath(relpath)
    if len(p.parts) == 1:
        return bool(_REQ_FILE.match(p.name))
    if p.parts[0].lower() in _NON_CODE_DIRS:
        return False
    if len(p.parts) == 2:
        if p.parts[0] in ("requirements", "requirement"):
            return p.name.endswith(".txt")
        return bool(_REQ_FILE.match(p.name))
    if len(p.parts) == 3:
        if p.parts[1] in ("requirements", "requirement"):
            return p.name.endswith(".txt")
        return bool(_REQ_FILE.match(p.name))
    return len(p.parts) == 4 and p.parts[2] in ("requirements", "requirement") and p.name.endswith(".txt")


def _group(relpath: str) -> str:
    p = PurePosixPath(relpath)
    if len(p.parts) == 4:
        sub = re.sub(r"[^a-z0-9]+", "-", "-".join(p.parts[:2]).lower()).strip("-")
        stem = re.sub(r"[^a-z0-9]+", "-", p.stem.lower()).strip("-")
        return f"{sub}-{stem}" if sub and stem else (sub or stem or "main")
    if len(p.parts) == 3:
        sub = re.sub(r"[^a-z0-9]+", "-", p.parts[0].lower()).strip("-")
        if p.parts[1] in ("requirements", "requirement"):
            stem = p.stem
        else:
            m = _REQ_FILE.match(p.name)
            stem_raw = (m.group(1) or "").lstrip("-_.") if m else ""
            stem = stem_raw
        stem = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
        return f"{sub}-{stem}" if sub and stem else (sub or stem or "main")
    if len(p.parts) == 2:
        if p.parts[0] in ("requirements", "requirement"):
            stem = p.stem
        else:
            sub = re.sub(r"[^a-z0-9]+", "-", p.parts[0].lower()).strip("-")
            m = _REQ_FILE.match(p.name)
            stem_raw = (m.group(1) or "").lstrip("-_.") if m else ""
            stem = re.sub(r"[^a-z0-9]+", "-", stem_raw.lower()).strip("-")
            return f"{sub}-{stem}" if (sub and stem) else (sub or stem or "main")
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
    p = PurePosixPath(relpath)
    return len(p.parts) <= 2 and p.name in (".python-version", "runtime.txt")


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
