"""Tests for memorymesh.scan.hooks."""
from __future__ import annotations

from pathlib import Path

import pytest

from memorymesh.scan.hooks import (
    HookError,
    hook_status,
    install_hooks,
    render_block,
    uninstall_hooks,
)


def test_block_quotes_path_and_guards_checkout():
    b = render_block("post-checkout", "api", Path("D:/AVTIVE PROJ/api"), "memorymesh")
    assert "'D:/AVTIVE PROJ/api'" in b and '"${3:-}" = "1"' in b and "unset GIT_DIR" in b
    assert "${3" not in render_block("post-commit", "api", Path("/x"), "memorymesh")


def test_install_is_idempotent_and_preserves_existing(tmp_path: Path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "post-commit").write_bytes(b"#!/bin/sh\necho mine\n")
    for _ in range(2):
        install_hooks(hooks, "api", tmp_path, "memorymesh")
    raw = (hooks / "post-commit").read_bytes()
    text = raw.decode()
    assert text.count(">>> memorymesh:api >>>") == 1 and "echo mine" in text
    assert text.startswith("#!/bin/sh\n") and b"\r" not in raw
    assert set(hook_status(hooks, "api").values()) == {True}


def test_uninstall_keeps_user_content_and_deletes_empty_files(tmp_path: Path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "post-commit").write_bytes(b"#!/bin/sh\necho mine\n")
    install_hooks(hooks, "api", tmp_path, "memorymesh")
    uninstall_hooks(hooks, "api")
    assert "echo mine" in (hooks / "post-commit").read_text()
    assert ">>> memorymesh" not in (hooks / "post-commit").read_text()
    assert not (hooks / "post-merge").exists()
    assert set(hook_status(hooks, "api").values()) == {False}


def test_two_projects_coexist(tmp_path: Path):
    hooks = tmp_path / "hooks"
    install_hooks(hooks, "api", tmp_path, "memorymesh")
    install_hooks(hooks, "web", tmp_path, "memorymesh")
    uninstall_hooks(hooks, "api")
    assert hook_status(hooks, "web")["post-commit"] and not hook_status(hooks, "api")["post-commit"]


def test_non_shell_hook_is_refused_and_nothing_is_written(tmp_path: Path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "post-merge").write_bytes(b"#!/usr/bin/env python3\nprint(1)\n")
    with pytest.raises(HookError):
        install_hooks(hooks, "api", tmp_path, "memorymesh")
    assert not (hooks / "post-commit").exists()
