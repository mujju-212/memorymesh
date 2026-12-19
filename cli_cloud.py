"""Solo & multi-machine cloud sync CLI: `memorymesh cloud login|logout|set-hub|status|sync`.

Supports both:
- `~/.memorymesh/cloud.json` (saved via `memorymesh cloud login <url> <token>`, 0600 perms)
- `$MEMORYMESH_HUB_TOKEN` + `sync.toml` (legacy env-only workflow)
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from memorymesh.core.config_loader import load_policy_config
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventKind
from memorymesh.core.hashing import compute_event_id
from memorymesh.harness.ops import CLI_PREFIX, run_cli
from memorymesh.workspace import Workspace, ensure_global_workspace, find_workspace, global_home_dir, resolve_runtime_db_path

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


def cloud_credentials_path() -> Path:
    return global_home_dir() / "cloud.json"


def read_cloud_credentials() -> dict[str, str]:
    p = cloud_credentials_path()
    if not p.is_file():
        return {}
    try:
        data = json.loads(p.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_cloud_credentials(
    hub_url: str,
    token: str,
    *,
    last_sync_at: str | None = None,
) -> Path:
    p = cloud_credentials_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = read_cloud_credentials()
    payload: dict[str, str] = {
        "hub_url": hub_url,
        "token": token,
        "logged_in_at": existing.get("logged_in_at") or datetime.now(timezone.utc).isoformat(),
    }
    if last_sync_at is not None:
        payload["last_sync_at"] = last_sync_at
    elif existing.get("last_sync_at"):
        payload["last_sync_at"] = existing["last_sync_at"]
    raw_bytes = (json.dumps(payload, indent=2) + "\n").encode("utf-8")
    fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, raw_bytes)
    finally:
        os.close(fd)
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass
    return p


def read_hub_url(mm_dir: Path) -> str | None:
    p = config_path(mm_dir)
    if p.is_file():
        val = tomllib.loads(p.read_text("utf-8")).get("hub_url")
        if val:
            return str(val)
    return read_cloud_credentials().get("hub_url")


def read_hub_token() -> str | None:
    return os.environ.get(TOKEN_ENV) or read_cloud_credentials().get("token")


def write_hub_url(mm_dir: Path, url: str) -> Path:
    p = config_path(mm_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        f"# MemoryMesh solo sync. Never put the token here; use ${TOKEN_ENV} or `memorymesh cloud login`.\n"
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


def verify_token_with_hub(hub: str, token: str, timeout: float = 8.0) -> tuple[int, str]:
    """Verify bearer token against /v1/pull?since=9999-01-01T00:00:00Z (lightweight auth check)."""
    qs = urllib.parse.urlencode({"since": "9999-01-01T00:00:00Z"})
    req = urllib.request.Request(
        f"{hub.rstrip('/')}/v1/pull?{qs}",
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, "ok"
    except urllib.error.HTTPError as e:
        return e.code, e.reason or f"HTTP {e.code}"
    except (urllib.error.URLError, OSError) as e:
        return 0, str(e)


def fetch_policy(
    hub: str, token: str | None, timeout: float = 5.0
) -> tuple[int, object]:
    for endpoint in ("/v1/policy", "/api/mode"):
        req = urllib.request.Request(hub.rstrip("/") + endpoint)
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
            if e.code == 404 and endpoint == "/v1/policy":
                continue
            return e.code, None
        except (urllib.error.URLError, OSError) as e:
            return 0, str(e)
    return 404, None


def sync_via_http(
    db_path: Path,
    hub: str,
    token: str,
    *,
    since_iso: str | None = None,
    timeout: float = 20.0,
) -> dict[str, int]:
    """Direct set-union push/pull against MemoryMesh Cloud API (/v1/push + /v1/pull).

    Carries verbatim quote/episode blobs (`_blobs`) inside event payloads so remote
    machines and the Cloud Web Dashboard replay identical beliefs, quotes, and disputes.
    """
    mm = MemoryMesh(db_path=str(db_path))
    try:
        rows = mm.store.conn.execute(
            "SELECT event_id, kind, payload, agent_id, recorded_at, origin FROM events ORDER BY seq ASC"
        ).fetchall()
        tombstoned_episodes: set[str] = set()
        parsed_local: list[tuple[object, dict]] = []
        for r in rows:
            pl = json.loads(r["payload"]) if isinstance(r["payload"], str) else dict(r["payload"])
            if str(r["kind"]) == "TOMBSTONE" and pl.get("episode_id"):
                tombstoned_episodes.add(str(pl["episode_id"]))
            parsed_local.append((r, pl))

        local_events = []
        for r, pl in parsed_local:
            kind_str = str(r["kind"])
            ep_ref = str(r["event_id"]) if kind_str == "EPISODE" else str(pl.get("episode_id") or "")
            pl.pop("_blobs", None)
            ev_blobs: dict[str, str] = {}
            if ep_ref not in tombstoned_episodes:
                for sha_key in ("content_sha256", "quote_sha256", "value_sha256", "context_sha256"):
                    sha = pl.get(sha_key)
                    if sha:
                        btxt = mm.store.get_blob(str(sha))
                        if btxt is not None:
                            ev_blobs[str(sha)] = btxt
            if ev_blobs:
                pl["_blobs"] = ev_blobs
            local_events.append(
                {
                    "event_id": str(r["event_id"]),
                    "kind": kind_str,
                    "payload": pl,
                    "agent_id": str(r["agent_id"] or "local"),
                    "recorded_at": str(r["recorded_at"]),
                    "origin": str(r["origin"] or "local"),
                }
            )

        pushed = 0
        if local_events:
            max_events = 100
            max_bytes = 1_500_000
            chunks: list[list[dict]] = []
            current_chunk: list[dict] = []
            current_bytes = 0
            for item in local_events:
                item_bytes = len(json.dumps(item).encode("utf-8"))
                if current_chunk and (len(current_chunk) >= max_events or current_bytes + item_bytes > max_bytes):
                    chunks.append(current_chunk)
                    current_chunk = []
                    current_bytes = 0
                current_chunk.append(item)
                current_bytes += item_bytes
                if item_bytes > max_bytes and len(current_chunk) == 1:
                    chunks.append(current_chunk)
                    current_chunk = []
                    current_bytes = 0
            if current_chunk:
                chunks.append(current_chunk)

            for chunk in chunks:
                push_req = urllib.request.Request(
                    hub.rstrip("/") + "/v1/push",
                    data=json.dumps({"events": chunk}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {token}",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(push_req, timeout=timeout) as r:
                    resp = json.loads(r.read().decode("utf-8", "replace"))
                    pushed += int(resp.get("accepted", 0))

        pull_url = hub.rstrip("/") + "/v1/pull"
        if since_iso:
            pull_url += "?" + urllib.parse.urlencode({"since": since_iso})
        pull_req = urllib.request.Request(
            pull_url,
            headers={"Authorization": f"Bearer {token}"},
            method="GET",
        )
        with urllib.request.urlopen(pull_req, timeout=timeout) as r:
            pull_resp = json.loads(r.read().decode("utf-8", "replace"))

        local_policy_version = load_policy_config().policy_version
        remote_policy_version = pull_resp.get("policy_version")
        if remote_policy_version is not None and remote_policy_version != local_policy_version:
            raise ValueError(
                f"Policy version mismatch: local={local_policy_version!r}, remote={remote_policy_version!r}"
            )

        remote_blobs = pull_resp.get("blobs")
        if isinstance(remote_blobs, dict):
            for digest, val in remote_blobs.items():
                if not isinstance(digest, str) or not isinstance(val, str):
                    raise ValueError(f"Pulled blob entry invalid for digest {digest!r}")
                if hashlib.sha256(val.encode("utf-8")).hexdigest() != digest:
                    raise ValueError(f"Pulled blob hash mismatch for {digest!r}")

        remote_events = pull_resp.get("events") or []

        pulled_tombstones: set[str] = set()
        for ev in remote_events:
            if str(ev.get("kind") or "") == "TOMBSTONE":
                pl_t = ev["payload"] if isinstance(ev["payload"], dict) else json.loads(ev["payload"])
                if pl_t.get("episode_id"):
                    ep_t = str(pl_t["episode_id"])
                    pulled_tombstones.add(ep_t)
                    tombstoned_episodes.add(ep_t)

        existing_ids = {ev["event_id"] for ev in local_events}
        validated_pulled: list[tuple[str, str, dict, str, str, str, dict[str, str] | None]] = []
        for ev in remote_events:
            eid = str(ev["event_id"])
            if eid in existing_ids:
                continue
            pl = dict(ev["payload"] if isinstance(ev["payload"], dict) else json.loads(ev["payload"]))
            ev_blobs = pl.pop("_blobs", None)
            kind_str = str(ev["kind"])
            ep_ref = eid if kind_str == "EPISODE" else str(pl.get("episode_id") or "")
            safe_blobs = ev_blobs if isinstance(ev_blobs, dict) and ep_ref not in tombstoned_episodes else None
            if safe_blobs is not None:
                for digest, val in safe_blobs.items():
                    if not isinstance(digest, str) or not isinstance(val, str):
                        raise ValueError(f"Pulled blob entry invalid for digest {digest!r}")
                    if hashlib.sha256(val.encode("utf-8")).hexdigest() != digest:
                        raise ValueError(f"Pulled blob hash mismatch for {digest!r}")

            redacted_marker = "[REDACTED BY TOMBSTONE]"
            is_redacted_tombstone = (
                (kind_str == EventKind.EPISODE.value and eid in tombstoned_episodes and pl.get("raw_text") == redacted_marker)
                or (
                    kind_str == EventKind.CLAIM.value
                    and ep_ref in tombstoned_episodes
                    and (pl.get("quote") == redacted_marker or pl.get("value") == redacted_marker)
                )
            )
            if not is_redacted_tombstone:
                expected_id = compute_event_id(EventKind(kind_str), pl)
                if eid != expected_id:
                    raise ValueError(f"Pulled event hash mismatch: expected {expected_id}, got {eid}")

            validated_pulled.append(
                (
                    eid,
                    kind_str,
                    pl,
                    str(ev.get("agent_id") or "sync"),
                    str(ev["recorded_at"]),
                    str(ev.get("origin") or "cloud"),
                    safe_blobs,
                )
            )

        pulled = 0
        for eid, kind_str, pl, agent_id, recorded_at, origin, safe_blobs in validated_pulled:
            mm.store.append_event(
                preserve_event_id=eid,
                kind=kind_str,
                payload=pl,
                agent_id=agent_id,
                recorded_at=recorded_at,
                origin=origin,
                blobs=safe_blobs,
            )
            existing_ids.add(eid)
            pulled += 1
        for ep_id in pulled_tombstones:
            mm.store.delete_blobs_for_episode(ep_id)
            mm.store.delete_fts_for_episode(ep_id)
        if pulled > 0:
            mm.replay()
        if pulled_tombstones:
            mm.store.scrub_wal_and_vacuum()

        facts = mm.store.list_facts()
        active_facts = sum(1 for f in facts if f.get("status") == "ACTIVE")
        disputes = len(mm.list_disputes().get("disputes", []))
        return {
            "pushed": pushed,
            "pulled": pulled,
            "local_total": len(existing_ids),
            "active_facts": active_facts,
            "disputes": disputes,
        }
    finally:
        mm.close()


def _ws_or_err() -> tuple[Workspace | None, Path | None, str | None]:
    start = Path(os.environ.get("MEMORYMESH_ROOT") or os.getcwd()).expanduser().resolve()
    if start.is_file():
        start = start.parent
    ws = find_workspace(start)
    if ws is None:
        ws = ensure_global_workspace()
    return ws, Path(resolve_runtime_db_path(None, ws, os.environ)), None


def cmd_login(args) -> int:
    ws, db_path, err = _ws_or_err()
    if err or ws is None or db_path is None:
        print(f"error: {err}", file=sys.stderr)
        return 2
    try:
        url = validate_hub_url(args.url)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    token = args.token.strip()
    if not token:
        print("error: token cannot be empty", file=sys.stderr)
        return 2
    if is_insecure_remote(url):
        print(
            "WARNING: plain http to a non-local host sends the token in clear text. Use https.",
            file=sys.stderr,
        )

    if not getattr(args, "no_verify", False):
        code, msg = verify_token_with_hub(url, token)
        if code in (401, 403):
            print(f"error: hub rejected the token (HTTP {code})", file=sys.stderr)
            return 1
        if code == 0:
            print(f"warning: hub currently unreachable ({msg}); saving credentials for offline use", file=sys.stderr)

    cred_file = write_cloud_credentials(url, token)
    write_hub_url(ws.mm_dir, url)
    print(f"saved cloud credentials to {cred_file} (0600)")
    print(f"hub: {url}")
    if not getattr(args, "no_sync", False):
        try:
            res = sync_via_http(db_path, url, token)
            now_iso = datetime.now(timezone.utc).isoformat()
            write_cloud_credentials(url, token, last_sync_at=now_iso)
            print(
                f"initial sync complete: pushed={res['pushed']} pulled={res['pulled']} "
                f"total_events={res['local_total']} active_facts={res['active_facts']} disputes={res['disputes']}"
            )
        except urllib.error.HTTPError as e:
            print(f"error: initial sync rejected (HTTP {e.code})", file=sys.stderr)
            return 1
        except Exception as e:
            print(f"credentials saved (initial sync skipped: {e})")
    return 0


def cmd_logout(args) -> int:
    cred_file = cloud_credentials_path()
    removed = False
    if cred_file.is_file():
        cred_file.unlink()
        removed = True
    if removed:
        print(f"removed cloud credentials at {cred_file}")
    else:
        print("no saved cloud credentials found")
    return 0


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
        f"Set the token per machine: {TOKEN_ENV}=<token> or run `memorymesh cloud login {url} <token>`"
    )
    return 0


def cmd_status(args) -> int:
    ws, db_path, err = _ws_or_err()
    if err or ws is None or db_path is None:
        print(f"error: {err}", file=sys.stderr)
        return 2
    hub = read_hub_url(ws.mm_dir)
    if not hub:
        print("no hub configured (run `memorymesh cloud login URL TOKEN`)")
        return 1
    token = read_hub_token()
    creds = read_cloud_credentials()
    masked = f"{token[:14]}..." if token and len(token) > 14 else ("set" if token else f"MISSING ({TOKEN_ENV})")
    code, body = fetch_policy(hub, token)
    auth_code, _ = verify_token_with_hub(hub, token) if token else (0, "missing")

    mm = MemoryMesh(db_path=str(db_path))
    try:
        ev_count = int(mm.store.conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
        facts = mm.store.list_facts()
        active_facts = sum(1 for f in facts if f.get("status") == "ACTIVE")
        disputes = len(mm.list_disputes().get("disputes", []))
    finally:
        mm.close()

    print(f"hub: {hub}")
    print(f"token: {masked}")
    print(f"last_sync: {creds.get('last_sync_at') or 'never'}")
    print(f"local_db: {db_path} (events={ev_count}, active_facts={active_facts}, disputes={disputes})")
    if auth_code in (401, 403):
        print(f"auth: rejected the token (HTTP {auth_code})")
        return 1
    if code == 200:
        print(f"status: reachable; info: {json.dumps(body)[:300]}")
        return 0
    print(
        {
            0: f"status: unreachable ({body})",
            401: "status: rejected the token (401)",
            403: "status: rejected the token (403)",
        }.get(code, f"status: unexpected HTTP {code}")
    )
    return 1


def cmd_sync(args) -> int:
    ws, db_path, err = _ws_or_err()
    if err or ws is None or db_path is None:
        print(f"error: {err}", file=sys.stderr)
        return 2
    hub, token = read_hub_url(ws.mm_dir), read_hub_token()
    if not hub:
        print(
            "error: no hub configured (run `memorymesh cloud login URL TOKEN`)",
            file=sys.stderr,
        )
        return 2
    if not token:
        print(f"error: no token configured (run `memorymesh cloud login` or set {TOKEN_ENV})", file=sys.stderr)
        return 2
    if args.dry_run:
        print(f"would sync {db_path} <-> {hub} via /v1/push & /v1/pull")
        return 0

    try:
        res = sync_via_http(db_path, hub, token)
        now_iso = datetime.now(timezone.utc).isoformat()
        if cloud_credentials_path().is_file():
            write_cloud_credentials(hub, token, last_sync_at=now_iso)
        if getattr(args, "json", False):
            print(json.dumps({"ok": True, **res, "synced_at": now_iso}))
        else:
            print(
                f"sync ok: pushed={res['pushed']} pulled={res['pulled']} "
                f"total_events={res['local_total']} active_facts={res['active_facts']} disputes={res['disputes']}"
            )
        return 0
    except urllib.error.HTTPError as e:
        print(f"error: hub returned HTTP {e.code}", file=sys.stderr)
        return 1
    except Exception as e:
        helped = run_cli(["sync", "--help"], cwd=ws.root, timeout=30)
        try:
            argv = build_sync_argv(helped.out + helped.err, hub, token)
        except SyncMismatch:
            print(f"error: sync failed: {e}", file=sys.stderr)
            return 3
        env = dict(os.environ, MEMORYMESH_DB=str(db_path), **{TOKEN_ENV: token})
        return subprocess.run([*CLI_PREFIX, *argv], cwd=str(ws.root), env=env).returncode


def register_cloud_commands(sub) -> None:
    c = sub.add_parser(
        "cloud", help="multi-machine cloud sync (login, logout, status, sync)"
    )
    cs = c.add_subparsers(dest="cloud_cmd", required=True)
    lg = cs.add_parser("login", help="verify and save cloud hub URL + personal sync token")
    lg.add_argument("url", help="Cloud hub base URL (e.g. https://your-app.vercel.app)")
    lg.add_argument("token", help="Personal sync token (mm_tok_...)")
    lg.add_argument("--no-sync", action="store_true", help="save credentials without immediate sync")
    lg.add_argument("--no-verify", action="store_true", help="skip remote token verification on login")
    lg.set_defaults(func=cmd_login)
    cs.add_parser("logout", help="remove saved cloud sync credentials").set_defaults(func=cmd_logout)
    s = cs.add_parser("set-hub")
    s.add_argument("url")
    s.set_defaults(func=cmd_set_hub)
    cs.add_parser("status").set_defaults(func=cmd_status)
    y = cs.add_parser("sync")
    y.add_argument("--dry-run", action="store_true")
    y.add_argument("--json", action="store_true", help="output machine-readable JSON")
    y.set_defaults(func=cmd_sync)
