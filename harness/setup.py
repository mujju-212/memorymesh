"""`memorymesh setup <harness>`: configure harness, hooks & MCP."""
from __future__ import annotations

import copy
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from memorymesh.harness.ops import ensure_ready, project_env, run_cli
from memorymesh.locate import LocateError, NoProject, NoWorkspace, locate

HARNESSES = (
    "claude-code",
    "cursor",
    "codex",
    "gemini-cli",
    "windsurf",
    "antigravity",
    "vscode",
    "opencode",
    "zed",
    "cline",
)
SUPPORTED_HARNESSES = HARNESSES
HARNESS_ALIASES: dict[str, str] = {
    "copilot": "vscode",
    "roo": "cline",
}


def resolve_harness(harness: str) -> str:
    """Resolve CLI harness alias to its canonical harness name."""
    return HARNESS_ALIASES.get(harness, harness)
HOOK_MARK = "memorymesh.harness.claude_hook"
PRE_COMPACT_MARK = "memorymesh.capture.hooks.pre_compact"
STOP_MARK = "memorymesh.capture.hooks.stop"
MCP_NAME = "memorymesh"
GITIGNORE_LINES = (
    "hook.log",
    "init-brief-*.md",
    "last_update.json",
    "update-*.lock",
    "*.rerun",
)


def command_line(argv: list[str]) -> str:
    return subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)


def mcp_entry(
    python: str,
    root=None,
    agent_id: str | None = None,
    profile: str | None = None,
) -> dict:
    entry: dict = {"command": python, "args": ["-m", "memorymesh.mcp_server.server"]}
    env: dict[str, str] = {}
    if root:
        env["MEMORYMESH_ROOT"] = str(root)
    if agent_id:
        env["MEMORYMESH_AGENT_ID"] = agent_id
    if profile:
        env["MEMORYMESH_MCP_PROFILE"] = profile
    if env:
        entry["env"] = env
    return entry


def vscode_mcp_entry(
    python: str,
    root=None,
    agent_id: str | None = "vscode@local",
    profile: str | None = "core",
) -> dict:
    return {"type": "stdio", **mcp_entry(python, root=root, agent_id=agent_id, profile=profile)}


def opencode_mcp_entry(
    python: str,
    root=None,
    agent_id: str | None = "opencode@local",
    profile: str | None = "core",
) -> dict:
    entry: dict = {
        "type": "local",
        "command": [python, "-m", "memorymesh.mcp_server.server"],
    }
    env: dict[str, str] = {}
    if root:
        env["MEMORYMESH_ROOT"] = str(root)
    if agent_id:
        env["MEMORYMESH_AGENT_ID"] = agent_id
    if profile:
        env["MEMORYMESH_MCP_PROFILE"] = profile
    if env:
        entry["environment"] = env
    return entry


def zed_mcp_entry(
    python: str,
    root=None,
    agent_id: str | None = "zed@local",
    profile: str | None = "core",
) -> dict:
    cmd: dict = {"path": python, "args": ["-m", "memorymesh.mcp_server.server"]}
    env: dict[str, str] = {}
    if root:
        env["MEMORYMESH_ROOT"] = str(root)
    if agent_id:
        env["MEMORYMESH_AGENT_ID"] = agent_id
    if profile:
        env["MEMORYMESH_MCP_PROFILE"] = profile
    if env:
        cmd["env"] = env
    return {"command": cmd}


def _merge_server_section(
    existing: dict | None,
    section: str,
    entry: dict,
    overwrite: bool = False,
) -> tuple[dict, str]:
    data = copy.deepcopy(existing) if existing else {}
    servers = data.setdefault(section, {})
    cur = servers.get(MCP_NAME)
    if cur is None:
        servers[MCP_NAME] = entry
        return data, "added"
    if cur == entry:
        return data, "unchanged"
    if overwrite:
        servers[MCP_NAME] = entry
        return data, "updated"
    return data, "conflict"


def merge_mcp_json(
    existing: dict | None, entry: dict, overwrite: bool = False
) -> tuple[dict, str]:
    return _merge_server_section(existing, "mcpServers", entry, overwrite=overwrite)


def merge_vscode_mcp_json(
    existing: dict | None, entry: dict, overwrite: bool = False
) -> tuple[dict, str]:
    return _merge_server_section(existing, "servers", entry, overwrite=overwrite)


def merge_opencode_json(
    existing: dict | None, entry: dict, overwrite: bool = False
) -> tuple[dict, str]:
    return _merge_server_section(existing, "mcp", entry, overwrite=overwrite)


def merge_zed_settings(
    existing: dict | None, entry: dict, overwrite: bool = False
) -> tuple[dict, str]:
    return _merge_server_section(existing, "context_servers", entry, overwrite=overwrite)


