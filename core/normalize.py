"""Value normalization, comparison relations, and condition evaluation (PRD §4.6 & §8.1)."""

from __future__ import annotations

import re
from typing import Any, Literal

ValueRelation = Literal["EQUIVALENT", "REFINEMENT", "EXCLUSIVE"]

_TIME_UNITS_TO_SECONDS: dict[str, float] = {
    "ns": 1e-9,
    "us": 1e-6,
    "µs": 1e-6,
    "ms": 1e-3,
    "s": 1.0,
    "sec": 1.0,
    "secs": 1.0,
    "second": 1.0,
    "seconds": 1.0,
    "m": 60.0,
    "min": 60.0,
    "mins": 60.0,
    "minute": 60.0,
    "minutes": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "hrs": 3600.0,
    "hour": 3600.0,
    "hours": 3600.0,
}

_SEMVER_RE = re.compile(r"^v?(\d+(?:\.\d+)*)$", re.IGNORECASE)
_QTY_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*([a-zA-Zµ]+)?\s*$")


def parse_semver(raw: str) -> tuple[int, ...]:
    s = raw.strip()
    m = _SEMVER_RE.match(s)
    if not m:
        raise ValueError(f"Invalid semver: {raw!r}")
    return tuple(int(part) for part in m.group(1).split("."))


def parse_quantity_seconds(raw: str) -> float:
    m = _QTY_RE.match(str(raw))
    if not m:
        raise ValueError(f"Invalid quantity: {raw!r}")
    num = float(m.group(1))
    unit = (m.group(2) or "s").lower()
    if unit not in _TIME_UNITS_TO_SECONDS:
        raise ValueError(f"Unsupported quantity unit: {unit!r}")
    return round(num * _TIME_UNITS_TO_SECONDS[unit], 12)


def parse_bool(raw: str | bool) -> bool:
    if isinstance(raw, bool):
        return raw
    s = str(raw).strip().lower()
    if s in {"true", "1", "yes", "on", "enabled"}:
        return True
    if s in {"false", "0", "no", "off", "disabled"}:
        return False
    raise ValueError(f"Invalid bool: {raw!r}")


def normalize_value(raw: Any, value_type: str) -> str:
    """Canonical string representation for storage and equality checks."""
    text = str(raw).strip()
    if value_type == "semver":
        try:
            parts = parse_semver(text)
            return ".".join(str(p) for p in parts)
        except ValueError:
            return text.lower()
    if value_type == "int":
        try:
            return str(int(text))
        except ValueError:
            return text.lower()
    if value_type == "quantity":
        try:
            sec = parse_quantity_seconds(text)
            # Clean canonical representation e.g. 0.2s
            return f"{sec:g}s"
        except ValueError:
            return text.lower()
    if value_type == "bool":
        try:
            return "true" if parse_bool(text) else "false"
        except ValueError:
            return text.lower()
    return " ".join(text.lower().split())


def compare_values(new_raw: Any, old_raw: Any, value_type: str) -> ValueRelation:
    """Compare new value against existing value per PRD §4.6."""
    if value_type == "semver":
        try:
            new_t = parse_semver(str(new_raw))
            old_t = parse_semver(str(old_raw))
        except ValueError:
            return "EQUIVALENT" if str(new_raw).strip().lower() == str(old_raw).strip().lower() else "EXCLUSIVE"

        if new_t == old_t:
            return "EQUIVALENT"
        # New is more precise prefix of old: e.g. 3.12 -> 3.12.4
        if len(new_t) > len(old_t) and new_t[: len(old_t)] == old_t:
            return "REFINEMENT"
        # New is coarser prefix of old: e.g. 3.12 vs existing 3.12.4
        if len(new_t) < len(old_t) and old_t[: len(new_t)] == new_t:
            return "EQUIVALENT"
        return "EXCLUSIVE"

    new_norm = normalize_value(new_raw, value_type)
    old_norm = normalize_value(old_raw, value_type)
    if new_norm == old_norm:
        return "EQUIVALENT"
    return "EXCLUSIVE"


def _normalize_op(op: str) -> str:
    mapping = {
        "==": "eq",
        "=": "eq",
        "!=": "ne",
        "<": "lt",
        "<=": "le",
        ">": "gt",
        ">=": "ge",
    }
    return mapping.get(op, op)


def eval_condition(actual_raw: Any, op: str, target_raw: Any, value_type: str) -> bool:
    """Evaluate condition at the precision of the target constraint (PRD §8.1)."""
    op_norm = _normalize_op(op)

    if op_norm == "in":
        items = target_raw if isinstance(target_raw, (list, tuple, set)) else [str(target_raw)]
        return any(compare_values(actual_raw, item, value_type) == "EQUIVALENT" for item in items)

    if value_type == "semver":
        actual_t = parse_semver(str(actual_raw))
        target_t = parse_semver(str(target_raw))
        if op_norm in {"gt", "lt", "eq", "ne"}:
            # Pad shorter tuple with zeros so == and != are exact logical complements
            # and e.g. 3.10.4 > 3.10, 3.10.4 != 3.10 are True while 3.10.4 == 3.10 is False
            max_len = max(len(actual_t), len(target_t))
            a_pad = actual_t + (0,) * (max_len - len(actual_t))
            t_pad = target_t + (0,) * (max_len - len(target_t))
            return _apply_cmp(a_pad, t_pad, op_norm)
        # Keep target-precision prefix semantics for ==, <=, >= (PRD §8.1)
        prec = len(target_t)
        actual_cmp = actual_t[:prec] if len(actual_t) >= prec else actual_t + (0,) * (prec - len(actual_t))
        return _apply_cmp(actual_cmp, target_t, op_norm)

    if value_type == "int":
        return _apply_cmp(int(str(actual_raw).strip()), int(str(target_raw).strip()), op_norm)

    if value_type == "quantity":
        return _apply_cmp(parse_quantity_seconds(str(actual_raw)), parse_quantity_seconds(str(target_raw)), op_norm)

    if value_type == "bool":
        a_b = parse_bool(actual_raw)
        t_b = parse_bool(target_raw)
        if op_norm == "eq":
            return a_b == t_b
        if op_norm == "ne":
            return a_b != t_b
        raise ValueError(f"Unsupported bool op: {op}")

    a_s = normalize_value(actual_raw, "string")
    t_s = normalize_value(target_raw, "string")
    return _apply_cmp(a_s, t_s, op_norm)


def _apply_cmp(a: Any, b: Any, op_norm: str) -> bool:
    if op_norm == "eq":
        return a == b
    if op_norm == "ne":
        return a != b
    if op_norm == "lt":
        return a < b
    if op_norm == "le":
        return a <= b
    if op_norm == "gt":
        return a > b
    if op_norm == "ge":
        return a >= b
    raise ValueError(f"Unsupported operator: {op_norm}")
