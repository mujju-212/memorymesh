"""pyproject.toml scanner (PEP 621, PEP 735 dependency-groups, Poetry)."""
from __future__ import annotations

import re
import tomllib
from pathlib import PurePosixPath

from memorymesh.scan.model import (
    Out, ScanCtx, ScanError, canon_name, dep_subject, first_quote, locate_key,
    locate_section, locate_str, parse_requirement,
)

_TOOLS = ("pytest", "ruff", "black", "mypy", "isort", "pylint", "coverage",
          "poetry", "hatch", "pdm", "setuptools", "flit", "uv", "tox")


def _d(value) -> dict:
    return value if isinstance(value, dict) else {}


def _requirements(out, text, items, group, section, key):
    for raw in items if isinstance(items, list) else []:
        if not isinstance(raw, str):
            continue
        parsed = parse_requirement(raw)
        if parsed is None:
            continue
        name, spec = parsed
        fallback = (locate_key(text, section, key), locate_section(text, section))
        hit = first_quote(*fallback) if spec == "direct-reference" else first_quote(
            locate_str(text, raw), *fallback)
        out.add(dep_subject(group, name), "dependency_spec", spec, hit)


def _poetry_table(out, text, table, group, section):
    for raw_name, spec in _d(table).items():
        if raw_name.lower() == "python":
            continue
        if isinstance(spec, str):
            version = spec
        elif isinstance(spec, dict):
            version = spec.get("version", "direct-reference")
        else:
            continue
        if not isinstance(version, str):
            continue
        hit = first_quote(locate_key(text, section, raw_name), locate_section(text, section))
        out.add(dep_subject(group, canon_name(raw_name)), "dependency_spec",
                re.sub(r"\s+", "", version), hit)


def scan_pyproject(text: str, ctx: ScanCtx) -> list:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ScanError(f"invalid TOML: {exc}") from exc

    p = PurePosixPath(ctx.relpath)
    is_sub = len(p.parts) >= 2
    sub_prefix = re.sub(r"[^a-z0-9]+", "-", p.parts[0].lower()).strip("-") if is_sub else ""
    def _grp(base: str) -> str:
        return f"{sub_prefix}-{base}" if sub_prefix else base
    def _subj(local: str) -> str:
        return f"{sub_prefix}:{local}" if sub_prefix and local else (sub_prefix if sub_prefix else local)

    out = Out()
    proj = _d(data.get("project"))
    tool = _d(data.get("tool"))
    poetry = _d(tool.get("poetry"))
    dynamic = proj.get("dynamic") if isinstance(proj.get("dynamic"), list) else []

    name = proj.get("name") or poetry.get("name")
    if isinstance(name, str) and not is_sub:
        out.add("", "project_name", name,
                first_quote(locate_key(text, "project", "name"), locate_key(text, "tool.poetry", "name")))
    version = proj.get("version") if "version" not in dynamic else None
    version = version or poetry.get("version")
    if isinstance(version, str) and not is_sub:
        out.add("", "project_version", version,
                first_quote(locate_key(text, "project", "version"), locate_key(text, "tool.poetry", "version")))

    requires = proj.get("requires-python")
    if isinstance(requires, str):
        out.add(_subj("") if is_sub else "", "python_requires", requires, locate_key(text, "project", "requires-python"))
    else:
        py = _d(poetry.get("dependencies")).get("python")
        if isinstance(py, str):
            out.add(_subj("") if is_sub else "", "python_requires", py, locate_key(text, "tool.poetry.dependencies", "python"))

    lic = proj.get("license")
    lic = lic if isinstance(lic, str) else _d(lic).get("text")
    if isinstance(lic, str) and not is_sub:
        out.add("", "license", lic, locate_key(text, "project", "license"))

    backend = _d(data.get("build-system")).get("build-backend")
    if isinstance(backend, str) and not is_sub:
        out.add("", "build_backend", backend, locate_key(text, "build-system", "build-backend"))

    _requirements(out, text, proj.get("dependencies"), _grp("main"), "project", "dependencies")
    for group, items in _d(proj.get("optional-dependencies")).items():
        _requirements(out, text, items, _grp(canon_name(group)), "project.optional-dependencies", group)
    for group, items in _d(data.get("dependency-groups")).items():
        _requirements(out, text, items, _grp(canon_name(group)), "dependency-groups", group)

    _poetry_table(out, text, poetry.get("dependencies"), _grp("main"), "tool.poetry.dependencies")
    for group, body in _d(poetry.get("group")).items():
        _poetry_table(out, text, _d(body).get("dependencies"), _grp(canon_name(group)),
                      f"tool.poetry.group.{group}.dependencies")
    _poetry_table(out, text, poetry.get("dev-dependencies"), _grp("dev"), "tool.poetry.dev-dependencies")

    for table in ("scripts", "gui-scripts"):
        for script, target in _d(proj.get(table)).items():
            if isinstance(target, str):
                hit = first_quote(locate_key(text, f"project.{table}", script),
                                  locate_section(text, f"project.{table}"))
                out.add(_subj(f"script:{script}"), "entrypoint", target, hit)
    for script, target in _d(poetry.get("scripts")).items():
        if isinstance(target, str):
            hit = first_quote(locate_key(text, "tool.poetry.scripts", script),
                              locate_section(text, "tool.poetry.scripts"))
            out.add(_subj(f"script:{script}"), "entrypoint", target, hit)

    for t in _TOOLS:
        if t in tool:
            out.add(_subj(f"tool:{t}"), "tool_configured", "true", locate_section(text, f"tool.{t}"))
    return list(out)
