"""`memorymesh doctor` — health diagnostics for DB, agent trust, MCP wiring, hooks, embeddings, and sync."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import shutil
import sqlite3
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from memorymesh.core.config_loader import load_policy_config
from memorymesh.sync.auto import resolve_hub_config
from memorymesh.workspace import find_workspace, global_home_dir, resolve_runtime_db_path

LOCAL_HARNESS_AGENTS = (
    "claude-code@local",
    "codex@local",
    "codex-cli@local",
    "cursor@local",
    "antigravity@local",
    "gemini-cli@local",
    "windsurf@local",
    "vscode@local",
    "opencode@local",
    "zed@local",
    "cline@local",
)


@dataclass
class CheckResult:
    name: str
    status: str  # "ok" | "warn" | "fail"
    summary: str
    details: dict[str, Any] = field(default_factory=dict)
    hint: str | None = None


def _resolve_db_candidate(target: Path, db_override: str | None) -> tuple[Path | None, str]:
    if db_override:
        return Path(db_override).expanduser().resolve(), "flag"
    env_db = os.environ.get("MEMORYMESH_DB")
    if env_db:
        return Path(env_db).expanduser().resolve(), "env"
    ws = find_workspace(target)
    if ws is not None:
        return Path(resolve_runtime_db_path(None, ws)).expanduser().resolve(), "workspace"
    global_db = global_home_dir() / "memory.db"
    if global_db.is_file():
        return global_db, "global"
    return None, "none"


def _check_database(target: Path, db_override: str | None) -> CheckResult:
    db_path, source = _resolve_db_candidate(target, db_override)
    if db_path is None:
        return CheckResult(
            name="database",
            status="warn",
            summary="No MemoryMesh database found for this directory or global home",
            details={"source": source, "db_path": None},
            hint="Run `memorymesh init` in your project directory to create a workspace DB.",
        )
    if not db_path.is_file():
        return CheckResult(
            name="database",
            status="warn",
            summary=f"Database path does not exist yet: {db_path}",
            details={"source": source, "db_path": str(db_path), "exists": False},
            hint="Run `memorymesh init` to initialize the database.",
        )
    try:
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
            journal_mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            active_facts = 0
            total_episodes = 0
            open_disputes = 0
            if "facts" in tables:
                active_facts = conn.execute(
                    "SELECT COUNT(*) FROM facts WHERE status='ACTIVE'"
                ).fetchone()[0]
                open_disputes = conn.execute(
                    "SELECT COUNT(DISTINCT entity_id || '|' || predicate) FROM facts WHERE status='DISPUTED'"
                ).fetchone()[0]
            if "events" in tables:
                total_episodes = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE kind='EPISODE'"
                ).fetchone()[0]
        finally:
            conn.close()
    except Exception as exc:
        return CheckResult(
            name="database",
            status="fail",
            summary=f"Database unreadable: {type(exc).__name__}: {exc}",
            details={"source": source, "db_path": str(db_path)},
            hint="Check file permissions or restore from a healthy backup.",
        )

    ok_integrity = str(integrity).lower() == "ok"
    wal_ok = str(journal_mode).lower() == "wal"
    status = "ok" if ok_integrity else "fail"
    summary = (
        f"SQLite healthy ({active_facts} active facts, {total_episodes} episodes, "
        f"{open_disputes} open disputes, journal={journal_mode})"
        if ok_integrity
        else f"SQLite integrity_check failed: {integrity}"
    )
    hint = None
    if not ok_integrity:
        hint = "Database failed integrity_check; inspect or rebuild from event log."
    elif not wal_ok:
        hint = "Consider enabling WAL mode (PRAGMA journal_mode=WAL) for concurrent MCP + hook access."
    return CheckResult(
        name="database",
        status=status,
        summary=summary,
        details={
            "source": source,
            "db_path": str(db_path),
            "integrity": integrity,
            "journal_mode": journal_mode,
            "active_facts": active_facts,
            "episodes": total_episodes,
            "open_disputes": open_disputes,
        },
        hint=hint,
    )


def _check_agent_trust(agent_override: str | None) -> CheckResult:
    agent_id = (
        agent_override
        or os.environ.get("MEMORYMESH_AGENT_ID")
        or "claude-code@local"
    )
    try:
        cfg = load_policy_config()
        raw_agents = cfg.agents or {}
        agents_map: dict[str, Any] = raw_agents.get("agents", raw_agents) if isinstance(raw_agents, dict) else {}
    except Exception as exc:
        return CheckResult(
            name="agent_trust",
            status="fail",
            summary=f"Failed to load config/agents.yaml: {type(exc).__name__}: {exc}",
            details={"agent_id": agent_id},
        )

    entry = agents_map.get(agent_id)
    missing_local = [a for a in LOCAL_HARNESS_AGENTS if a not in agents_map]
    if entry is None:
        return CheckResult(
            name="agent_trust",
            status="fail",
            summary=f"Agent '{agent_id}' is NOT registered in config/agents.yaml",
            details={
                "agent_id": agent_id,
                "registered": False,
                "missing_local_agents": missing_local,
                "registered_count": len(agents_map),
            },
            hint=f"Register '{agent_id}' in config/agents.yaml or set MEMORYMESH_AGENT_ID to a registered agent.",
        )

    max_trust = entry.get("max_trust") if isinstance(entry, dict) else getattr(entry, "max_trust", None)
    allowed_sc = entry.get("allowed_source_classes") if isinstance(entry, dict) else getattr(entry, "allowed_source_classes", [])
    can_resolve = entry.get("can_resolve") if isinstance(entry, dict) else getattr(entry, "can_resolve", False)
    status = "warn" if missing_local else "ok"
    summary = (
        f"Agent '{agent_id}' registered (max_trust={max_trust}, can_resolve={bool(can_resolve)})"
        + (f"; {len(missing_local)} default @local agent(s) missing" if missing_local else "")
    )
    return CheckResult(
        name="agent_trust",
        status=status,
        summary=summary,
        details={
            "agent_id": agent_id,
            "registered": True,
            "max_trust": max_trust,
            "allowed_source_classes": list(allowed_sc or []),
            "can_resolve": bool(can_resolve),
            "missing_local_agents": missing_local,
            "registered_count": len(agents_map),
        },
        hint=(
            f"Add missing @local agents to config/agents.yaml: {', '.join(missing_local)}"
            if missing_local
            else None
        ),
    )


def _command_exists(cmd: str | None) -> bool:
    if not cmd or not isinstance(cmd, str):
        return False
    if Path(cmd).is_file():
        return True
    if shutil.which(cmd) is not None:
        return True
    if cmd == "python" and shutil.which("python3") is not None:
        return True
    return False


def _extract_command_and_env(srv: Any) -> tuple[str | None, dict[str, Any]]:
    if not isinstance(srv, dict):
        return None, {}
    raw_cmd = srv.get("command")
    env = srv.get("env") or srv.get("environment") or {}
    cmd: str | None = None
    if isinstance(raw_cmd, str):
        cmd = raw_cmd
    elif isinstance(raw_cmd, list) and raw_cmd and isinstance(raw_cmd[0], str):
        cmd = raw_cmd[0]
    elif isinstance(raw_cmd, dict):
        path_val = raw_cmd.get("path")
        if isinstance(path_val, str):
            cmd = path_val
        if isinstance(raw_cmd.get("env"), dict):
            env = raw_cmd["env"]
    return cmd, env if isinstance(env, dict) else {}


def _inspect_json_mcp(path: Path, key: str = "mcpServers") -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        servers = data.get(key) if isinstance(data, dict) else None
        if isinstance(servers, dict) and "memorymesh" in servers:
            srv = servers["memorymesh"]
            cmd, env = _extract_command_and_env(srv)
            profile = env.get("MEMORYMESH_MCP_PROFILE")
            info: dict[str, Any] = {
                "path": str(path),
                "wired": True,
                "profile": profile or "default",
            }
            if cmd is not None:
                info["command"] = cmd
                info["command_ok"] = _command_exists(cmd)
            return info
    except Exception:
        return {"path": str(path), "wired": False, "error": "invalid_json"}
    return None


def _inspect_toml_mcp(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        servers = data.get("mcp_servers") if isinstance(data, dict) else None
        if isinstance(servers, dict) and "memorymesh" in servers:
            srv = servers["memorymesh"]
            cmd, env = _extract_command_and_env(srv)
            profile = env.get("MEMORYMESH_MCP_PROFILE")
            info: dict[str, Any] = {
                "path": str(path),
                "wired": True,
                "profile": profile or "default",
            }
            if cmd is not None:
                info["command"] = cmd
                info["command_ok"] = _command_exists(cmd)
            return info
    except Exception:
        return {"path": str(path), "wired": False, "error": "invalid_toml"}
    return None


def _check_mcp_wiring(target: Path, home: Path) -> CheckResult:
    candidates: list[tuple[str, str, dict[str, Any] | None]] = [
        ("claude-code", "local", _inspect_json_mcp(target / ".mcp.json")),
        ("claude-code", "global", _inspect_json_mcp(home / ".claude.json")),
        ("cursor", "local", _inspect_json_mcp(target / ".cursor" / "mcp.json")),
        ("cursor", "global", _inspect_json_mcp(home / ".cursor" / "mcp.json")),
        ("codex", "local", _inspect_toml_mcp(target / ".codex" / "config.toml")),
        ("codex", "global", _inspect_toml_mcp(home / ".codex" / "config.toml")),
        ("gemini-cli", "local", _inspect_json_mcp(target / ".gemini" / "settings.json")),
        ("gemini-cli", "global", _inspect_json_mcp(home / ".gemini" / "settings.json")),
        ("antigravity", "global", _inspect_json_mcp(home / ".gemini" / "config" / "mcp_config.json")),
        ("windsurf", "global", _inspect_json_mcp(home / ".codeium" / "windsurf" / "mcp_config.json")),
        ("vscode", "local", _inspect_json_mcp(target / ".vscode" / "mcp.json", key="servers")),
        ("vscode", "global", _inspect_json_mcp(home / ".config" / "Code" / "User" / "mcp.json", key="servers")),
        ("opencode", "local", _inspect_json_mcp(target / "opencode.json", key="mcp")),
        ("opencode", "global", _inspect_json_mcp(home / ".config" / "opencode" / "opencode.json", key="mcp")),
        ("zed", "local", _inspect_json_mcp(target / ".zed" / "settings.json", key="context_servers")),
        ("zed", "global", _inspect_json_mcp(home / ".config" / "zed" / "settings.json", key="context_servers")),
        ("cline", "global", _inspect_json_mcp(home / ".cline" / "mcp_settings.json")),
    ]
    wired: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    broken_cmds: list[dict[str, Any]] = []
    for harness, scope, info in candidates:
        if not info:
            continue
        if info.get("error"):
            errors.append({"harness": harness, "scope": scope, **info})
        elif info.get("wired"):
            entry = {"harness": harness, "scope": scope, **info}
            wired.append(entry)
            if info.get("command_ok") is False:
                broken_cmds.append(entry)

    if errors:
        err_labels = [f"{e['harness']}({e['scope']}:{e['path']})" for e in errors]
        return CheckResult(
            name="mcp_wiring",
            status="fail",
            summary=f"Invalid MCP config file(s): {', '.join(err_labels)}",
            details={"wired": wired, "errors": errors, "broken_commands": broken_cmds},
            hint="Fix the malformed JSON/TOML syntax in the listed MCP config file(s).",
        )

    if broken_cmds:
        bad_labels = [f"{b['harness']}({b['scope']}:{b['command']})" for b in broken_cmds]
        return CheckResult(
            name="mcp_wiring",
            status="fail",
            summary=f"MCP config points to missing command executable(s): {', '.join(bad_labels)}",
            details={"wired": wired, "errors": [], "broken_commands": broken_cmds},
            hint="Re-run `memorymesh setup <harness> --force-config` to point at a valid Python executable.",
        )

    if not wired:
        return CheckResult(
            name="mcp_wiring",
            status="warn",
            summary="No local or global MCP harness configuration found for memorymesh",
            details={"wired": [], "errors": [], "broken_commands": []},
            hint="Run `memorymesh setup claude-code` (or cursor, codex, gemini-cli, windsurf, antigravity, vscode, opencode, zed, cline) to wire MCP.",
        )

    labels = [f"{w['harness']}({w['scope']}:{w['profile']})" for w in wired]
    return CheckResult(
        name="mcp_wiring",
        status="ok",
        summary=f"MCP wired in {len(wired)} config(s): {', '.join(labels)}",
        details={"wired": wired, "errors": [], "broken_commands": []},
    )


def _hook_events(settings_path: Path, event_names: tuple[str, ...]) -> list[str]:
    if not settings_path.is_file():
        return []
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
        hooks = data.get("hooks") if isinstance(data, dict) else None
        if not isinstance(hooks, dict):
            return []
        found: list[str] = []
        for event_name in event_names:
            entries = hooks.get(event_name)
            if isinstance(entries, list) and any(
                "memorymesh" in json.dumps(e).lower() for e in entries
            ):
                found.append(event_name)
        return found
    except Exception:
        return []


def _claude_hook_events(settings_path: Path) -> list[str]:
    return _hook_events(settings_path, ("SessionStart", "PreCompact", "Stop"))


def _gemini_hook_events(settings_path: Path) -> list[str]:
    return _hook_events(settings_path, ("SessionStart", "PreCompress", "SessionEnd"))


def _git_hook_installed(target: Path, hook_name: str) -> bool:
    hook_path = target / ".git" / "hooks" / hook_name
    if not hook_path.is_file():
        return False
    try:
        return "memorymesh" in hook_path.read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False


def _has_claude_mcp_wiring(target: Path, home: Path) -> bool:
    for p in (target / ".mcp.json", home / ".claude.json"):
        info = _inspect_json_mcp(p)
        if info and info.get("wired"):
            return True
    return False


def _has_gemini_mcp_wiring(target: Path, home: Path) -> bool:
    for p in (target / ".gemini" / "settings.json", home / ".gemini" / "settings.json"):
        info = _inspect_json_mcp(p)
        if info and info.get("wired"):
            return True
    return False


def _check_hooks(target: Path, home: Path) -> CheckResult:
    local_claude = _claude_hook_events(target / ".claude" / "settings.local.json")
    global_claude = _claude_hook_events(home / ".claude" / "settings.json")
    local_gemini = _gemini_hook_events(target / ".gemini" / "settings.json")
    global_gemini = _gemini_hook_events(home / ".gemini" / "settings.json")
    git_post_commit = _git_hook_installed(target, "post-commit")
    git_post_merge = _git_hook_installed(target, "post-merge")
    git_post_checkout = _git_hook_installed(target, "post-checkout")
    git_hooks_installed = [
        name
        for name, ok in (
            ("post-commit", git_post_commit),
            ("post-merge", git_post_merge),
            ("post-checkout", git_post_checkout),
        )
        if ok
    ]

    claude_wired = _has_claude_mcp_wiring(target, home)
    gemini_wired = _has_gemini_mcp_wiring(target, home)
    active_events = sorted(set(local_claude) | set(global_claude))
    active_gemini_events = sorted(set(local_gemini) | set(global_gemini))
    expected = {"SessionStart", "PreCompact", "Stop"}
    expected_gemini = {"SessionStart", "PreCompress", "SessionEnd"}
    missing = sorted(expected - set(active_events)) if claude_wired else []
    missing_gemini = sorted(expected_gemini - set(active_gemini_events)) if gemini_wired else []

    details = {
        "claude_local": local_claude,
        "claude_global": global_claude,
        "claude_mcp_wired": claude_wired,
        "gemini_local": local_gemini,
        "gemini_global": global_gemini,
        "gemini_mcp_wired": gemini_wired,
        "git_post_commit": git_post_commit,
        "git_post_merge": git_post_merge,
        "git_post_checkout": git_post_checkout,
        "git_hooks_installed": git_hooks_installed,
        "missing_claude_events": missing,
        "missing_gemini_events": missing_gemini,
    }

    if not active_events and not active_gemini_events and not git_hooks_installed:
        if claude_wired or gemini_wired:
            return CheckResult(
                name="hooks",
                status="warn",
                summary="No lifecycle hooks or git hooks detected",
                details=details,
                hint="Run `memorymesh setup claude-code` (or `gemini-cli`) and `memorymesh hooks install` to enable auto-brief/capture/sync.",
            )
        return CheckResult(
            name="hooks",
            status="warn",
            summary="No git hooks detected (post-commit, post-merge, post-checkout)",
            details=details,
            hint="Run `memorymesh hooks install` to enable automatic updates on git events.",
        )

    status = "ok" if (not missing and not missing_gemini) else "warn"
    parts: list[str] = []
    if active_events:
        parts.append(f"Claude hooks: {', '.join(active_events)}")
    if active_gemini_events:
        parts.append(f"Gemini hooks: {', '.join(active_gemini_events)}")
    if git_hooks_installed:
        parts.append(f"git hooks: {', '.join(git_hooks_installed)} installed")
    if missing:
        parts.append(f"missing Claude: {', '.join(missing)}")
    if missing_gemini:
        parts.append(f"missing Gemini: {', '.join(missing_gemini)}")
    hints: list[str] = []
    if missing:
        hints.append("Re-run `memorymesh setup claude-code` to install missing lifecycle hooks.")
    if missing_gemini:
        hints.append("Re-run `memorymesh setup gemini-cli` to install missing lifecycle hooks.")
    return CheckResult(
        name="hooks",
        status=status,
        summary="; ".join(parts),
        details=details,
        hint=" ".join(hints) if hints else None,
    )


def _check_embeddings() -> CheckResult:
    has_fastembed = importlib.util.find_spec("fastembed") is not None
    backend = "HashedNgramEmbedder"
    onnx_active = False
    if has_fastembed:
        try:
            from memorymesh.search.embeddings import OnnxEmbedder  # noqa: F401

            backend = "OnnxEmbedder (fastembed)"
            onnx_active = True
        except Exception:
            backend = "HashedNgramEmbedder"
            onnx_active = False

    if onnx_active:
        return CheckResult(
            name="embeddings",
            status="ok",
            summary=f"Real ONNX embeddings active ({backend})",
            details={"fastembed_installed": True, "onnx_active": True, "backend": backend},
        )
    return CheckResult(
        name="embeddings",
        status="warn",
        summary=f"Using lexical fallback ({backend}); fastembed ONNX embeddings not installed",
        details={"fastembed_installed": has_fastembed, "onnx_active": False, "backend": backend},
        hint="Install ONNX embeddings with `pip install 'memorymesh[search]'` for semantic recall.",
    )


def _check_sync(target: Path) -> CheckResult:
    ws = find_workspace(target)
    mm_dir = ws.mm_dir if ws is not None else (target / ".memorymesh" if (target / ".memorymesh").is_dir() else None)
    auto_disabled = os.environ.get("MEMORYMESH_AUTO_SYNC", "").strip().lower() in {"0", "false", "no", "off"}
    hub_url, token = resolve_hub_config(mm_dir)
    if not hub_url and auto_disabled:
        raw_url = os.environ.get("MEMORYMESH_HUB_URL", "").strip() or None
        if raw_url:
            return CheckResult(
                name="sync",
                status="warn",
                summary=f"Hub configured ({raw_url}) but MEMORYMESH_AUTO_SYNC is disabled",
                details={"configured": True, "hub_url": raw_url, "auto_sync_enabled": False, "has_token": bool(os.environ.get("MEMORYMESH_HUB_TOKEN"))},
                hint="Unset MEMORYMESH_AUTO_SYNC=0 to re-enable automatic Hub sync.",
            )
    if not hub_url:
        return CheckResult(
            name="sync",
            status="ok",
            summary="Local-only mode (MEMORYMESH_HUB_URL not configured)",
            details={"configured": False, "auto_sync_enabled": not auto_disabled, "has_token": False},
        )
    return CheckResult(
        name="sync",
        status="ok",
        summary=f"Hub configured ({hub_url}, auto_sync=on, token={'set' if token else 'none'})",
        details={
            "configured": True,
            "hub_url": hub_url,
            "auto_sync_enabled": True,
            "has_token": bool(token),
        },
    )


def run_doctor(
    path: str | Path | None = None,
    *,
    db_path: str | None = None,
    agent_id: str | None = None,
    home_override: Path | None = None,
) -> dict[str, Any]:
    target = Path(path or ".").expanduser().resolve()
    home = (home_override or Path.home()).expanduser().resolve()

    if not target.exists() or not target.is_dir():
        err_check = CheckResult(
            name="target",
            status="fail",
            summary=f"Target directory does not exist: {target}",
            details={"target": str(target), "exists": target.exists(), "is_dir": target.is_dir()},
            hint="Pass an existing project directory path to `memorymesh doctor <path>`.",
        )
        return {
            "ok": False,
            "status": "fail",
            "target": str(target),
            "counts": {"ok": 0, "warn": 0, "fail": 1},
            "checks": [asdict(err_check)],
        }

    checks = [
        _check_database(target, db_path),
        _check_agent_trust(agent_id),
        _check_mcp_wiring(target, home),
        _check_hooks(target, home),
        _check_embeddings(),
        _check_sync(target),
    ]
    counts = {
        "ok": sum(1 for c in checks if c.status == "ok"),
        "warn": sum(1 for c in checks if c.status == "warn"),
        "fail": sum(1 for c in checks if c.status == "fail"),
    }
    overall = "fail" if counts["fail"] else ("warn" if counts["warn"] else "ok")
    return {
        "ok": counts["fail"] == 0,
        "status": overall,
        "target": str(target),
        "counts": counts,
        "checks": [asdict(c) for c in checks],
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    report = run_doctor(
        path=getattr(args, "path", "."),
        db_path=getattr(args, "db", None),
        agent_id=getattr(args, "agent", None),
    )
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2))
    else:
        icons = {"ok": "[OK]  ", "warn": "[WARN]", "fail": "[FAIL]"}
        print(f"MemoryMesh Doctor — {report['target']}")
        for chk in report["checks"]:
            print(f"  {icons[chk['status']]} {chk['name']:<12} {chk['summary']}")
            if chk.get("hint"):
                print(f"         hint: {chk['hint']}")
        c = report["counts"]
        print(f"Summary: {c['ok']} ok, {c['warn']} warn, {c['fail']} fail")

    strict = bool(getattr(args, "strict", False))
    if report["counts"]["fail"] > 0:
        return 1
    if strict and report["counts"]["warn"] > 0:
        return 1
    return 0


def register_doctor_command(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "doctor",
        help="Verify DB health, agent trust, MCP wiring, hooks, ONNX embeddings, and sync status",
    )
    p.add_argument("path", nargs="?", default=".", help="Project root path (default: '.')")
    p.add_argument("--db", default=None, help="Explicit SQLite database path")
    p.add_argument("--agent", default=None, help="Agent ID to verify against config/agents.yaml")
    p.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    p.add_argument("--strict", action="store_true", help="Exit non-zero on warnings as well as failures")
    p.set_defaults(func=cmd_doctor)
