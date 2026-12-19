"""Stdlib-only polyglot import & test-file resolver for TS/JS, Go, and Rust."""

from __future__ import annotations

import json
import re
from pathlib import Path

JS_TS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_JS_TRY_SUFFIXES = (
    "",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mts",
    ".cts",
    ".mjs",
    ".cjs",
    "/index.ts",
    "/index.tsx",
    "/index.js",
    "/index.jsx",
)

# Matches static import/export ... from '...', side-effect import '...', require('...'), dynamic import('...')
_JS_IMPORT_FROM_RE = re.compile(
    r"""(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?['"]([^'"]+)['"]""",
)
_JS_REQ_DYN_RE = re.compile(
    r"""(?:require|import)\s*\(\s*['"]([^'"]+)['"]\s*\)""",
)

_GO_MOD_RE = re.compile(r"^\s*module\s+(\S+)", re.M)
_GO_SINGLE_IMPORT_RE = re.compile(r'^\s*import\s+(?:[A-Za-z0-9_.]+\s+)?"([^"]+)"', re.M)
_GO_GROUP_IMPORT_RE = re.compile(r"import\s*\(([\s\S]*?)\)", re.M)
_GO_QUOTED_STR_RE = re.compile(r'"([^"]+)"')

_RUST_MOD_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_][A-Za-z0-9_]*)\s*;", re.M)
_RUST_USE_CRATE_RE = re.compile(r"\buse\s+crate::([A-Za-z0-9_:]+)")
_RUST_USE_CRATE_BRACE_RE = re.compile(r"\buse\s+crate::([A-Za-z0-9_:]+)::\{([^}]+)\}")
_RUST_USE_SUPER_RE = re.compile(r"\buse\s+super::([A-Za-z0-9_:]+)")
_MAX_GO_TARGETS_PER_PKG = 8


def _norm_posix(path_str: str) -> str:
    parts: list[str] = []
    for part in path_str.replace("\\", "/").split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if parts:
                parts.pop()
        else:
            parts.append(part)
    return "/".join(parts)