def merge_claude_settings(
    existing: dict | None,
    command: str,
    timeout: int = 90,
    overwrite: bool = False,
) -> tuple[dict, str, list[str]]:
    data = copy.deepcopy(existing) if existing else {}
    groups = data.setdefault("hooks", {}).setdefault("SessionStart", [])
    warnings: list[str] = []
    for g in groups:
        for h in g.get("hooks", []):
            cmd = h.get("command", "")
            if HOOK_MARK in cmd:
                if cmd == command:
                    return data, "unchanged", warnings
                if overwrite:
                    h["command"], h["timeout"] = command, timeout
                    return data, "updated", warnings
                return data, "conflict", warnings
            if "session_start" in cmd and "memorymesh" in cmd:
                warnings.append(
                    "an older memorymesh session_start hook exists: context may be injected twice"
                )
    groups.append(
        {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    )
    return data, "added", warnings


def _merge_named_claude_hook(
    data: dict,
    event_name: str,
    marker: str,
    command: str,
    timeout: int = 90,
    overwrite: bool = False,
) -> str:
    groups = data.setdefault("hooks", {}).setdefault(event_name, [])
    for g in groups:
        for h in g.get("hooks", []):
            cmd = h.get("command", "")
            if marker in cmd:
                if cmd == command:
                    return "unchanged"
                if overwrite:
                    h["command"], h["timeout"] = command, timeout
                    return "updated"
                return "conflict"
    groups.append(
        {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    )
    return "added"


def merge_claude_lifecycle_hooks(
    existing: dict | None,
    *,
    pre_compact_cmd: str,
    stop_cmd: str,
    timeout: int = 90,
    overwrite: bool = False,
) -> tuple[dict, dict[str, str]]:
    """Idempotently merge PreCompact and Stop auto-capture hooks into Claude settings."""
    data = copy.deepcopy(existing) if existing else {}
    statuses = {
        "PreCompact": _merge_named_claude_hook(
            data, "PreCompact", PRE_COMPACT_MARK, pre_compact_cmd, timeout=timeout, overwrite=overwrite
        ),
        "Stop": _merge_named_claude_hook(
            data, "Stop", STOP_MARK, stop_cmd, timeout=timeout, overwrite=overwrite
        ),
    }
    return data, statuses


def merge_gemini_lifecycle_hooks(
    existing: dict | None,
    *,
    session_start_cmd: str,
    pre_compress_cmd: str,
    session_end_cmd: str,
    timeout: int = 90,
    overwrite: bool = False,
) -> tuple[dict, dict[str, str]]:
    """Idempotently merge SessionStart, PreCompress, and SessionEnd hooks into Gemini settings."""
    data = copy.deepcopy(existing) if existing else {}
    statuses = {
        "SessionStart": _merge_named_claude_hook(
            data, "SessionStart", HOOK_MARK, session_start_cmd, timeout=timeout, overwrite=overwrite
        ),
        "PreCompress": _merge_named_claude_hook(
            data, "PreCompress", PRE_COMPACT_MARK, pre_compress_cmd, timeout=timeout, overwrite=overwrite
        ),
        "SessionEnd": _merge_named_claude_hook(
            data, "SessionEnd", STOP_MARK, session_end_cmd, timeout=timeout, overwrite=overwrite
        ),
    }
    return data, statuses


def render_rules(root, project_id: str | None = None) -> str:
    where = (
        f"Project root: `{root}`"
        + (f"  ·  project id: `{project_id}`" if project_id else "")
        if root
        else ""
    )
    path_arg = (
        f'"{root}"'
        if root
        else "<absolute path of the project you are working in>"
    )
    return f"""# MemoryMesh (project memory)
{where}

1. At the start of a session (skip for trivial single-line edits), call `get_context(path={path_arg})`.
2. If no workspace or scan exists yet, call `init_project(path={path_arg}, create_workspace=true)`.
3. Before refactoring shared files, call `impact(file_path="<target>", path={path_arg})`.
4. Use `remember_note` for durable decisions, gotchas, migrations, or corrections (no mandatory exact quote). Never store secrets, tokens, or credentials.
5. If `recall`, `ask`, or `list_disputes` returns `DISPUTED` or `abstain: true`, surface both values with sources and ask the user to resolve via `memorymesh resolve` or the Web UI.
6. After large dependency, CI, Docker, or config changes, call `update_project(path={path_arg})`.
7. Pass `path` on every MemoryMesh tool call.
"""


def _render_cursor_mdc(root, project_id: str | None = None) -> str:
    frontmatter = (
        "---\n"
        "description: MemoryMesh temporal project memory & code impact rules\n"
        "alwaysApply: true\n"
        "---\n\n"
    )
    return frontmatter + render_rules(root, project_id)


def _strip_yaml_frontmatter(text: str) -> str:
    """Strip a leading YAML frontmatter block (`--- ... ---`) if present."""
    if text.startswith("---\n") or text.startswith("---\r\n"):
        m = re.match(r"^---\r?\n[\s\S]*?\r?\n---\r?\n*", text)
        if m:
            return text[m.end():].lstrip()
    return text


def antigravity_mcp_snippet(
    python: str,
    agent_id: str = "antigravity@laptop",
    profile: str | None = "core",
) -> dict:
    return {"mcpServers": {MCP_NAME: mcp_entry(python, agent_id=agent_id, profile=profile)}}


def windsurf_mcp_snippet(
    python: str,
    agent_id: str = "windsurf@local",
    profile: str | None = "core",
) -> dict:
    return {"mcpServers": {MCP_NAME: mcp_entry(python, agent_id=agent_id, profile=profile)}}


def _read_json(p: Path) -> dict | None:
    if not p.is_file():
        return None
    return json.loads(p.read_text("utf-8") or "{}")


def _write(p: Path, text: str, dry_run: bool, out: list[str]) -> None:
    if dry_run:
        out.append(
            f"[plan] write {p}\n"
            + "\n".join("    " + ln for ln in text.splitlines()[:25])
        )
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_file() and not p.with_name(p.name + ".bak").exists():
        p.with_name(p.name + ".bak").write_text(p.read_text("utf-8"), "utf-8")
    p.write_text(text, "utf-8")
    out.append(f"wrote {p}")


def ensure_gitignore(mm_dir: Path) -> bool:
    gi = mm_dir / ".gitignore"
    cur = gi.read_text("utf-8").splitlines() if gi.is_file() else []
    missing = [ln for ln in GITIGNORE_LINES if ln not in cur]
    if not missing:
        return False
    gi.write_text("\n".join(cur + missing) + "\n", "utf-8")
    return True


def _upsert_marked_block(
    target_path: Path,
    block: str,
    *,
    dry_run: bool = False,
) -> str:
    start_mark = "<!-- memorymesh:start -->"
    end_mark = "<!-- memorymesh:end -->"
    wrapped = f"{start_mark}\n{block.strip()}\n{end_mark}"
    existing = target_path.read_text("utf-8") if target_path.is_file() else ""
    pat = re.compile(rf"{re.escape(start_mark)}[\s\S]*?{re.escape(end_mark)}")
    if pat.search(existing):
        updated = pat.sub(wrapped, existing)
        if updated == existing:
            return "unchanged"
        status = "updated"
    else:
        updated = (existing.rstrip() + "\n\n" + wrapped + "\n") if existing.strip() else (wrapped + "\n")
        status = "added"
    if not dry_run:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(updated, "utf-8")
    return status


def _upsert_memorymesh_note(
    target_path: Path,
    skill_ref: str = "~/.claude/skills/memorymesh/SKILL.md",
    dry_run: bool = False,
) -> str:
    """Add or update MemoryMesh discovery note in a global rules file without touching other rules."""
    block = (
        "# memorymesh\n"
        f"- **memorymesh** (`{skill_ref}`) - Conflict-aware, bi-temporal project memory & code graph (`mcp__memorymesh__*`).\n"
        "Skip for trivial single-line edits. Otherwise call `get_context` before assuming architecture, `impact(file_path=...)` before risky refactors, and `remember_note` for durable decisions or gotchas (no mandatory exact quote)."
    )
    return _upsert_marked_block(target_path, block, dry_run=dry_run)


def _upsert_claude_md(claude_md_path: Path, dry_run: bool = False) -> str:
    """Add or update MemoryMesh discovery note in ~/.claude/CLAUDE.md without touching other rules."""
    return _upsert_memorymesh_note(
        claude_md_path,
        skill_ref="~/.claude/skills/memorymesh/SKILL.md",
        dry_run=dry_run,
    )


def _upsert_agents_md(agents_md_path: Path, root, project_id: str | None, dry_run: bool = False) -> str:
    """Add or update MemoryMesh instructions in project AGENTS.md without clobbering existing rules."""
    return _upsert_marked_block(agents_md_path, render_rules(root, project_id), dry_run=dry_run)


def setup_harness(
    harness: str,
    root,
    *,
    portable: bool = False,
    dry_run: bool = False,
    git_hooks: bool = True,
    overwrite: bool = False,
    rules_path: str | None = None,
    capture_hooks: bool = True,
    full_tools: bool = False,
) -> tuple[int, list[str]]:
    """Wire a project into a supported coding harness."""
    out: list[str] = []
    harness = resolve_harness(harness)
    root = Path(root).resolve()
    python = "python" if portable else sys.executable
    profile = "full" if full_tools else "core"

    try:
        loc = locate(root)
    except (NoWorkspace, NoProject) as e:
        if dry_run:
            out.append(
                f"[plan] create workspace/project at {root} and scan ({e})"
            )
            loc = None
        else:
            r = ensure_ready(root, bootstrap=True, do_update=False)
            out.extend(f"{a}: done" for a in r.actions)
            out.extend(f"NOTE: {n}" for n in r.notes)
            loc = r.loc
            if loc is None:
                out.append(
                    "setup stopped: could not create the workspace/project (see notes)"
                )
                return 1, out
    except LocateError as e:
        return 1, [f"setup stopped: {e}"]

    if loc is not None and not dry_run:
        out.append(
            f"project `{loc.project_id}` in workspace `{loc.ws.workspace_id}`"
        )
        if ensure_gitignore(loc.ws.mm_dir):
            out.append("updated .memorymesh/.gitignore")
        if git_hooks:
            res = run_cli(
                ["hooks", "install"],
                cwd=loc.project_dir,
                env_extra=project_env(loc),
                timeout=30,
            )
            out.append(
                "git hooks: installed"
                if res.ok
                else f"git hooks: NOT installed ({res.tail(200)})"
            )
    elif git_hooks:
        out.append("[plan] install git hooks")

    pid = loc.project_id if loc else None
    pdir = loc.project_dir if loc else root

    if harness == "claude-code":
        mcp_path = pdir / ".mcp.json"
        data, status = merge_mcp_json(
            _read_json(mcp_path),
            mcp_entry(python, root=pdir, agent_id="claude-code@laptop", profile=profile),
            overwrite,
        )
        out.append(f".mcp.json: {status} (profile={profile})")
        if status in ("added", "updated"):
            _write(mcp_path, json.dumps(data, indent=2) + "\n", dry_run, out)
        elif status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )

        cmd = command_line([python, "-m", HOOK_MARK, "session-start"])
        sp = pdir / ".claude" / "settings.local.json"
        sdata, sstatus, warns = merge_claude_settings(
            _read_json(sp), cmd, overwrite=overwrite
        )
        out.append(f".claude/settings.local.json SessionStart hook: {sstatus}")
        out.extend(f"  WARNING: {w}" for w in warns)

        changed_settings = sstatus in ("added", "updated")
        if capture_hooks:
            pre_cmd = command_line([python, "-m", PRE_COMPACT_MARK])
            stop_cmd = command_line([python, "-m", STOP_MARK])
            sdata, lstatuses = merge_claude_lifecycle_hooks(
                sdata,
                pre_compact_cmd=pre_cmd,
                stop_cmd=stop_cmd,
                overwrite=overwrite,
            )
            for ev_name, ev_status in lstatuses.items():
                out.append(f".claude/settings.local.json {ev_name} hook: {ev_status}")
                if ev_status in ("added", "updated"):
                    changed_settings = True
                elif ev_status == "conflict":
                    out.append(
                        f"  an existing {ev_name} memorymesh hook differs; kept it (use --force-config to replace)"
                    )

        if changed_settings:
            _write(sp, json.dumps(sdata, indent=2) + "\n", dry_run, out)
        elif sstatus == "conflict":
            out.append(
                "  an existing memorymesh hook differs; kept it (use --force-config to replace)"
            )
        hook_note = (
            "SessionStart, PreCompact, and Stop hooks are wired."
            if capture_hooks
            else "SessionStart hook is wired (PreCompact/Stop skipped via --no-capture-hooks)."
        )
        out.append(
            f"Next: restart Claude Code in this folder, approve the project MCP server once, "
            f"and open a fresh session. {hook_note}"
        )
    elif harness == "cursor":
        mcp_path = pdir / ".cursor" / "mcp.json"
        data, status = merge_mcp_json(
            _read_json(mcp_path),
            mcp_entry(python, root=pdir, agent_id="cursor@local", profile=profile),
            overwrite,
        )
        out.append(f".cursor/mcp.json: {status} (profile={profile})")
        if status in ("added", "updated"):
            _write(mcp_path, json.dumps(data, indent=2) + "\n", dry_run, out)
        elif status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )
        rp = Path(rules_path) if rules_path else pdir / ".cursor" / "rules" / "memorymesh.mdc"
        _write(rp, _render_cursor_mdc(pdir, pid), dry_run, out)
    elif harness == "codex":
        toml_path = pdir / ".codex" / "config.toml"
        existing_toml = toml_path.read_text("utf-8") if toml_path.is_file() else None
        merged_toml, status = merge_codex_toml(
            existing_toml,
            mcp_entry(python, root=pdir, agent_id="codex@local", profile=profile),
            overwrite=overwrite,
        )
        out.append(f".codex/config.toml: {status} (profile={profile})")
        if status in ("added", "updated"):
            _write(toml_path, merged_toml, dry_run, out)
        elif status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )
        agents_path = Path(rules_path) if rules_path else pdir / "AGENTS.md"
        astatus = _upsert_agents_md(agents_path, pdir, pid, dry_run=dry_run)
        out.append(f"{agents_path.name}: {astatus}")
    elif harness == "gemini-cli":
        mcp_path = pdir / ".gemini" / "settings.json"
        data, status = merge_mcp_json(
            _read_json(mcp_path),
            mcp_entry(python, root=pdir, agent_id="gemini-cli@local", profile=profile),
            overwrite,
        )
        changed = status in ("added", "updated")
        out.append(f".gemini/settings.json: {status} (profile={profile})")
        if status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )
        if capture_hooks:
            ss_cmd = command_line([python, "-m", HOOK_MARK, "session-start", "--bootstrap"])
            pre_cmd = command_line([python, "-m", PRE_COMPACT_MARK])
            stop_cmd = command_line([python, "-m", STOP_MARK])
            data, gstatuses = merge_gemini_lifecycle_hooks(
                data,
                session_start_cmd=ss_cmd,
                pre_compress_cmd=pre_cmd,
                session_end_cmd=stop_cmd,
                overwrite=overwrite,
            )
            for ev_name, ev_status in gstatuses.items():
                out.append(f".gemini/settings.json ({ev_name} hook): {ev_status}")
                if ev_status in ("added", "updated"):
                    changed = True
        if changed:
            _write(mcp_path, json.dumps(data, indent=2) + "\n", dry_run, out)
        gemini_md = Path(rules_path) if rules_path else pdir / "GEMINI.md"
        gstatus = _upsert_agents_md(gemini_md, pdir, pid, dry_run=dry_run)
        out.append(f"{gemini_md.name}: {gstatus}")
    elif harness == "windsurf":
        rp = Path(rules_path) if rules_path else pdir / ".windsurf" / "rules" / "memorymesh.md"
        _write(rp, render_rules(pdir, pid), dry_run, out)
        out.append(
            "Windsurf MCP config is global (~/.codeium/windsurf/mcp_config.json). "
            "Run `memorymesh setup windsurf --global` or add this entry:"
        )
        out.append(json.dumps(windsurf_mcp_snippet(python, profile=profile), indent=2))
    elif harness == "antigravity":
        rp = Path(rules_path) if rules_path else pdir / ".agent" / "rules" / "memorymesh.md"
        _write(rp, render_rules(pdir, pid), dry_run, out)
        out.append(
            "Antigravity MCP config is global (~/.gemini/config/mcp_config.json). "
            "Run `memorymesh setup antigravity --global` or add this entry:"
        )
        out.append(json.dumps(antigravity_mcp_snippet(python, profile=profile), indent=2))
    elif harness == "vscode":
        mcp_path = pdir / ".vscode" / "mcp.json"
        data, status = merge_vscode_mcp_json(
            _read_json(mcp_path),
            vscode_mcp_entry(python, root=pdir, agent_id="vscode@local", profile=profile),
            overwrite,
        )
        out.append(f".vscode/mcp.json: {status} (profile={profile})")
        if status in ("added", "updated"):
            _write(mcp_path, json.dumps(data, indent=2) + "\n", dry_run, out)
        elif status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )
        rp = Path(rules_path) if rules_path else pdir / ".github" / "copilot-instructions.md"
        rstatus = _upsert_marked_block(rp, render_rules(pdir, pid), dry_run=dry_run)
        out.append(f"{rp.name}: {rstatus}")
    elif harness == "opencode":
        mcp_path = pdir / "opencode.json"
        data, status = merge_opencode_json(
            _read_json(mcp_path),
            opencode_mcp_entry(python, root=pdir, agent_id="opencode@local", profile=profile),
            overwrite,
        )
        out.append(f"opencode.json: {status} (profile={profile})")
        if status in ("added", "updated"):
            _write(mcp_path, json.dumps(data, indent=2) + "\n", dry_run, out)
        elif status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )
        agents_path = Path(rules_path) if rules_path else pdir / "AGENTS.md"
        astatus = _upsert_agents_md(agents_path, pdir, pid, dry_run=dry_run)
        out.append(f"{agents_path.name}: {astatus}")
    elif harness == "zed":
        settings_path = pdir / ".zed" / "settings.json"
        data, status = merge_zed_settings(
            _read_json(settings_path),
            zed_mcp_entry(python, root=pdir, agent_id="zed@local", profile=profile),
            overwrite,
        )
        out.append(f".zed/settings.json: {status} (profile={profile})")
        if status in ("added", "updated"):
            _write(settings_path, json.dumps(data, indent=2) + "\n", dry_run, out)
        elif status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )
    elif harness == "cline":
        mcp_path = pdir / ".roo" / "mcp.json"
        data, status = merge_mcp_json(
            _read_json(mcp_path),
            mcp_entry(python, root=pdir, agent_id="cline@local", profile=profile),
            overwrite,
        )
        out.append(f".roo/mcp.json: {status} (profile={profile})")
        if status in ("added", "updated"):
            _write(mcp_path, json.dumps(data, indent=2) + "\n", dry_run, out)
        elif status == "conflict":
            out.append(
                "  an existing 'memorymesh' MCP entry differs; kept it (use --force-config to replace)"
            )
        rp = Path(rules_path) if rules_path else pdir / ".clinerules" / "memorymesh.md"
        _write(rp, render_rules(pdir, pid), dry_run, out)
    else:
        return 2, [f"unknown harness {harness!r}"]
    return 0, out


