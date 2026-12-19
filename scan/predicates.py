"""Predicates emitted by scanners. Register these in config/predicates.yaml."""
from __future__ import annotations

# name -> (cardinality, meaning). "single" = exclusive value per subject.
PREDICATES: dict[str, tuple[str, str]] = {
    "project_name":        ("single", "package name declared in pyproject"),
    "project_version":     ("single", "static version declared in pyproject"),
    "python_requires":     ("single", "supported Python range (requires-python / poetry)"),
    "build_backend":       ("single", "PEP 517 build backend"),
    "license":             ("single", "license declared in pyproject"),
    "entrypoint":          ("single", "console/gui script target (subject script:<name>)"),
    "tool_configured":     ("single", "tool has a config section (subject tool:<name>), value true"),
    "dependency_spec":     ("single", "declared dependency specifier (subject dep.<group>:<pkg>)"),
    "requirements_spec":   ("single", "specifier in a requirements*.txt file (subject dep.<group>:<pkg>)"),
    "python_version_pin":  ("single", "version pinned by .python-version / runtime.txt"),
    "docker_base_image":   ("single", "final-stage base image of a Dockerfile"),
    "exposes_port":        ("multi",  "EXPOSE'd port of a Dockerfile"),
    "compose_image":       ("single", "image of a compose service"),
    "publishes_port":      ("multi",  "published port of a compose service"),
    "ci_configured":       ("single", "a GitHub Actions workflow exists, value true"),
    "ci_python_matrix":    ("single", "sorted, comma-joined Python versions used in a workflow"),
    "ci_test_command":     ("single", "first test command run by a workflow"),
    "make_target_command": ("single", "first recipe line of a conventional make target"),
    "env_var_declared":    ("single", "env var NAME declared in .env.example (never the value), value true"),
    "go_version":          ("single", "Go language version declared in go.mod"),
    "go_toolchain":        ("single", "Go toolchain version declared in go.mod"),
    "rust_edition":        ("single", "Rust edition declared in Cargo.toml"),
    "rust_requires":       ("single", "Minimum supported Rust version (rust-version) in Cargo.toml"),
}

MULTI_VALUED = frozenset(n for n, (card, _) in PREDICATES.items() if card == "multi")


def catalogue_lines() -> list[str]:
    return [f"{n:<22} {card:<7} {meaning}" for n, (card, meaning) in sorted(PREDICATES.items())]
