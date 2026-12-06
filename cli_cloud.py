"""Solo cloud: `memorymesh cloud set-hub|status|sync`. One hub, one bearer token ($MEMORYMESH_HUB_TOKEN).
The token is never written to disk by this tool."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from memorymesh.harness.ops import CLI_PREFIX, run_cli
from memorymesh.locate import LocateError
from memorymesh.workspace import Workspace, find_workspace, resolve_db_path

HUB_FLAGS = ("--hub", "--hub-url", "--url", "--server")
TOKEN_FLAGS = ("--token", "--hub-token")
TOKEN_ENV = "MEMORYMESH_HUB_TOKEN"


class SyncMismatch(Exception):
    pass


def validate_hub_url(url: str) -> str:
    u = urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("hub URL must look like https://host[:port]")
    return url.strip().rstrip("/")


def is_insecure_remote(url: str) -> bool:
    u = urlparse(url)
    return u.scheme == "http" and (u.hostname or "") not in (
        "localhost",
        "127.0.0.1",
        "::1",
    )


def config_path(mm_dir: Path) -> Path:
    return Path(mm_dir) / "sync.toml"


def read_hub_url(mm_dir: Path) -> str | None:
    p = config_path(mm_dir)
    if not p.is_file():
        return None
    return tomllib.loads(p.read_text("utf-8")).get("hub_url")


def write_hub_url(mm_dir: Path, url: str) -> Path:
    p = config_path(mm_dir)
    p.write_text(
        f"# MemoryMesh solo sync. Never put the token here; use ${TOKEN_ENV}.\n"
        f"hub_url = {json.dumps(url)}\n",
        "utf-8",
    )
    return p


def pick_flag(help_text: str, candidates) -> str | None:
    for c in candidates:
        if re.search(rf"(?<![\w-]){re.escape(c)}(?![\w-])", help_text):
            return c
    return None


def build_sync_argv(help_text: str, hub: str, token: str | None) -> list[str]:
    hub_flag = pick_flag(help_text, HUB_FLAGS)
    if not hub_flag:
        raise SyncMismatch(
            f"the existing `sync` command has none of {HUB_FLAGS}; its help:\n{help_text}"
        )
    argv = ["sync", hub_flag, hub]
    if TOKEN_ENV not in help_text:
        tf = pick_flag(help_text, TOKEN_FLAGS)
        if tf and token:
            argv += [tf, token]
    return argv


def fetch_policy(
    hub: str, token: str | None, timeout: float = 5.0
) -> tuple[int, object]:
    req = urllib.request.Request(hub.rstrip("/") + "/v1/policy")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            try:
                return r.status, json.loads(body)
            except ValueError:
                return r.status, body
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e)


def _ws_or_err() -> tuple[Workspace | None, Path | None, str | None]:
    start = Path(os.environ.get("MEMORYMESH_ROOT") or os.getcwd()).expanduser().resolve()
    if start.is_file():
        start = start.parent
    ws = find_workspace(start)
    if ws is None:
        return None, None, f"no MemoryMesh workspace at or above {start}"
    return ws, Path(resolve_db_path(None, ws, os.environ)), None


def cmd_set_hub(args) -> int:
    ws, _db_path, err = _ws_or_err()
    if err or ws is None:
        print(f"error: {err}", file=sys.stderr)
        return 2
    try:
        url = validate_hub_url(args.url)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if is_insecure_remote(url):
        print(
            "WARNING: plain http to a non-local host sends the token in clear text. Use https.",
            file=sys.stderr,
        )
    print(
        f"wrote {write_hub_url(ws.mm_dir, url)}\n"
        f"Set the token per machine: {TOKEN_ENV}=<token>"
    )
    return 0


def cmd_status(args) -> int:
    ws, _db_path, err = _ws_or_err()
    if err or ws is None:
        print(f"error: {err}", file=sys.stderr)
        return 2
    hub = read_hub_url(ws.mm_dir)
    if not hub:
        print("no hub configured (memorymesh cloud set-hub URL)")
        return 1
    token = os.environ.get(TOKEN_ENV)
    code, body = fetch_policy(hub, token)
    print(f"hub: {hub}\ntoken: {'set' if token else 'MISSING (' + TOKEN_ENV + ')'}")
    if code == 200:
        print(f"reachable; policy: {json.dumps(body)[:300]}")
        return 0
    print(
        {
            0: f"unreachable: {body}",
            401: "rejected the token (401)",
            403: "rejected the token (403)",
        }.get(code, f"unexpected HTTP {code}")
    )
    return 1


def cmd_sync(args) -> int:
    ws, db_path, err = _ws_or_err()
    if err or ws is None or db_path is None:
        print(f"error: {err}", file=sys.stderr)
        return 2
    hub, token = read_hub_url(ws.mm_dir), os.environ.get(TOKEN_ENV)
    if not hub:
        print(
            "error: no hub configured (memorymesh cloud set-hub URL)",
            file=sys.stderr,
        )
        return 2
    if not token:
        print(f"error: set {TOKEN_ENV}", file=sys.stderr)
        return 2
    helped = run_cli(["sync", "--help"], cwd=ws.root, timeout=30)
    try:
        argv = build_sync_argv(helped.out + helped.err, hub, token)
    except SyncMismatch as e:
        print(f"error: {e}", file=sys.stderr)
        return 3
    if args.dry_run:
        print(
            "would run: memorymesh "
            + " ".join("***" if a == token else a for a in argv)
        )
        return 0
    env = dict(
        os.environ, MEMORYMESH_DB=str(db_path), **{TOKEN_ENV: token}
    )
    return subprocess.run(
        [*CLI_PREFIX, *argv], cwd=str(ws.root), env=env
    ).returncode


def register_cloud_commands(sub) -> None:
    c = sub.add_parser(
        "cloud", help="solo sync across your machines (one hub, one token)"
    )
    cs = c.add_subparsers(dest="cloud_cmd", required=True)
    s = cs.add_parser("set-hub")
    s.add_argument("url")
    s.set_defaults(func=cmd_set_hub)
    cs.add_parser("status").set_defaults(func=cmd_status)
    y = cs.add_parser("sync")
    y.add_argument("--dry-run", action="store_true")
    y.set_defaults(func=cmd_sync)