def _global_destinations(harness: str, home: Path | None = None) -> tuple[Path, Path]:
    harness = resolve_harness(harness)
    h = (home or Path.home()).resolve()
    mapping: dict[str, tuple[Path, Path]] = {
        "claude-code": (
            h / ".claude" / "skills" / "memorymesh" / "SKILL.md",
            h / ".claude.json",
        ),
        "antigravity": (
            h / ".gemini" / "config" / "skills" / "memorymesh" / "SKILL.md",
            h / ".gemini" / "config" / "mcp_config.json",
        ),
        "cursor": (
            h / ".cursor" / "rules" / "memorymesh.mdc",
            h / ".cursor" / "mcp.json",
        ),
        "codex": (
            h / ".codex" / "skills" / "memorymesh" / "SKILL.md",
            h / ".codex" / "config.toml",
        ),
        "gemini-cli": (
            h / ".gemini" / "skills" / "memorymesh" / "SKILL.md",
            h / ".gemini" / "settings.json",
        ),
        "windsurf": (
            h / ".codeium" / "windsurf" / "memories" / "global_rules.md",
            h / ".codeium" / "windsurf" / "mcp_config.json",
        ),
        "vscode": (
            h / ".copilot" / "copilot-instructions.md",
            h / ".config" / "Code" / "User" / "mcp.json",
        ),
        "opencode": (
            h / ".config" / "opencode" / "AGENTS.md",
            h / ".config" / "opencode" / "opencode.json",
        ),
        "zed": (
            h / ".config" / "zed" / "memorymesh.md",
            h / ".config" / "zed" / "settings.json",
        ),
        "cline": (
            h / ".cline" / "rules" / "memorymesh.md",
            h / ".cline" / "mcp_settings.json",
        ),
    }
    if harness not in mapping:
        raise KeyError(harness)
    return mapping[harness]


