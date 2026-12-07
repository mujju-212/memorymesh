"""Engine seam: turns findings into episodes + claims, and ends vanished facts."""
from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Protocol, Sequence

from memorymesh.scan.model import Finding
from memorymesh.scan.runner import FileScan, episode_text
from memorymesh.scope import qualify

SCANNER_AGENT_ID = "scanner@memorymesh"

ENGINE_PARAMS = {
    "add_episode": {
        "required": ("raw_text", "agent_id", "source_class", "occurred_at"),
        "source_keys": ("source_id", "source_ref"),
    },
    "remember": {
        "required": (
            "subject",
            "predicate",
            "value",
            "quote",
            "episode_id",
            "agent_id",
            "source_class",
            "valid_from",
        ),
        "source_keys": (),
    },
    "retract_episode": {
        "required": ("episode_id", "reason"),
        "source_keys": (),
    },
}


class GatewayMismatch(RuntimeError):
    """Raised when the MemoryMesh engine API or predicate schema rejects scanner output."""


def open_engine(db_path: str | Path):
    """Construct the concrete MemoryMesh engine."""
    from memorymesh.core.engine import MemoryMesh

    return MemoryMesh(str(db_path))


def _inspect_params(fn: Any) -> tuple[set[str], bool, inspect.Signature]:
    sig = inspect.signature(fn)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    names = {
        name
        for name, p in sig.parameters.items()
        if p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    return names, has_var_kw, sig


def _role_for(source_class: str) -> str:
    return "TOOL_OUTPUT" if source_class in ("VERIFIED_TOOL", "SYSTEM_OF_RECORD") else "DOCUMENT"


def _extract_id(obj: Any) -> str:
    if isinstance(obj, str):
        return obj
    keys = ("episode_id", "event_id", "id")
    if isinstance(obj, dict):
        for k in keys:
            if isinstance(obj.get(k), str):
                return obj[k]
    for k in keys:
        val = getattr(obj, k, None)
        if isinstance(val, str):
            return val
    raise GatewayMismatch(
        "add_episode() returned an unexpected value; update _extract_id in memorymesh/scan/emit.py"
    )


@dataclass(frozen=True)
class EmitItem:
    finding: Finding
    valid_from: str
    event_type: str = "STATE"
    polarity: bool = True
    depends_on: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class EmitResult:
    relpath: str = ""
    scanner_name: str = ""
    scanner_version: str = ""
    sha256: str = ""
    size: int = 0
    episode_id: Optional[str] = None
    claim_ids: tuple[str, ...] = ()
    claims_written: int = 0
    duplicates: int = 0
    claims_ok: int = 0
    claims_rejected: list[str] = field(default_factory=list)
    accepted: tuple[tuple[Finding, str], ...] = ()


EmitReceipt = EmitResult


class Gateway(Protocol):
    def emit_file(self, project_id: str, fs: FileScan) -> EmitResult: ...
    def emit_items(
        self,
        *,
        project_id: str,
        relpath: str,
        source_class: str,
        occurred_at: str,
        items: Sequence[tuple[Finding, str] | EmitItem],
        scanner_name: str = "",
        scanner_version: str = "",
        sha256: str = "",
        size: int = 0,
    ) -> EmitResult: ...
    def retract(self, *, episode_id: str, reason: str) -> None: ...
    def dispute_count(self) -> Optional[int]: ...


class MemoryMeshGateway:
    """Single seam between deterministic scanners and MemoryMesh."""

    def __init__(self, mesh: Any, agent_id: str = SCANNER_AGENT_ID):
        self.mesh = mesh
        self.agent_id = agent_id
        self._ep_params: set[str] = set()
        self._ep_kw = False
        self._rem_params: set[str] = set()
        self._rem_kw = False
        self.verify()

    @classmethod
    def open(cls, db_path: str | Path) -> "MemoryMeshGateway":
        return cls(open_engine(db_path))

    def close(self) -> None:
        close_fn = getattr(self.mesh, "close", None)
        if callable(close_fn):
            close_fn()

    def verify(self) -> None:
        self._ep_params, self._ep_kw = self._check_method("add_episode")
        self._rem_params, self._rem_kw = self._check_method("remember")

    def _check_method(self, name: str) -> tuple[set[str], bool]:
        fn = getattr(self.mesh, name, None)
        if not callable(fn):
            raise GatewayMismatch(
                f"engine {type(self.mesh).__name__!r} has no callable {name!r}; "
                "update memorymesh/scan/emit.py"
            )
        names, has_var_kw, sig = _inspect_params(fn)
        spec = ENGINE_PARAMS[name]
        missing: list[str] = []
        if not has_var_kw:
            missing = [req for req in spec["required"] if req not in names]
            source_keys = spec["source_keys"]
            if source_keys and not any(k in names for k in source_keys):
                missing.append("/".join(source_keys))
        if missing:
            raise GatewayMismatch(
                f"{type(self.mesh).__name__}.{name}{sig} is missing expected parameter(s) "
                f"{missing}; update memorymesh/scan/emit.py"
            )
        return names, has_var_kw

    def emit_items(
        self,
        *,
        project_id: str,
        relpath: str,
        source_class: str,
        occurred_at: str,
        items: Sequence[tuple[Finding, str] | EmitItem],
        scanner_name: str = "",
        scanner_version: str = "",
        sha256: str = "",
        size: int = 0,
    ) -> EmitResult:
        """Emit a single quote-only episode plus one claim per item."""
        if not items:
            return EmitResult(
                relpath=relpath,
                scanner_name=scanner_name,
                scanner_version=scanner_version,
                sha256=sha256,
                size=size,
            )

        norm_items: list[EmitItem] = [
            it if isinstance(it, EmitItem) else EmitItem(finding=it[0], valid_from=it[1])
            for it in items
        ]

        src = f"file:{project_id}/{relpath}"
        role = _role_for(source_class)
        raw_text = episode_text(relpath, [it.finding for it in norm_items])

        ep_kwargs: dict[str, Any] = {
            "raw_text": raw_text,
            "agent_id": self.agent_id,
            "source_class": source_class,
            "occurred_at": occurred_at,
        }
        if "source_id" in self._ep_params:
            ep_kwargs["source_id"] = src
        if "source_ref" in self._ep_params:
            ep_kwargs["source_ref"] = src
        if "role" in self._ep_params:
            ep_kwargs["role"] = role

        try:
            episode_id = _extract_id(self.mesh.add_episode(**ep_kwargs))
        except GatewayMismatch:
            raise
        except Exception as exc:
            raise GatewayMismatch(
                f"add_episode failed for {relpath}: {exc}; check memorymesh/scan/emit.py"
            ) from exc

        claim_ids: list[str] = []
        accepted: list[tuple[Finding, str]] = []
        rejected: list[str] = []
        duplicates = 0
        ext_ver = f"{scanner_name}-v{scanner_version}" if scanner_name else "scanner-v1"

        for it in norm_items:
            f = it.finding
            valid_from = it.valid_from
            subject = qualify("project", project_id, f.local)
            rem_kwargs: dict[str, Any] = {
                "subject": subject,
                "predicate": f.predicate,
                "value": f.value,
                "quote": f.quote,
                "episode_id": episode_id,
                "agent_id": self.agent_id,
                "source_class": source_class,
                "valid_from": valid_from,
            }
            if "source_id" in self._rem_params:
                rem_kwargs["source_id"] = src
            if "role" in self._rem_params:
                rem_kwargs["role"] = role
            if "extractor_version" in self._rem_params:
                rem_kwargs["extractor_version"] = ext_ver
            if "evidence_basis" in self._rem_params:
                rem_kwargs["evidence_basis"] = "OBSERVED"
            if "event_type" in self._rem_params:
                rem_kwargs["event_type"] = it.event_type
            if "polarity" in self._rem_params and not it.polarity:
                rem_kwargs["polarity"] = False
            if "depends_on" in self._rem_params and it.depends_on:
                rem_kwargs["depends_on"] = list(it.depends_on)
            if "occurred_at" in self._rem_params:
                rem_kwargs["occurred_at"] = valid_from

            try:
                res = self.mesh.remember(**rem_kwargs)
            except (KeyError, TypeError, ValueError) as exc:
                raise GatewayMismatch(
                    f"remember failed for {relpath} ({subject} {f.predicate}={f.value!r}): "
                    f"{exc}; check config/predicates.yaml and memorymesh/scan/emit.py"
                ) from exc
            except Exception as exc:
                rejected.append(f"{subject} {f.predicate}: {type(exc).__name__}: {exc}")
                continue

            accepted.append((f, valid_from))
            if isinstance(res, dict):
                if res.get("claim_id"):
                    claim_ids.append(str(res["claim_id"]))
                if res.get("duplicate"):
                    duplicates += 1

        return EmitResult(
            relpath=relpath,
            scanner_name=scanner_name,
            scanner_version=scanner_version,
            sha256=sha256,
            size=size,
            episode_id=episode_id,
            claim_ids=tuple(claim_ids),
            claims_written=len(claim_ids),
            duplicates=duplicates,
            claims_ok=len(accepted),
            claims_rejected=rejected,
            accepted=tuple(accepted),
        )

    def emit_file(self, project_id: str, fs: FileScan) -> EmitResult:
        return self.emit_items(
            project_id=project_id,
            relpath=fs.relpath,
            source_class=fs.source_class,
            occurred_at=fs.valid_from,
            items=[(f, fs.valid_from) for f in fs.findings],
            scanner_name=fs.scanner_name,
            scanner_version=fs.scanner_version,
            sha256=fs.sha256,
            size=fs.size,
        )

    def retract(self, *, episode_id: str, reason: str) -> None:
        """Retract an episode whose facts disappeared from the source file."""
        names, _ = self._check_method("retract_episode")
        kwargs: dict[str, Any] = {
            "episode_id": episode_id,
            "reason": f"{self.agent_id}: {reason}" if "agent_id" not in names else reason,
        }
        # Test doubles accept `agent_id`; real `MemoryMesh.retract_episode` checks
        # `can_resolve(retracted_by)` and defaults `retracted_by="admin@local"`,
        # keeping `scanner@memorymesh` at `can_resolve: false`.
        if "agent_id" in names:
            kwargs["agent_id"] = self.agent_id
        self.mesh.retract_episode(**kwargs)

    def dispute_count(self) -> Optional[int]:
        fn = getattr(self.mesh, "list_disputes", None)
        if not callable(fn):
            return None
        try:
            d = fn()
        except Exception:
            return None
        if isinstance(d, dict) and isinstance(d.get("disputes"), list):
            return len(d["disputes"])
        if isinstance(d, (list, tuple)):
            return len(d)
        return None