def _strip_json_comments(text: str) -> str:
    """Strip // and /* ... */ comments outside JSON strings and remove trailing commas."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    cleaned = "".join(out)
    return re.sub(r",(\s*[}\]])", r"\1", cleaned)


def load_ts_path_aliases(
    root: Path, relpaths: list[str]
) -> list[tuple[str, str, list[tuple[str, str, str, str]]]]:
    """Parse tsconfig.json / jsconfig.json baseUrl + paths aliases.

    Returns list of (config_dir, base_url_rel, [(pat_pre, pat_suf, tgt_pre, tgt_suf), ...]).
    """
    configs: list[tuple[str, str, list[tuple[str, str, str, str]]]] = []
    for rel in relpaths:
        fname = Path(rel).name.lower()
        if fname not in {"tsconfig.json", "jsconfig.json"}:
            continue
        try:
            raw = (root / rel).read_text(encoding="utf-8", errors="replace")
            data = json.loads(_strip_json_comments(raw))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        co = data.get("compilerOptions") or {}
        if not isinstance(co, dict):
            continue
        cfg_dir = "" if "/" not in rel else rel.rsplit("/", 1)[0]
        base_raw = str(co.get("baseUrl") or ".").strip()
        base_rel = _norm_posix(f"{cfg_dir}/{base_raw}" if cfg_dir else base_raw)
        paths_map = co.get("paths") or {}
        rules: list[tuple[str, str, str, str]] = []
        if isinstance(paths_map, dict):
            for pattern, targets in paths_map.items():
                if not isinstance(pattern, str) or not isinstance(targets, list):
                    continue
                if "*" in pattern:
                    p_pre, p_suf = pattern.split("*", 1)
                else:
                    p_pre, p_suf = pattern, ""
                for t in targets:
                    if not isinstance(t, str):
                        continue
                    if "*" in t:
                        t_pre, t_suf = t.split("*", 1)
                    else:
                        t_pre, t_suf = t, ""
                    rules.append((p_pre, p_suf, t_pre, t_suf))
        configs.append((cfg_dir, base_rel, rules))
    # Prefer deeper (more specific) configs first
    configs.sort(key=lambda item: len(item[0]), reverse=True)
    return configs


def extract_js_imports(content: str) -> list[str]:
    """Extract unique import/export/require/dynamic-import specifiers from JS/TS source."""
    specs: list[str] = []
    seen: set[str] = set()
    for pat in (_JS_IMPORT_FROM_RE, _JS_REQ_DYN_RE):
        for m in pat.finditer(content):
            spec = m.group(1).strip()
            if spec and spec not in seen:
                seen.add(spec)
                specs.append(spec)
    return specs


def _try_js_candidates(norm: str, rel_set: set[str]) -> str | None:
    # Support TypeScript ESM import './foo.js' -> './foo.ts' / './foo.tsx'
    bases = [norm]
    if norm.endswith((".js", ".jsx", ".mjs", ".cjs")):
        stem = norm.rsplit(".", 1)[0]
        bases.append(stem)
    for base in bases:
        for suf in _JS_TRY_SUFFIXES:
            trial = f"{base}{suf}"
            if trial in rel_set:
                return trial
    return None


def resolve_js_target(
    rel: str,
    spec: str,
    rel_set: set[str],
    ts_configs: list[tuple[str, str, list[tuple[str, str, str, str]]]],
) -> str | None:
    """Resolve a JS/TS import specifier to a repo-relative file path."""
    base_dir = "" if "/" not in rel else rel.rsplit("/", 1)[0]
    if spec.startswith((".", "/")):
        raw = spec.lstrip("/") if spec.startswith("/") else (f"{base_dir}/{spec}" if base_dir else spec)
        return _try_js_candidates(_norm_posix(raw), rel_set)

    # Check tsconfig/jsconfig path aliases and baseUrl
    for cfg_dir, base_rel, rules in ts_configs:
        if cfg_dir and not (rel == cfg_dir or rel.startswith(cfg_dir + "/")):
            continue
        for p_pre, p_suf, t_pre, t_suf in rules:
            if p_suf:
                if spec.startswith(p_pre) and spec.endswith(p_suf) and len(spec) >= len(p_pre) + len(p_suf):
                    mid = spec[len(p_pre) : len(spec) - len(p_suf)]
                    mapped = f"{t_pre}{mid}{t_suf}"
                else:
                    continue
            elif p_pre.endswith("/"):
                if spec.startswith(p_pre):
                    mid = spec[len(p_pre) :]
                    mapped = f"{t_pre}{mid}{t_suf}" if (t_pre or t_suf) else spec
                else:
                    continue
            elif spec == p_pre or spec.startswith(p_pre + "/"):
                mid = spec[len(p_pre) :]
                mapped = f"{t_pre}{mid}{t_suf}" if (t_pre or t_suf) else spec
            else:
                continue
            cand = _norm_posix(f"{base_rel}/{mapped}" if base_rel else mapped)
            hit = _try_js_candidates(cand, rel_set)
            if hit:
                return hit
        # Also try baseUrl direct lookup (e.g. import 'components/Button')
        if base_rel:
            hit = _try_js_candidates(_norm_posix(f"{base_rel}/{spec}"), rel_set)
            if hit:
                return hit
    return None


def load_go_modules(root: Path, relpaths: list[str]) -> list[tuple[str, str]]:
    """Parse go.mod files and return [(mod_dir, module_path), ...] sorted longest module path first."""
    modules: list[tuple[str, str]] = []
    for rel in relpaths:
        if Path(rel).name != "go.mod":
            continue
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = _GO_MOD_RE.search(text)
        if m:
            mod_dir = "" if "/" not in rel else rel.rsplit("/", 1)[0]
            modules.append((mod_dir, m.group(1).strip()))
    modules.sort(key=lambda item: len(item[1]), reverse=True)
    return modules


def extract_go_imports(content: str) -> list[str]:
    """Extract Go import paths from single and grouped import statements."""
    specs: list[str] = []
    seen: set[str] = set()
    for m in _GO_SINGLE_IMPORT_RE.finditer(content):
        s = m.group(1).strip()
        if s and s not in seen:
            seen.add(s)
            specs.append(s)
    for grp in _GO_GROUP_IMPORT_RE.finditer(content):
        for line in grp.group(1).splitlines():
            code_part = line.split("//", 1)[0]
            m = _GO_QUOTED_STR_RE.search(code_part)
            if m:
                s = m.group(1).strip()
                if s and s not in seen:
                    seen.add(s)
                    specs.append(s)
    return specs


def resolve_go_targets(
    spec: str,
    go_modules: list[tuple[str, str]],
    go_files_by_dir: dict[str, list[str]],
) -> list[str]:
    """Resolve an internal Go package import to all non-test .go files in that package."""
    for mod_dir, mod_path in go_modules:
        if spec == mod_path:
            sub_dir = mod_dir
        elif spec.startswith(mod_path + "/"):
            tail = spec[len(mod_path) + 1 :]
            sub_dir = _norm_posix(f"{mod_dir}/{tail}" if mod_dir else tail)
        else:
            continue
        files = go_files_by_dir.get(sub_dir)
        if files:
            pkg_name = sub_dir.rsplit("/", 1)[-1].lower()
            ranked = sorted(
                files,
                key=lambda f: (0 if Path(f).stem.lower() == pkg_name else 1, f),
            )
            return ranked[:_MAX_GO_TARGETS_PER_PKG]
    return []


def extract_rust_targets(rel: str, content: str, rel_set: set[str]) -> list[str]:
    """Resolve Rust `mod foo;`, `use crate::...`, and `use super::...` to repo-relative .rs files."""
    base_dir = "" if "/" not in rel else rel.rsplit("/", 1)[0]
    # Find crate src root (nearest ancestor containing src/ or parent of src/)
    parts = rel.split("/")
    if "src" in parts:
        src_idx = parts.index("src")
        crate_src = "/".join(parts[: src_idx + 1])
    else:
        crate_src = "src"

    targets: list[str] = []
    seen: set[str] = set()

    def _add(cand: str) -> None:
        if cand != rel and cand in rel_set and cand not in seen:
            seen.add(cand)
            targets.append(cand)

    def _add_crate_segs(segs: list[str]) -> None:
        if not segs:
            return
        # Try longest prefix first (seg1/seg2.rs, seg1/mod.rs, seg1.rs)
        for k in range(min(len(segs), 3), 0, -1):
            sub = "/".join(segs[:k])
            hit = False
            for cand in (
                _norm_posix(f"{crate_src}/{sub}.rs"),
                _norm_posix(f"{crate_src}/{sub}/mod.rs"),
            ):
                if cand in rel_set:
                    _add(cand)
                    hit = True
            if hit:
                break

    # 1. `mod foo;`
    stem = Path(rel).stem
    mod_dirs = [base_dir]
    if stem not in {"lib", "main", "mod"}:
        mod_dirs.append(_norm_posix(f"{base_dir}/{stem}" if base_dir else stem))
    for m in _RUST_MOD_RE.finditer(content):
        name = m.group(1)
        for d in mod_dirs:
            for cand in (
                _norm_posix(f"{d}/{name}.rs" if d else f"{name}.rs"),
                _norm_posix(f"{d}/{name}/mod.rs" if d else f"{name}/mod.rs"),
            ):
                _add(cand)

    # 2. `use crate::seg1::seg2...` and `use crate::foo::{a, b};`
    for m in _RUST_USE_CRATE_RE.finditer(content):
        segs = [s for s in m.group(1).split("::") if s]
        _add_crate_segs(segs)
    for m in _RUST_USE_CRATE_BRACE_RE.finditer(content):
        base_segs = [s for s in m.group(1).split("::") if s]
        for raw_item in m.group(2).split(","):
            item = raw_item.split(" as ", 1)[0].strip()
            if not item or item in {"self", "*"}:
                continue
            item_segs = [s for s in item.split("::") if s and s != "*"]
            _add_crate_segs(base_segs + item_segs)

    # 3. `use super::seg...`
    parent_dir = "" if "/" not in base_dir else base_dir.rsplit("/", 1)[0]
    for m in _RUST_USE_SUPER_RE.finditer(content):
        segs = [s for s in m.group(1).split("::") if s]
        if not segs:
            continue
        name = segs[0]
        for d in (parent_dir, base_dir):
            for cand in (
                _norm_posix(f"{d}/{name}.rs" if d else f"{name}.rs"),
                _norm_posix(f"{d}/{name}/mod.rs" if d else f"{name}/mod.rs"),
            ):
                _add(cand)

    return targets


def is_polyglot_test_file(rel: str, lang: str) -> bool:
    low = rel.lower()
    fname = Path(low).name
    if lang in {"typescript", "javascript"}:
        return (
            ".test." in fname
            or ".spec." in fname
            or "/__tests__/" in f"/{low}"
        )
    if lang == "go":
        return fname.endswith("_test.go")
    if lang == "rust":
        return fname.endswith("_test.rs") or low.startswith("tests/") or "/tests/" in f"/{low}"
    return False