def _render_codex_mcp_toml(entry: dict) -> str:
    """Render a TOML [mcp_servers.memorymesh] section with valid TOML escaping."""
    lines = [
        f"[{'mcp_servers.' + MCP_NAME}]",
        f"command = {json.dumps(str(entry['command']))}",
        f"args = [{', '.join(json.dumps(str(a)) for a in entry.get('args', []))}]",
    ]
    env = entry.get("env") or {}
    if env:
        lines.append("")
        lines.append(f"[{'mcp_servers.' + MCP_NAME}.env]")
        for k, v in sorted(env.items()):
            lines.append(f"{k} = {json.dumps(str(v))}")
    return "\n".join(lines) + "\n"


def _strip_toml_table(text: str, prefix: str) -> str:
    """Remove TOML table sections matching `[prefix]` or `[prefix.*]` cleanly."""
    out_lines: list[str] = []
    skip = False
    hdr_re = re.compile(r"^\s*\[([^\]]+)\]")
    for ln in text.splitlines():
        m = hdr_re.match(ln)
        if m:
            sec = m.group(1).strip()
            skip = sec == prefix or sec.startswith(prefix + ".")
        if not skip:
            out_lines.append(ln)
    cleaned = "\n".join(out_lines).rstrip()
    return (cleaned + "\n\n") if cleaned else ""


