"""Workspace file discovery, ignore/secret filtering, and incremental hash diffing."""

from __future__ import annotations

import fnmatch
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

FileCategory = Literal["python", "config", "markdown", "polyglot"]

DEFAULT_IGNORE_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".eggs",
        ".tox",
        "research/raw",
        "testcase",
        ".memorymesh",
        "site-packages",
    }
)

_SENSITIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(^|/)\.env(\..+)?$", re.I),
    re.compile(r"\.(?:pem|key|p12|pfx|jks|keystore|kdbx|crt|der)$", re.I),
    re.compile(r"(^|/)(?:id_rsa|id_dsa|id_ecdsa|id_ed25519)(?:\..*)?$", re.I),
    re.compile(r"(^|/).*(?:secret|credential|private[_-]?key|service[_-]?account).*$", re.I),
    re.compile(r"(^|/)\.(?:netrc|pypirc|npmrc|dockercfg)$", re.I),
)

_POLYGLOT_EXTENSIONS: dict[str, str] = {
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".sol": "solidity",
    ".sql": "sql",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".kt": "kotlin",
    ".c": "c",
    ".h": "c",
    ".cpp": "cpp",
    ".hpp": "cpp",
    ".cc": "cpp",
    ".rb": "ruby",
    ".php": "php",
    ".cs": "csharp",
    ".swift": "swift",
}

_CONFIG_EXTENSIONS: frozenset[str] = frozenset({".toml", ".yaml", ".yml"})
_DOC_EXTENSIONS: frozenset[str] = frozenset({".md", ".mdx", ".rst"})


def _is_sensitive_path(rel_posix: str) -> bool:
    return any(p.search(rel_posix) for p in _SENSITIVE_PATTERNS)


def _load_ignore_patterns(root: Path) -> list[str]:
    patterns: list[str] = []
    for fname in (".gitignore", ".memorymeshignore"):
        p = root / fname
        if not p.is_file():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or line.startswith("!"):
                continue
            patterns.append(line.lstrip("/"))
    return patterns


def _matches_ignore(rel_posix: str, is_dir: bool, ignore_dirs: frozenset[str], patterns: list[str]) -> bool:
    parts = rel_posix.split("/")
    for ig in ignore_dirs:
        if "/" in ig:
            if rel_posix == ig or rel_posix.startswith(f"{ig}/"):
                return True
        elif ig in parts:
            return True

    for pat in patterns:
        clean = pat.rstrip("/")
        if pat.endswith("/"):
            if rel_posix == clean or rel_posix.startswith(f"{clean}/") or any(fnmatch.fnmatch(part, clean) for part in parts):
                return True
        elif "/" in clean:
            if fnmatch.fnmatch(rel_posix, clean) or rel_posix.startswith(f"{clean}/"):
                return True
        else:
            if fnmatch.fnmatch(parts[-1], clean) or (is_dir and any(fnmatch.fnmatch(part, clean) for part in parts)):
                return True
    return False


def _categorize_file(path: Path, include_docs: bool = True, include_polyglot: bool = True) -> FileCategory | None:
    ext = path.suffix.lower()
    name_low = path.name.lower()
    if ext == ".py":
        return "python"
    if ext in _CONFIG_EXTENSIONS:
        return "config"
    if (
        name_low == "package.json"
        or (name_low.startswith("requirements") and ext == ".txt")
        or name_low == "dockerfile"
        or name_low.startswith("dockerfile.")
        or ext == ".dockerfile"
    ):
        return "config"
    if include_docs and ext in _DOC_EXTENSIONS:
        return "markdown"
    if include_polyglot and ext in _POLYGLOT_EXTENSIONS:
        return "polyglot"
    return None


@dataclass(frozen=True)
class ScannedFile:
    rel_path: str
    abs_path: Path
    category: FileCategory
    sha256: str
    mtime_ns: int
    size_bytes: int
    raw_bytes: bytes = field(repr=False)


@dataclass
class ScanResult:
    root_path: Path
    added: list[ScannedFile] = field(default_factory=list)
    modified: list[ScannedFile] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    skipped_sensitive: list[str] = field(default_factory=list)
    skipped_ignored: list[str] = field(default_factory=list)
    skipped_oversized_or_binary: list[str] = field(default_factory=list)

    @property
    def changed(self) -> list[ScannedFile]:
        return [*self.added, *self.modified]


