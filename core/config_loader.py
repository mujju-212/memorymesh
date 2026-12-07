"""Policy configuration loader and version hashing (PRD §4.1, §4.4, §6.1, §7.1)."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from memorymesh.core.hashing import compute_policy_version

DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@dataclass(frozen=True)
class PolicyConfig:
    trust: dict[str, Any]
    predicates: dict[str, Any]
    aliases: dict[str, Any]
    sources: dict[str, Any]
    agents: dict[str, Any]
    policy_version: str
    raw_bundle: dict[str, Any] = field(repr=False)

    @property
    def tau(self) -> float:
        return float(self.trust["parameters"]["tau"])

    @property
    def tau_auth(self) -> float:
        return float(self.trust["parameters"]["tau_auth"])

    @property
    def epsilon_time_hours(self) -> float:
        return float(self.trust["parameters"]["epsilon_time_hours"])

    @property
    def echo_window_hours(self) -> float:
        return float(self.trust["parameters"]["echo_window_hours"])

    @property
    def max_rejected_per_agent(self) -> int:
        return int(self.trust["parameters"].get("max_rejected_per_agent", 50))

    @property
    def strict_predicates(self) -> bool:
        import os

        env_val = os.environ.get("MEMORYMESH_STRICT_PREDICATES")
        if env_val is not None:
            return env_val.strip().lower() in {"1", "true", "yes", "on"}
        return bool(self.trust["parameters"].get("strict_predicates", False))


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@lru_cache(maxsize=8)
def _load_bundle_cached(base_str: str) -> tuple[dict[str, Any], str]:
    base = Path(base_str)
    trust = _load_yaml(base / "trust.yaml")
    predicates = _load_yaml(base / "predicates.yaml")
    aliases = _load_yaml(base / "aliases.yaml")
    sources = _load_yaml(base / "sources.yaml")
    agents = _load_yaml(base / "agents.yaml")
    bundle = {
        "trust": trust,
        "predicates": predicates,
        "aliases": aliases,
        "sources": sources,
        "agents": agents,
    }
    return bundle, compute_policy_version(bundle)


def load_policy_config(config_dir: Path | str | None = None) -> PolicyConfig:
    """Load all YAML policy files and compute authoritative policy_version hash."""
    base = Path(config_dir) if config_dir else DEFAULT_CONFIG_DIR
    cached_bundle, pver = _load_bundle_cached(str(base.resolve()))
    bundle = copy.deepcopy(cached_bundle)
    return PolicyConfig(
        trust=bundle["trust"],
        predicates=bundle["predicates"],
        aliases=bundle["aliases"],
        sources=bundle["sources"],
        agents=bundle["agents"],
        policy_version=pver,
        raw_bundle=bundle,
    )