def _ensure_codex_disable_native_memory(text: str) -> tuple[str, bool]:
    """Ensure `disable_on_external_context = true` under `[memories]` without clobbering other keys."""
    hdr_re = re.compile(r"^\s*\[([^\]]+)\]\s*$")
    key_re = re.compile(r"^\s*disable_on_external_context\s*=")
    lines = text.splitlines()
    in_memories = False
    found_memories = False
    found_key = False
    insert_idx: int | None = None
    out: list[str] = []

    for i, ln in enumerate(lines):
        m = hdr_re.match(ln)
        if m:
            sec = m.group(1).strip()
            if in_memories and not found_key:
                out.append("disable_on_external_context = true")
                found_key = True
            in_memories = sec == "memories"
            if in_memories:
                found_memories = True
            out.append(ln)
            continue
        if in_memories and key_re.match(ln):
            out.append("disable_on_external_context = true")
            found_key = True
            continue
        out.append(ln)

    if in_memories and not found_key:
        out.append("disable_on_external_context = true")
        found_key = True

    if not found_memories:
        cleaned = "\n".join(out).rstrip()
        prefix = (cleaned + "\n\n") if cleaned else ""
        updated = prefix + "[memories]\ndisable_on_external_context = true\n"
    else:
        updated = "\n".join(out).rstrip() + "\n"

    return updated, (updated != text)


