"""Tests for memorymesh.harness.claude_hook."""
from __future__ import annotations

import json
import subprocess
import sys
import types
from pathlib import Path

from memorymesh.harness import claude_hook
from memorymesh.harness.ops import Ready


def fakes(loc=object(), notes=()):
    calls = []

    def ensure(cwd, **kw):
        calls.append((cwd, kw))
        return Ready(loc=loc, notes=list(notes))

    build = lambda l, **kw: types.SimpleNamespace(text="CTX")
    return calls, ensure, build


def test_builds_context_and_updates_on_startup():
    calls, ensure, build = fakes()
    assert (
        claude_hook.session_start(
            {"cwd": "/p", "source": "startup"}, ensure=ensure, build=build
        )
        == "CTX"
    )
    assert calls[0][1]["do_update"] is True


def test_compact_skips_update_and_no_project_is_silent():
    calls, ensure, build = fakes()
    claude_hook.session_start(
        {"cwd": "/p", "source": "compact"}, ensure=ensure, build=build
    )
    assert calls[0][1]["do_update"] is False
    _, ensure2, _ = fakes(loc=None, notes=["no workspace"])
    assert claude_hook.session_start({"cwd": "/p"}, ensure=ensure2, build=build) is None


def test_notes_are_appended():
    _, ensure, build = fakes(notes=["update timed out"])
    assert "update timed out" in claude_hook.session_start({}, ensure=ensure, build=build)


def test_main_prints_hook_json(monkeypatch, capsys):
    monkeypatch.setattr(claude_hook, "_read_payload", lambda: {})
    monkeypatch.setattr(claude_hook, "session_start", lambda *a, **k: "hello")
    assert claude_hook.main(["session-start"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["hookSpecificOutput"] == {
        "hookEventName": "SessionStart",
        "additionalContext": "hello",
    }


def test_main_never_fails_the_session(monkeypatch, capsys, tmp_path: Path):
    monkeypatch.setenv("MEMORYMESH_HOOK_LOG", str(tmp_path / "hook.log"))
    monkeypatch.setattr(claude_hook, "_read_payload", lambda: {})

    def boom(*a, **k):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(claude_hook, "session_start", boom)
    assert claude_hook.main(["session-start"]) == 0
    assert capsys.readouterr().out == ""
    assert "kaboom" in (tmp_path / "hook.log").read_text(encoding="utf-8")


def test_bootstrap_hook_end_to_end_fresh_directory(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("MEMORYMESH_HOOK_LOG", str(tmp_path / "hook.log"))
    proj = tmp_path / "fresh"
    proj.mkdir()
    (proj / "pyproject.toml").write_text(
        '[project]\nname = "fresh"\nrequires-python = ">=3.11"\n', encoding="utf-8"
    )
    (proj / "README.md").write_text("# Fresh Project\n", encoding="utf-8")

    payload = json.dumps({"cwd": str(proj), "source": "startup"})
    p = subprocess.run(
        [sys.executable, "-m", "memorymesh.harness.claude_hook", "session-start", "--bootstrap"],
        input=payload,
        capture_output=True,
        text=True,
        check=True,
    )
    out = json.loads(p.stdout)
    ctx = out["hookSpecificOutput"]["additionalContext"]
    assert "Fresh Project" in ctx or "README.md" in ctx
    assert ">=3.11" in ctx
    assert (proj / ".memorymesh" / "workspace.toml").is_file()
    assert (proj / ".memorymesh" / f"init-brief-{proj.name.lower()}.md").is_file()
