"""Scanner registry. Bump a scanner's version whenever its output changes (forces a rescan)."""
from __future__ import annotations

import hashlib
from typing import Sequence

from memorymesh.scan.model import Scanner
from memorymesh.scan.scanners.ci import (
    is_makefile, is_workflow, scan_github_actions, scan_makefile)
from memorymesh.scan.scanners.docker import (
    is_compose, is_dockerfile, scan_compose, scan_dockerfile)
from memorymesh.scan.scanners.cargo_toml import is_cargo_toml, scan_cargo_toml
from memorymesh.scan.scanners.env_example import is_env_example, scan_env_example
from memorymesh.scan.scanners.go_mod import is_go_mod, scan_go_mod
from memorymesh.scan.scanners.package_json import is_package_json, scan_package_json
from memorymesh.scan.scanners.pyproject import scan_pyproject
from memorymesh.scan.scanners.requirements import (
    is_python_version_file, is_requirements_file, scan_python_version, scan_requirements)

SOURCE_CLASS = "VERIFIED_TOOL"

from pathlib import PurePosixPath

_EXCLUDED_DIRS = {"node_modules", "tests", "fixtures", "docs", "examples"}


def _is_pyproject(relpath: str) -> bool:
    p = PurePosixPath(relpath.replace("\\", "/"))
    if p.name != "pyproject.toml" or len(p.parts) > 4:
        return False
    return not any(part.lower() in _EXCLUDED_DIRS for part in p.parts[:-1])


SCANNERS: tuple[Scanner, ...] = (
    Scanner("pyproject", "2", SOURCE_CLASS, _is_pyproject, scan_pyproject),
    Scanner("requirements", "3", SOURCE_CLASS, is_requirements_file, scan_requirements),
    Scanner("python_version", "2", SOURCE_CLASS, is_python_version_file, scan_python_version),
    Scanner("dockerfile", "3", SOURCE_CLASS, is_dockerfile, scan_dockerfile),
    Scanner("compose", "2", SOURCE_CLASS, is_compose, scan_compose),
    Scanner("github_actions", "1", SOURCE_CLASS, is_workflow, scan_github_actions),
    Scanner("makefile", "1", SOURCE_CLASS, is_makefile, scan_makefile),
    Scanner("env_example", "1", SOURCE_CLASS, is_env_example, scan_env_example),
    Scanner("package_json", "2", SOURCE_CLASS, is_package_json, scan_package_json),
    Scanner("go_mod", "1", SOURCE_CLASS, is_go_mod, scan_go_mod),
    Scanner("cargo_toml", "1", SOURCE_CLASS, is_cargo_toml, scan_cargo_toml),
)


def scanners_for(relpath: str, scanners: Sequence[Scanner] = SCANNERS) -> list[Scanner]:
    return [s for s in scanners if s.matches(relpath)]


def scanner_set_version(scanners: Sequence[Scanner] = SCANNERS) -> str:
    joined = "|".join(f"{s.name}={s.version}" for s in scanners)
    return hashlib.sha1(joined.encode()).hexdigest()[:12]