class CodebaseScanner:
    """Scans a repository for indexable code, config, and docs with incremental hash diffing."""

    def __init__(
        self,
        *,
        include_docs: bool = True,
        include_polyglot: bool = True,
        exclude: list[str] | None = None,
        use_default_excludes: bool = True,
        max_file_bytes: int = 512_000,
    ) -> None:
        self.include_docs = include_docs
        self.include_polyglot = include_polyglot
        self.extra_excludes = list(exclude or [])
        self.ignore_dirs = DEFAULT_IGNORE_DIRS if use_default_excludes else frozenset()
        self.max_file_bytes = max(1024, int(max_file_bytes))

    def scan(
        self,
        root_path: str | Path,
        manifest_rows: list[dict[str, Any]] | None = None,
        *,
        subpaths: list[str] | None = None,
        force_rehash: bool = False,
    ) -> ScanResult:
        root = Path(root_path).resolve()
        if not root.exists():
            raise FileNotFoundError(f"Codebase root does not exist: {root}")

        patterns = _load_ignore_patterns(root)
        patterns.extend(p.lstrip("/") for p in self.extra_excludes if p and p.strip())

        existing_map: dict[str, dict[str, Any]] = {
            str(r["rel_path"]): r for r in (manifest_rows or []) if r.get("status", "active") == "active"
        }

        norm_subpaths: list[str] = []
        if subpaths:
            for sp in subpaths:
                rel_sp = Path(sp)
                if rel_sp.is_absolute():
                    try:
                        rel_sp = rel_sp.resolve().relative_to(root)
                    except ValueError:
                        continue
                norm = rel_sp.as_posix().strip("/")
                if norm and norm != ".":
                    norm_subpaths.append(norm)

        res = ScanResult(root_path=root)
        seen_paths: set[str] = set()

        def _in_scope(rel_posix: str) -> bool:
            if not norm_subpaths:
                return True
            return any(rel_posix == sp or rel_posix.startswith(f"{sp}/") for sp in norm_subpaths)

        def _walk(current: Path) -> None:
            try:
                entries = sorted(current.iterdir(), key=lambda p: p.name)
            except OSError:
                return
            for entry in entries:
                try:
                    rel_posix = entry.relative_to(root).as_posix()
                except ValueError:
                    continue

                try:
                    if entry.is_symlink():
                        res.skipped_ignored.append(rel_posix)
                        continue
                    is_dir = entry.is_dir()
                except OSError:
                    continue
                if _is_sensitive_path(rel_posix):
                    res.skipped_sensitive.append(rel_posix)
                    continue

                if _matches_ignore(rel_posix, is_dir=is_dir, ignore_dirs=self.ignore_dirs, patterns=patterns):
                    res.skipped_ignored.append(rel_posix)
                    continue

                if is_dir:
                    _walk(entry)
                    continue

                if not _in_scope(rel_posix):
                    continue

                category = _categorize_file(
                    entry,
                    include_docs=self.include_docs,
                    include_polyglot=self.include_polyglot,
                )
                if category is None:
                    continue

                try:
                    st = entry.stat()
                except OSError:
                    continue

                if st.st_size > self.max_file_bytes:
                    res.skipped_oversized_or_binary.append(rel_posix)
                    continue

                seen_paths.add(rel_posix)
                prev = existing_map.get(rel_posix)
                if (
                    prev is not None
                    and not force_rehash
                    and int(prev.get("mtime_ns", -1)) == int(st.st_mtime_ns)
                    and int(prev.get("size_bytes", -1)) == int(st.st_size)
                ):
                    res.unchanged.append(rel_posix)
                    continue

                try:
                    raw_bytes = entry.read_bytes()
                except OSError:
                    continue

                if b"\x00" in raw_bytes[:8192]:
                    res.skipped_oversized_or_binary.append(rel_posix)
                    continue

                digest = hashlib.sha256(raw_bytes).hexdigest()
                if prev is not None and prev.get("file_sha256") == digest:
                    res.unchanged.append(rel_posix)
                    continue

                sf = ScannedFile(
                    rel_path=rel_posix,
                    abs_path=entry,
                    category=category,
                    sha256=digest,
                    mtime_ns=int(st.st_mtime_ns),
                    size_bytes=int(st.st_size),
                    raw_bytes=raw_bytes,
                )
                if prev is None:
                    res.added.append(sf)
                else:
                    res.modified.append(sf)

        _walk(root)

        for prev_path in sorted(existing_map):
            if _in_scope(prev_path) and prev_path not in seen_paths:
                res.deleted.append(prev_path)

        return res
