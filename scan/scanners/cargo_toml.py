"""Cargo.toml manifest scanner (package metadata, Rust edition/MSRV, dependencies)."""
from __future__ import annotations

import re
import tomllib
from pathlib import PurePosixPath
from typing import Any

from memorymesh.scan.model import (
    Out,
    ScanCtx,
    ScanError,
    canon_name,
    dep_subject,
    first_quote,
    locate_key,
    locate_section,
)

_SUB_RE = re.compile(r"[^a-z0-9]+")

_DEP_TABLES: tuple[tuple[str, str], ...] = (
    ("dependencies", "cargo"),
    ("dev-dependencies", "cargo-dev"),
    ("build-dependencies", "cargo-build"),
)


_EXCLUDED_DIRS = {"node_modules", "tests", "fixtures", "docs", "examples"}


def is_cargo_toml(relpath: str) -> bool:
    """Match root `Cargo.toml` or monorepo `<subdir>/Cargo.toml` up to depth 4."""
    p = PurePosixPath(relpath.replace("\\", "/"))
    if p.name != "Cargo.toml" or len(p.parts) > 3:
        return False
    return not any(part.lower() in _EXCLUDED_DIRS for part in p.parts[:-1])


def _format_dep_spec(spec: Any) -> str | None:
    if isinstance(spec, str):
        val = spec.strip()
        return val or None
    if isinstance(spec, dict):
        if isinstance(spec.get("version"), str) and spec["version"].strip():
            return spec["version"].strip()
        if spec.get("workspace") is True:
            return "workspace"
        if isinstance(spec.get("path"), str) and spec["path"].strip():
            return f"path:{spec['path'].strip()}"
        if isinstance(spec.get("git"), str) and spec["git"].strip():
            git = spec["git"].strip()
            for ref_key in ("tag", "branch", "rev"):
                if isinstance(spec.get(ref_key), str) and spec[ref_key].strip():
                    return f"git:{git}@{spec[ref_key].strip()}"
            return f"git:{git}"
    return None


def scan_cargo_toml(text: str, ctx: ScanCtx) -> list:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ScanError(f"invalid TOML: {exc}") from exc

    p = PurePosixPath(ctx.relpath.replace("\\", "/"))
    is_sub = len(p.parts) >= 2
    sub_prefix = _SUB_RE.sub("-", "-".join(p.parts[:-1]).lower()).strip("-") if is_sub else ""

    def _grp(base: str) -> str:
        return f"{sub_prefix}-{base}" if sub_prefix else base

    def _subj(local: str) -> str:
        return f"{sub_prefix}:{local}" if sub_prefix and local else (sub_prefix if sub_prefix else local)

    out = Out()
    pkg = data.get("package")
    if isinstance(pkg, dict):
        name = pkg.get("name")
        if isinstance(name, str) and not is_sub:
            out.add("", "project_name", name, first_quote(locate_key(text, "package", "name"), locate_section(text, "package")))
        version = pkg.get("version")
        if isinstance(version, str) and not is_sub:
            out.add("", "project_version", version, first_quote(locate_key(text, "package", "version"), locate_section(text, "package")))
        lic = pkg.get("license")
        if isinstance(lic, str) and not is_sub:
            out.add("", "license", lic, first_quote(locate_key(text, "package", "license"), locate_section(text, "package")))
        edition = pkg.get("edition")
        if isinstance(edition, str):
            out.add(_subj("") if is_sub else "", "rust_edition", edition, first_quote(locate_key(text, "package", "edition"), locate_section(text, "package")))
        msrv = pkg.get("rust-version")
        if isinstance(msrv, str):
            out.add(_subj("") if is_sub else "", "rust_requires", msrv, first_quote(locate_key(text, "package", "rust-version"), locate_section(text, "package")))

    for section, group_base in _DEP_TABLES:
        deps = data.get(section)
        if not isinstance(deps, dict):
            continue
        for dep_name, raw_spec in deps.items():
            spec = _format_dep_spec(raw_spec)
            if spec is None:
                continue
            hit = first_quote(locate_key(text, section, dep_name), locate_section(text, section))
            out.add(dep_subject(_grp(group_base), canon_name(dep_name)), "dependency_spec", spec, hit)

    ws = data.get("workspace")
    ws_deps = ws.get("dependencies") if isinstance(ws, dict) else None
    if isinstance(ws_deps, dict):
        for dep_name, raw_spec in ws_deps.items():
            spec = _format_dep_spec(raw_spec)
            if spec is None:
                continue
            hit = first_quote(
                locate_key(text, "workspace.dependencies", dep_name),
                locate_section(text, "workspace.dependencies"),
            )
            out.add(dep_subject(_grp("cargo-workspace"), canon_name(dep_name)), "dependency_spec", spec, hit)

    return out
