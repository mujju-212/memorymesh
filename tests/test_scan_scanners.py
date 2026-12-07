"""Tests for individual deterministic scanners."""
from __future__ import annotations

import pytest

from memorymesh.scan.model import ScanCtx, ScanError
from memorymesh.scan.scanners import scanners_for
from memorymesh.scan.scanners.ci import (
    is_makefile,
    is_workflow,
    scan_github_actions,
    scan_makefile,
)
from memorymesh.scan.scanners.docker import (
    is_compose,
    is_dockerfile,
    scan_compose,
    scan_dockerfile,
)
from memorymesh.scan.scanners.env_example import is_env_example, scan_env_example
from memorymesh.scan.scanners.pyproject import scan_pyproject
from memorymesh.scan.scanners.requirements import (
    is_python_version_file,
    is_requirements_file,
    scan_python_version,
    scan_requirements,
)


def _map(findings):
    return {(f.local, f.predicate): f.value for f in findings}


def test_pyproject_pep621_and_poetry():
    text = """
[build-system]
build-backend = "hatchling.build"

[project]
name = "billing-api"
version = "0.4.2"
requires-python = ">=3.11"
license = {text = "MIT"}
dependencies = ["fastapi>=0.110", "pydantic_settings>=2.0"]

[project.optional-dependencies]
dev = ["pytest>=8.0"]

[dependency-groups]
lint = ["ruff>=0.4"]

[project.scripts]
serve = "billing.cli:main"

[tool.ruff]
line-length = 100
"""
    findings = scan_pyproject(text, ScanCtx("billing", "pyproject.toml"))
    m = _map(findings)
    assert m[("", "project_name")] == "billing-api"
    assert m[("", "project_version")] == "0.4.2"
    assert m[("", "python_requires")] == ">=3.11"
    assert m[("", "license")] == "MIT"
    assert m[("", "build_backend")] == "hatchling.build"
    assert m[("dep.main:fastapi", "dependency_spec")] == ">=0.110"
    assert m[("dep.main:pydantic-settings", "dependency_spec")] == ">=2.0"
    assert m[("dep.dev:pytest", "dependency_spec")] == ">=8.0"
    assert m[("dep.lint:ruff", "dependency_spec")] == ">=0.4"
    assert m[("script:serve", "entrypoint")] == "billing.cli:main"
    assert m[("tool:ruff", "tool_configured")] == "true"
    for f in findings:
        assert f.quote in text


def test_pyproject_dynamic_version_skipped_and_invalid_toml_raises():
    text = """
[project]
name = "dyn"
dynamic = ["version"]
version = "should-ignore"
"""
    m = _map(scan_pyproject(text, ScanCtx("dyn", "pyproject.toml")))
    assert ("", "project_name") in m
    assert ("", "project_version") not in m

    with pytest.raises(ScanError):
        scan_pyproject("[project\nbroken", ScanCtx("dyn", "pyproject.toml"))


def test_requirements_and_python_version_files():
    assert is_requirements_file("requirements.txt")
    assert is_requirements_file("requirements-dev.txt")
    assert is_requirements_file("requirements/dev.txt")
    assert is_requirements_file("backend/requirements.txt")
    assert is_requirements_file("backend/requirements/prod.txt")
    assert not is_requirements_file("docs/requirements.txt")

    req_txt = (
        "-r base.txt\n"
        "# comment\n"
        "Flask==3.0.2 --hash=sha256:abcd\n"
        "private-pkg @ https://user:pw@repo.internal/pkg.tgz\n"
    )
    m = _map(scan_requirements(req_txt, ScanCtx("api", "requirements-dev.txt")))
    assert m[("dep.dev:flask", "requirements_spec")] == "==3.0.2"
    assert m[("dep.dev:private-pkg", "requirements_spec")] == "direct-reference"
    assert all("pw" not in f.quote for f in scan_requirements(req_txt, ScanCtx("api", "requirements-dev.txt")))

    assert is_python_version_file(".python-version")
    assert is_python_version_file("runtime.txt")
    pv = scan_python_version("python-3.12.4\n", ScanCtx("api", "runtime.txt"))
    assert _map(pv) == {("", "python_version_pin"): "3.12.4"}