def merge_codex_toml(
    existing_text: str | None,
    entry: dict,
    overwrite: bool = False,
    *,
    disable_native_memory: bool = False,
) -> tuple[str, str]:
    """Merge `[mcp_servers.memorymesh]` into Codex CLI's `config.toml`."""
    raw = existing_text or ""
    existing_table = None
    if raw.strip():
        try:
            import tomllib

            parsed = tomllib.loads(raw)
            existing_table = (parsed.get("mcp_servers") or {}).get(MCP_NAME)
        except Exception:
            if f"[mcp_servers.{MCP_NAME}]" in raw:
                existing_table = {}
    if existing_table is not None:
        if existing_table == entry:
            status = "unchanged"
            merged = raw
        elif not overwrite:
            status = "conflict"
            merged = raw
        else:
            raw = _strip_toml_table(raw, f"mcp_servers.{MCP_NAME}")
            status = "updated"
            merged = raw + _render_codex_mcp_toml(entry)
    else:
        status = "added"
        if raw.strip():
            raw = raw.rstrip() + "\n\n"
        merged = raw + _render_codex_mcp_toml(entry)

    if disable_native_memory:
        merged, mem_changed = _ensure_codex_disable_native_memory(merged)
        if mem_changed and status == "unchanged":
            status = "updated"
    return merged, status


