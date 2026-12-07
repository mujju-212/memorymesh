"""`memorymesh setup claude-code|antigravity`: configure project harness & git hooks."""
from __future__ import annotations

import copy
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

from memorymesh.harness.ops import ensure_ready, project_env, run_cli
from memorymesh.locate import LocateError, NoProject, NoWorkspace, locate

HOOK_MARK = "memorymesh.harness.claude_hook"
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


def mcp_entry(python: str, root=None, agent_id: str | None = None) -> dict:
    entry: dict = {"command": python, "args": ["-m", "memorymesh.mcp_server.server"]}
    env = {}
    if root:
        env["MEMORYMESH_ROOT"] = str(root)
    if agent_id:
        env["MEMORYMESH_AGENT_ID"] = agent_id
    if env:
        entry["env"] = env
    return entry


def merge_mcp_json(
    existing: dict | None, entry: dict, overwrite: bool = False
) -> tuple[dict, str]:
    data = copy.deepcopy(existing) if existing else {}
    servers = data.setdefault("mcpServers", {})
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

1. At the start of every session call MCP tool `get_context` with `path={path_arg}`.
2. If it says there is no workspace or the project is not scanned, call `init_project` with the same
   `path` (add `create_workspace=true` if there is no workspace). Then read the docs it lists and record
   durable facts (decisions, conventions, constraints) with `remember`, quoting the source. Then call
   `project_pending` with `ack=["enrichment"]`.
3. If `get_context` lists pending items, handle them, then `project_pending` with `ack=[refs]`.
4. When the user makes or confirms a decision, convention or constraint, call `remember` right away.
   Never store secrets, tokens or credentials.
5. After large changes (dependencies, CI, Docker, config) call `update_project`.
6. Pass `path` on every MemoryMesh tool call.
"""


def antigravity_mcp_snippet(
    python: str, agent_id: str = "antigravity@laptop"
) -> dict:
    return {"mcpServers": {MCP_NAME: mcp_entry(python, agent_id=agent_id)}}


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


def setup_harness(
    harness: str,
    root,
    *,
    portable: bool = False,
    dry_run: bool = False,
    git_hooks: bool = True,
    overwrite: bool = False,
    rules_path: str | None = None,
) -> tuple[int, list[str]]:
    """Wire a project into Claude Code or Antigravity."""
    out: list[str] = []
    root = Path(root).resolve()
    python = "python" if portable else sys.executable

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
            mcp_entry(python, root=pdir, agent_id="claude-code@laptop"),
            overwrite,
        )
        out.append(f".mcp.json: {status}")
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
        if sstatus in ("added", "updated"):
            _write(sp, json.dumps(sdata, indent=2) + "\n", dry_run, out)
        elif sstatus == "conflict":
            out.append(
                "  an existing memorymesh hook differs; kept it (use --force-config to replace)"
            )
        out.append(
            "Next: restart Claude Code in this folder, approve the project MCP server once, "
            "and open a fresh session. Stop/PreCompact hooks are untouched."
        )
    elif harness == "antigravity":
        rp = Path(rules_path) if rules_path else pdir / ".agent" / "rules" / "memorymesh.md"
        _write(rp, render_rules(pdir, pid), dry_run, out)
        out.append(
            "Antigravity MCP config is global. Add this server via its MCP settings (raw config) — "
            "UNVERIFIED location/format, check Antigravity's docs:"
        )
        out.append(json.dumps(antigravity_mcp_snippet(python), indent=2))
        out.append(
            "Also ensure the rules file location is the one Antigravity reads (use --rules-path)."
        )
    else:
        return 2, [f"unknown harness {harness!r}"]
    return 0, out


def _global_destinations(harness: str, home: Path | None = None) -> tuple[Path, Path]:
    h = (home or Path.home()).resolve()
    mapping: dict[str, tuple[Path, Path]] = {
        "claude-code": (
            h / ".claude" / "skills" / "memorymesh" / "SKILL.md",
            h / ".claude.json",
        ),
        "antigravity": (
            h / ".gemini" / "antigravity" / "skills" / "memorymesh" / "SKILL.md",
            h / ".gemini" / "antigravity" / "mcp_config.json",
        ),
        "cursor": (
            h / ".cursor" / "rules" / "memorymesh.mdc",
            h / ".cursor" / "mcp.json",
        ),
        "codex": (
            h / ".codex" / "skills" / "memorymesh" / "SKILL.md",
            h / ".codex" / "mcp.json",
        ),
    }
    if harness not in mapping:
        raise KeyError(harness)
    return mapping[harness]


def install_global_skill(
    harness: str,
    *,
    dry_run: bool = False,
    overwrite: bool = False,
    home_override: Path | None = None,
) -> tuple[int, list[str]]:
    """Initialize central ~/.memorymesh/, install Global SKILL.md, and wire shared global MCP config."""
    from memorymesh.workspace import ensure_global_workspace, global_home_dir

    src = Path(__file__).resolve().parent.parent / "integrations" / "skill" / "SKILL.md"
    if not src.is_file():
        return 2, [f"error: bundled skill template missing at {src}"]
    try:
        skill_dest, mcp_dest = _global_destinations(harness, home=home_override)
    except KeyError:
        return 2, [f"error: unsupported harness {harness!r} for global setup"]

    mm_home = global_home_dir()
    central_db = mm_home / "memory.db"
    entry = mcp_entry(sys.executable, agent_id=f"{harness}@local")
    entry.setdefault("env", {})["MEMORYMESH_DB"] = str(central_db)
    entry["env"]["MEMORYMESH_HOME"] = str(mm_home)

    content = src.read_text(encoding="utf-8")
    if dry_run:
        return 0, [
            f"[dry-run] Global MemoryMesh setup for '{harness}':",
            f"  central db : {central_db}",
            f"  skill file : {skill_dest} ({len(content)} bytes)",
            f"  mcp config : {mcp_dest} (agent_id={harness}@local)",
        ]

    lines: list[str] = []
    # 1. Ensure central ~/.memorymesh/ workspace exists
    ensure_global_workspace()
    lines.append(f"central workspace ready: {central_db}")

    # 2. Write Global Skill
    if skill_dest.exists() and not overwrite and skill_dest.read_text(encoding="utf-8") != content:
        lines.append(f"skill conflict: {skill_dest} exists (re-run with --force-config to overwrite)")
    else:
        skill_dest.parent.mkdir(parents=True, exist_ok=True)
        skill_dest.write_text(content, encoding="utf-8")
        lines.append(f"installed global skill -> {skill_dest}")

    # 3. Merge Global MCP server entry without clobbering other MCP servers
    existing_mcp = None
    if mcp_dest.is_file():
        try:
            existing_mcp = json.loads(mcp_dest.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            existing_mcp = {}
    merged, status = merge_mcp_json(existing_mcp, entry, overwrite=overwrite)
    if status in {"added", "updated"}:
        mcp_dest.parent.mkdir(parents=True, exist_ok=True)
        mcp_dest.write_text(json.dumps(merged, indent=2) + "\n", encoding="utf-8")
    lines.append(f"global MCP config ({status}) -> {mcp_dest}")
    return 0, lines