def test_dockerfile_and_compose_use_base_loader_semantics():
    assert is_dockerfile("Dockerfile")
    assert is_dockerfile("deploy/worker.Dockerfile")
    assert is_dockerfile("backend/docker/images/csharp.Dockerfile")
    assert is_dockerfile("backend/docker/images/python.Dockerfile")
    assert not is_dockerfile("src/app/Dockerfile")
    assert not is_dockerfile("docs/docker/Dockerfile")

    df = (
        "FROM python:3.12-slim AS builder\n"
        "FROM builder AS runtime\n"
        "EXPOSE 8000 8443/tcp # api\n"
    )
    df_findings = scan_dockerfile(df, ScanCtx("api", "Dockerfile"))
    df_map = _map(df_findings)
    assert df_map[("dockerfile:Dockerfile", "docker_base_image")] == "python:3.12-slim"
    ports = {f.value for f in df_findings if f.predicate == "exposes_port"}
    assert ports == {"8000", "8443/tcp"}

    assert is_compose("compose.yml")
    compose = (
        "services:\n"
        "  web:\n"
        "    image: nginx:1.25\n"
        "    ports:\n"
        "      - 22:22\n"
        "      - published: 8080\n"
        "        target: 80\n"
        "  worker:\n"
        "    image: ${CUSTOM_IMAGE}\n"
    )
    cf = scan_compose(compose, ScanCtx("api", "compose.yml"))
    cm = _map(cf)
    assert cm[("compose:web", "compose_image")] == "nginx:1.25"
    assert ("compose:worker", "compose_image") not in cm
    pub_ports = {f.value for f in cf if f.predicate == "publishes_port"}
    # BaseLoader keeps '22:22' as a string instead of YAML 1.1 sexagesimal int.
    assert pub_ports == {"22:22", "8080:80"}

    with pytest.raises(ScanError):
        scan_compose("services: [unclosed", ScanCtx("api", "compose.yml"))


def test_github_actions_and_makefile_and_env_example():
    assert is_workflow(".github/workflows/test.yml")
    assert not is_workflow(".github/workflows/nested/test.yml")
    wf = """
jobs:
  test:
    strategy:
      matrix:
        python-version: [3.9, 3.10, "3.12"]
    steps:
      - uses: actions/checkout@v4
      - run: |
          # comment
          pytest -q --maxfail=1
"""
    wf_findings = scan_github_actions(wf, ScanCtx("api", ".github/workflows/test.yml"))
    wm = _map(wf_findings)
    subj = "ci:github-actions/test"
    assert wm[(subj, "ci_configured")] == "true"
    assert wm[(subj, "ci_python_matrix")] == "3.9,3.10,3.12"
    assert wm[(subj, "ci_test_command")] == "pytest -q --maxfail=1"

    assert is_makefile("Makefile")
    mk = (
        ".PHONY: test custom\n"
        "test:\n"
        "\t@pytest tests/unit\n"
        "custom:\n"
        "\techo ignored\n"
    )
    mk_map = _map(scan_makefile(mk, ScanCtx("api", "Makefile")))
    assert mk_map == {("make:test", "make_target_command"): "pytest tests/unit"}

    assert is_env_example(".env.example")
    assert not is_env_example(".env")
    env_text = "DATABASE_URL=postgres://user:pass@localhost/db\nexport API_KEY=changeme\n"
    env_findings = scan_env_example(env_text, ScanCtx("api", ".env.example"))
    assert _map(env_findings) == {
        ("env:DATABASE_URL", "env_var_declared"): "true",
        ("env:API_KEY", "env_var_declared"): "true",
    }
    assert all("pass" not in f.quote and "changeme" not in f.quote for f in env_findings)

    assert [s.name for s in scanners_for("pyproject.toml")] == ["pyproject"]