def install_global_skill(
    harness: str,
    *,
    dry_run: bool = False,
    overwrite: bool = False,
    home_override: Path | None = None,
    capture_hooks: bool = True,
    full_tools: bool = False,
    disable_native_memory: bool = False,
    portable: bool = False,
) -> tuple[int, list[str]]:
    """Initialize central ~/.memorymesh/, install Global SKILL.md, and wire shared global MCP config."""
    from memorymesh.workspace import ensure_global_workspace, global_home_dir

    harness = resolve_harness(harness)
    src = Path(__file__).resolve().parent.parent / "integrations" / "skill" / "SKILL.md"
    if not src.is_file():
        return 2, [f"error: bundled skill template missing at {src}"]
    try:
        skill_dest, mcp_dest = _global_destinations(harness, home=home_override)
    except KeyError:
        return 2, [f"error: unsupported harness {harness!r} for global setup"]

    profile = "full" if full_tools else "core"
    python_cmd = "python" if portable else sys.executable
    mm_home = global_home_dir()
    central_db = mm_home / "memory.db"
    if harness == "vscode":
        entry = vscode_mcp_entry(python_cmd, agent_id="vscode@local", profile=profile)
        entry.setdefault("env", {})["MEMORYMESH_HOME"] = str(mm_home)
    elif harness == "opencode":
        entry = opencode_mcp_entry(python_cmd, agent_id="opencode@local", profile=profile)
        entry.setdefault("environment", {})["MEMORYMESH_HOME"] = str(mm_home)
    elif harness == "zed":
        entry = zed_mcp_entry(python_cmd, agent_id="zed@local", profile=profile)
        entry.setdefault("command", {}).setdefault("env", {})["MEMORYMESH_HOME"] = str(mm_home)
    else:
        entry = mcp_entry(python_cmd, agent_id=f"{harness}@local", profile=profile)
        entry.setdefault("env", {})["MEMORYMESH_HOME"] = str(mm_home)

    content = src.read_text(encoding="utf-8")
    if dry_run:
        return 0, [
            f"[dry-run] Global MemoryMesh setup for '{harness}':",
            f"  central db : {central_db}",
            f"  skill file : {skill_dest} ({len(content)} bytes)",
            f"  mcp config : {mcp_dest} (agent_id={harness}@local, profile={profile})",
        ]

    lines: list[str] = []
    # 1. Ensure central ~/.memorymesh/ workspace exists
    ensure_global_workspace()
    if central_db.is_file():
        lines.append(f"central workspace ready: {central_db}")
    else:
        lines.append(f"central workspace configured: {mm_home}")

    # 2. Write Global Skill / Rules
    if harness in {"windsurf", "vscode", "opencode", "zed", "cline"}:
        ws_status = _upsert_marked_block(
            skill_dest, _strip_yaml_frontmatter(content), dry_run=dry_run
        )
        lines.append(f"global {harness} rules ({ws_status}) -> {skill_dest}")
    else:
        skill_content = content
        if skill_dest.suffix == ".mdc":
            body = _strip_yaml_frontmatter(content)
            skill_content = (
                "---\n"
                "description: MemoryMesh conflict-aware project memory\n"
                "alwaysApply: true\n"
                "---\n\n"
                + body
            )
        if skill_dest.exists() and not overwrite and skill_dest.read_text(encoding="utf-8") != skill_content:
            lines.append(f"skill conflict: {skill_dest} exists (re-run with --force-config to overwrite)")
        else:
            skill_dest.parent.mkdir(parents=True, exist_ok=True)
            skill_dest.write_text(skill_content, encoding="utf-8")
            lines.append(f"installed global skill -> {skill_dest}")

    # 3. Merge Global MCP server entry without clobbering other MCP servers
    if mcp_dest.suffix == ".toml":
        existing_toml = mcp_dest.read_text(encoding="utf-8") if mcp_dest.is_file() else None
        merged_toml, status = merge_codex_toml(
            existing_toml,
            entry,
            overwrite=overwrite,
            disable_native_memory=disable_native_memory,
        )
        if status in {"added", "updated"}:
            mcp_dest.parent.mkdir(parents=True, exist_ok=True)
            mcp_dest.write_text(merged_toml, encoding="utf-8")
    else:
        existing_mcp = None
        if mcp_dest.is_file():
            try:
                existing_mcp = json.loads(mcp_dest.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                existing_mcp = {}
        if harness == "vscode":
            merged, status = merge_vscode_mcp_json(existing_mcp, entry, overwrite=overwrite)
        elif harness == "opencode":
            merged, status = merge_opencode_json(existing_mcp, entry, overwrite=overwrite)
        elif harness == "zed":
            merged, status = merge_zed_settings(existing_mcp, entry, overwrite=overwrite)
        else:
            merged, status = merge_mcp_json(existing_mcp, entry, overwrite=overwrite)
        if status in {"added", "updated"}:
            mcp_dest.parent.mkdir(parents=True, exist_ok=True)
            mcp_dest.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    lines.append(f"global MCP config ({status}, profile={profile}) -> {mcp_dest}")

    h_root = (home_override or Path.home()).resolve()

    # 4. Harness-specific global rules notes & lifecycle hooks
    if harness == "claude-code":
        cmd_status = _upsert_claude_md(h_root / ".claude" / "CLAUDE.md", dry_run=dry_run)
        lines.append(f"global CLAUDE.md note ({cmd_status}) -> {h_root / '.claude' / 'CLAUDE.md'}")

        settings_path = h_root / ".claude" / "settings.json"
        existing_settings = _read_json(settings_path)
        ss_cmd = command_line([sys.executable, "-m", HOOK_MARK, "session-start", "--bootstrap"])
        sdata, sstatus, warns = merge_claude_settings(existing_settings, ss_cmd, overwrite=overwrite)
        changed = sstatus in {"added", "updated"}
        lines.append(f"global SessionStart hook ({sstatus}) -> {settings_path}")
        lines.extend(f"  WARNING: {w}" for w in warns)

        if capture_hooks:
            pre_cmd = command_line([sys.executable, "-m", PRE_COMPACT_MARK])
            stop_cmd = command_line([sys.executable, "-m", STOP_MARK])
            sdata, lstatuses = merge_claude_lifecycle_hooks(
                sdata,
                pre_compact_cmd=pre_cmd,
                stop_cmd=stop_cmd,
                overwrite=overwrite,
            )
            for ev_name, ev_status in lstatuses.items():
                lines.append(f"global {ev_name} hook ({ev_status}) -> {settings_path}")
                if ev_status in {"added", "updated"}:
                    changed = True

        if changed:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            settings_path.write_text(json.dumps(sdata, indent=2) + "\n", encoding="utf-8")
    elif harness == "gemini-cli":
        gemini_md = h_root / ".gemini" / "GEMINI.md"
        gm_status = _upsert_memorymesh_note(
            gemini_md,
            skill_ref="~/.gemini/skills/memorymesh/SKILL.md",
            dry_run=dry_run,
        )
        lines.append(f"global GEMINI.md note ({gm_status}) -> {gemini_md}")

        if capture_hooks:
            settings_path = h_root / ".gemini" / "settings.json"
            existing_settings = _read_json(settings_path)
            ss_cmd = command_line([sys.executable, "-m", HOOK_MARK, "session-start", "--bootstrap"])
            pre_cmd = command_line([sys.executable, "-m", PRE_COMPACT_MARK])
            stop_cmd = command_line([sys.executable, "-m", STOP_MARK])
            gdata, gstatuses = merge_gemini_lifecycle_hooks(
                existing_settings,
                session_start_cmd=ss_cmd,
                pre_compress_cmd=pre_cmd,
                session_end_cmd=stop_cmd,
                overwrite=overwrite,
            )
            changed = False
            for ev_name, ev_status in gstatuses.items():
                lines.append(f"global {ev_name} hook ({ev_status}) -> {settings_path}")
                if ev_status in {"added", "updated"}:
                    changed = True
            if changed:
                settings_path.parent.mkdir(parents=True, exist_ok=True)
                settings_path.write_text(json.dumps(gdata, indent=2) + "\n", encoding="utf-8")
    elif harness == "codex":
        agents_md = h_root / ".codex" / "AGENTS.md"
        ag_status = _upsert_memorymesh_note(
            agents_md,
            skill_ref="~/.codex/skills/memorymesh/SKILL.md",
            dry_run=dry_run,
        )
        lines.append(f"global AGENTS.md note ({ag_status}) -> {agents_md}")

    return 0, lines
