"""GitHub Actions workflows and Makefiles."""
from __future__ import annotations

import re
from pathlib import PurePosixPath

import yaml

from memorymesh.scan.model import Finding, MAX_QUOTE, Out, ScanCtx, ScanError, first_quote, locate

_WORKFLOW = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
_TEST_RE = re.compile(r"\b(pytest|tox|nox|unittest)\b")


def is_workflow(relpath: str) -> bool:
    return bool(_WORKFLOW.match(relpath))


def _versions(raw) -> set[str]:
    items = raw if isinstance(raw, list) else raw.splitlines() if isinstance(raw, str) else []
    return {v.strip() for v in items if isinstance(v, str) and v.strip() and "$" not in v}


def _vkey(v: str):
    return ([int(p) if p.isdigit() else 0 for p in re.split(r"[.\-]", v)], v)


def scan_github_actions(text: str, ctx: ScanCtx) -> list:
    try:
        data = yaml.load(text, Loader=yaml.BaseLoader)
    except yaml.YAMLError as exc:
        raise ScanError(f"invalid YAML: {exc}") from exc
    jobs = data.get("jobs") if isinstance(data, dict) else None
    if not isinstance(jobs, dict):
        return []

    local = f"ci:github-actions/{PurePosixPath(ctx.relpath).stem}"
    out = Out()
    out.add(local, "ci_configured", "true", locate(text, "jobs:"))

    versions: set[str] = set()
    commands: list[str] = []
    for job in jobs.values():
        if not isinstance(job, dict):
            continue
        strategy = job.get("strategy")
        matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
        if isinstance(matrix, dict):
            for key in ("python-version", "python_version", "python"):
                versions |= _versions(matrix.get(key))
        steps = job.get("steps")
        for step in steps if isinstance(steps, list) else []:
            if not isinstance(step, dict):
                continue
            uses, with_ = step.get("uses"), step.get("with")
            if isinstance(uses, str) and uses.startswith("actions/setup-python") and isinstance(with_, dict):
                versions |= _versions(with_.get("python-version"))
            run = step.get("run")
            if isinstance(run, str):
                for ln in run.splitlines():
                    ln = ln.strip()
                    if ln and not ln.startswith("#") and _TEST_RE.search(ln):
                        commands.append(ln)

    if versions:
        out.add(local, "ci_python_matrix", ",".join(sorted(versions, key=_vkey)),
                first_quote(locate(text, "python-version"), locate(text, "python_version")))
    if commands:
        out.add(local, "ci_test_command", commands[0][:200], locate(text, commands[0]))
    return list(out)


_TARGETS = {"test", "tests", "lint", "format", "fmt", "build", "run", "dev", "install",
            "check", "typecheck", "docs", "clean", "serve", "migrate", "deploy"}


def is_makefile(relpath: str) -> bool:
    return relpath in ("Makefile", "makefile", "GNUmakefile")


def scan_makefile(text: str, ctx: ScanCtx) -> list:
    lines = text.splitlines()
    out: list[Finding] = []
    seen: set[str] = set()
    for i, raw in enumerate(lines):
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*:(?![=:])", raw)
        if not m or m.group(1) not in _TARGETS or m.group(1) in seen:
            continue
        for j in range(i + 1, len(lines)):
            nxt = lines[j]
            if nxt.strip() == "":
                continue
            if not nxt.startswith("\t"):
                break
            recipe = nxt.strip()
            value = recipe.lstrip("@-+ ").strip()
            if value:
                seen.add(m.group(1))
                out.append(Finding(f"make:{m.group(1)}", "make_target_command",
                                   value[:200], recipe[:MAX_QUOTE], j + 1))
            break
    return out
