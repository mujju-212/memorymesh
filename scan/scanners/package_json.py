"""Deterministic package.json scanner for JS/TS/React/Node/Expo projects."""
from __future__ import annotations

import json
from pathlib import PurePosixPath

from memorymesh.scan.model import MAX_QUOTE, Finding, ScanCtx, dep_subject

# High-signal framework/runtime/tooling packages to capture cleanly without bloating memory
_KEY_NPM_PACKAGES = {
    "react",
    "react-dom",
    "react-native",
    "expo",
    "expo-router",
    "next",
    "nuxt",
    "vue",
    "svelte",
    "angular",
    "@angular/core",
    "vite",
    "webpack",
    "typescript",
    "tailwindcss",
    "bootstrap",
    "react-bootstrap",
    "express",
    "fastify",
    "nestjs",
    "@nestjs/core",
    "prisma",
    "drizzle-orm",
    "mongoose",
    "axios",
    "@tanstack/react-query",
    "react-router-dom",
    "recharts",
    "jspdf",
    "zustand",
    "redux",
    "@reduxjs/toolkit",
    "framer-motion",
    "lucide-react",
    "socket.io-client",
    "vitest",
    "jest",
    "eslint",
    "prettier",
    "zod",
    "react-hook-form",
    "clsx",
    "sass",
    "three",
    "pg",
    "ioredis",
    "redis",
    "stripe",
    "bullmq",
}

_EXCLUDED_DIRS = {"node_modules", "tests", "fixtures", "docs", "examples"}


def is_package_json(relpath: str) -> bool:
    p = PurePosixPath(relpath.replace("\\", "/"))
    if p.name != "package.json" or len(p.parts) > 4:
        return False
    return not any(part.lower() in _EXCLUDED_DIRS for part in p.parts[:-1])


def scan_package_json(text: str, ctx: ScanCtx) -> list[Finding]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []

    p = PurePosixPath(ctx.relpath)
    group = "npm" if len(p.parts) == 1 else f"npm-{'-'.join(p.parts[:-1])}"
    manifest_subject = f"manifest.{group}"
    out: list[Finding] = []
    # Emit ecosystem-scoped manifest_name/manifest_version so pure Node.js repos
    # track name/version and polyglot repos avoid single-valued DISPUTED conflicts
    # with root pyproject.toml/go.mod/Cargo.toml.
    name = data.get("name")
    if isinstance(name, str) and name.strip():
        quote = f'"name": "{name}"'
        if quote not in text:
            quote = '"name"'
        out.append(Finding(manifest_subject, "manifest_name", name.strip(), quote[:MAX_QUOTE], 1))
    version = data.get("version")
    if isinstance(version, str) and version.strip():
        quote = f'"version": "{version}"'
        if quote not in text:
            quote = '"version"'
        out.append(Finding(manifest_subject, "manifest_version", version.strip(), quote[:MAX_QUOTE], 1))

    for section in ("dependencies", "devDependencies"):
        deps = data.get(section)
        if not isinstance(deps, dict):
            continue
        for pkg, spec in deps.items():
            if not isinstance(pkg, str) or not isinstance(spec, str):
                continue
            if pkg.lower() not in _KEY_NPM_PACKAGES:
                continue
            quote = f'"{pkg}": "{spec}"'
            if quote not in text:
                quote = f'"{pkg}"'
            out.append(Finding(dep_subject(group, pkg), "dependency_spec", spec.strip(), quote[:MAX_QUOTE], 1))

    return out
