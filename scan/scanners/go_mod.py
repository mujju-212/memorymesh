"""go.mod manifest scanner (module name, Go version, toolchain, direct dependencies)."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

from memorymesh.scan.model import (
    MAX_QUOTE,
    Out,
    ScanCtx,
    canon_name,
    dep_subject,
)

_SUB_RE = re.compile(r"[^a-z0-9]+")
_INDIRECT_RE = re.compile(r"\bindirect\b")


_EXCLUDED_DIRS = {"node_modules", "tests", "fixtures", "docs", "examples"}


def is_go_mod(relpath: str) -> bool:
    """Match root `go.mod` or monorepo `<subdir>/go.mod` up to depth 4."""
    p = PurePosixPath(relpath.replace("\\", "/"))
    if p.name != "go.mod" or len(p.parts) > 3:
        return False
    return not any(part.lower() in _EXCLUDED_DIRS for part in p.parts[:-1])


def _split_comment(line: str) -> tuple[str, str]:
    """Split a go.mod line into (code, comment), ignoring `//` inside double quotes."""
    in_quotes = False
    escaped = False
    for idx in range(len(line) - 1):
        ch = line[idx]
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quotes:
            escaped = True
            continue
        if ch == '"':
            in_quotes = not in_quotes
            continue
        if not in_quotes and ch == "/" and line[idx + 1] == "/":
            return line[:idx].strip(), line[idx + 2 :].strip()
    return line.strip(), ""


def _unquote(token: str) -> str:
    token = token.strip()
    if len(token) >= 2 and token[0] == '"' and token[-1] == '"':
        return token[1:-1]
    return token


def scan_go_mod(text: str, ctx: ScanCtx) -> list:
    p = PurePosixPath(ctx.relpath.replace("\\", "/"))
    is_sub = len(p.parts) >= 2
    sub_prefix = _SUB_RE.sub("-", "-".join(p.parts[:-1]).lower()).strip("-") if is_sub else ""

    def _grp(base: str) -> str:
        return f"{sub_prefix}-{base}" if sub_prefix else base

    def _subj(local: str) -> str:
        return f"{sub_prefix}:{local}" if sub_prefix and local else (sub_prefix if sub_prefix else local)

    out = Out()
    in_require = False

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        code, comment = _split_comment(raw_line)
        if not code:
            continue

        is_indirect = bool(_INDIRECT_RE.search(comment))
        hit = (lineno, raw_line.strip()[:MAX_QUOTE])

        if in_require:
            if code == ")":
                in_require = False
                continue
            parts = code.split()
            if len(parts) >= 2 and not is_indirect:
                mod = _unquote(parts[0])
                ver = _unquote(parts[1])
                out.add(dep_subject(_grp("go"), canon_name(mod)), "dependency_spec", ver, hit)
            continue

        parts = code.split()
        directive = parts[0]

        if directive == "require":
            if len(parts) >= 2 and parts[1].startswith("("):
                if code.endswith(")"):
                    inner = code[code.index("(") + 1 : code.rindex(")")].strip()
                    inner_parts = inner.split()
                    if len(inner_parts) >= 2 and not is_indirect:
                        mod = _unquote(inner_parts[0])
                        ver = _unquote(inner_parts[1])
                        out.add(dep_subject(_grp("go"), canon_name(mod)), "dependency_spec", ver, hit)
                else:
                    in_require = True
            elif len(parts) >= 3 and not is_indirect:
                mod = _unquote(parts[1])
                ver = _unquote(parts[2])
                out.add(dep_subject(_grp("go"), canon_name(mod)), "dependency_spec", ver, hit)
        elif directive == "module" and len(parts) >= 2:
            if not is_sub:
                out.add("", "project_name", _unquote(parts[1]), hit)
        elif directive == "go" and len(parts) >= 2:
            out.add(_subj("") if is_sub else "", "go_version", _unquote(parts[1]), hit)
        elif directive == "toolchain" and len(parts) >= 2:
            out.add(_subj("") if is_sub else "", "go_toolchain", _unquote(parts[1]), hit)

    return out
