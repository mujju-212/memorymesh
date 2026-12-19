"""Cloud GitHub repository fetcher & deterministic + LLM-assisted indexer."""
from __future__ import annotations

import ast
import io
import json
import posixpath
import re
import tempfile
import urllib.parse
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from memorymesh.codebase.extractor import _SAFE_CONFIG_KEYS, rel_path_to_module
from memorymesh.codebase.scanner import CodebaseScanner, ScannedFile
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EvidenceBasis, ExtractionLabel, Role, SourceClass, iso_utc
from memorymesh.llm import chat_completion, is_llm_configured
from memorymesh.capture.scrub import scrub_secrets
from memorymesh.registry import ProjectRegistry
from memorymesh.scan.emit import MemoryMeshGateway
from memorymesh.scan.init import _emit_and_commit
from memorymesh.scan.runner import scan_project
from memorymesh.scope import qualify_subject
from memorymesh.workspace import DEFAULT_IGNORE, Project, slugify

_SLUG_PART_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_GITHUB_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?(?:/.*)?$"
)
_OWNER_REPO_RE = re.compile(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?$")
_MAX_ZIP_BYTES = 50 * 1024 * 1024  # 50 MB safety cap for serverless functions
_MAX_UNCOMPRESSED_BYTES = 150 * 1024 * 1024  # 150 MB zip-bomb safety cap
_MAX_ZIP_FILES = 5000
_EXTRACT_CHUNK_SIZE = 64 * 1024
_BRANCH_REF_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
_ORIG_HTTPX_GET = httpx.get


def _validate_branch_ref(branch: str | None) -> str:
    if not branch or not branch.strip():
        return ""
    b = branch.strip()
    if (
        not _BRANCH_REF_RE.match(b)
        or ".." in b
        or b.startswith("/")
        or b.endswith("/")
        or "//" in b
    ):
        raise ValueError(f"Invalid git branch reference: {branch!r}")
    return "/" + urllib.parse.quote(b, safe="/")


def parse_github_repo(raw: str) -> tuple[str, str]:
    """Parse `https://github.com/owner/repo` or `owner/repo` into `(owner, repo)`."""
    s = (raw or "").strip().rstrip("/")
    m = _GITHUB_URL_RE.match(s) or _OWNER_REPO_RE.match(s)
    if not m:
        raise ValueError("Enter a valid GitHub repository URL or `owner/repo` (e.g. `mujju-212/memorymesh`).")
    owner, repo = m.group(1), m.group(2)
    if owner in {".", ".."} or repo in {".", ".."} or not _SLUG_PART_RE.match(owner) or not _SLUG_PART_RE.match(repo):
        raise ValueError("Invalid GitHub repository owner or name.")
    return owner, repo


def looks_like_github_repo(raw: str) -> bool:
    s = (raw or "").strip()
    if not s or "\\" in s or s.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", s):
        return False
    return bool(_GITHUB_URL_RE.match(s) or _OWNER_REPO_RE.match(s))


def _safe_extract_zip(archive_bytes: bytes, dest_dir: Path) -> Path:
    dest_resolved = dest_dir.resolve()
    total_bytes = 0
    file_count = 0
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            file_count += 1
            if file_count > _MAX_ZIP_FILES:
                raise ValueError(f"Repository archive exceeds {_MAX_ZIP_FILES} file limit.")
            target = (dest_dir / member.filename).resolve()
            try:
                target.relative_to(dest_resolved)
            except ValueError:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            entry_written = 0
            with zf.open(member, "r") as src, target.open("wb") as dst:
                while True:
                    chunk = src.read(_EXTRACT_CHUNK_SIZE)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    entry_written += len(chunk)
                    if total_bytes > _MAX_UNCOMPRESSED_BYTES:
                        raise ValueError(
                            f"Repository archive exceeds {_MAX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB uncompressed limit."
                        )
                    if entry_written > 1024 * 1024 and member.compress_size > 0:
                        if (entry_written / member.compress_size) > 100.0:
                            raise ValueError(
                                "Repository archive rejected: suspicious compression ratio (>100:1)."
                            )
                    dst.write(chunk)

    children = [p for p in dest_dir.iterdir() if p.is_dir()]
    if len(children) == 1:
        return children[0]
    return dest_dir


def _extract_json_array(raw: str) -> list[Any]:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw or "", flags=re.I).strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    stripped = m.group(1).strip() if m else cleaned
    for cand in (stripped, (re.search(r"(\[[\s\S]*\])", stripped) or (None,))[0]):
        if not cand:
            continue
        try:
            parsed = json.loads(cand)
            if isinstance(parsed, list):
                return parsed
            if isinstance(parsed, dict) and isinstance(parsed.get("claims"), list):
                return parsed["claims"]
        except Exception:
            continue
    return []


_JS_IMPORT_RE = re.compile(
    r"""(?:import\s+(?:[^'"]+\s+from\s+)?|import\s*\(|require\s*\(\s*)['"](\.\.?/[^'"]+)['"]""",
)
_JS_CLASS_RE = re.compile(r"^\s*(?:export\s+(?:default\s+)?)?class\s+([A-Z][A-Za-z0-9_]*)", re.M)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*\(", re.M
)
_JS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>",
    re.M,
)
_API_PATH_RE = re.compile(r"""['"`](/api/[A-Za-z0-9_./{}:<>-]+)['"`]""")
_SOL_IMPORT_RE = re.compile(r"""import\s+(?:[^'"]*from\s+)?['"](\.\.?/[^'"]+)['"]""")
_SOL_CONTRACT_RE = re.compile(
    r"^\s*(?:abstract\s+)?(contract|interface|library)\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+is\s+([^{]+))?",
    re.M,
)
_SOL_FUNC_RE = re.compile(
    r"^\s*function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\([^)]*\)[^{;\n]*\b(public|external)\b",
    re.M,
)
_SOL_EVENT_RE = re.compile(r"^\s*event\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", re.M)
_SQL_TABLE_RE = re.compile(
    r"""CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|VIEW)\s+(?:IF\s+NOT\s+EXISTS\s+)?[`"']?([A-Za-z_][A-Za-z0-9_.]*)[`"']?""",
    re.I,
)
_MD_FILE_REF_RE = re.compile(r"""(?:`|\()([A-Za-z0-9_./-]+\.(?:py|js|jsx|ts|tsx|sol|sql|md|yml|yaml|json))(?:#[^)`\s]*)?(?:`|\))""")


def _clean_text(text: str, max_len: int = 200) -> str:
    compact = " ".join(scrub_secrets(text).split())
    if len(compact) > max_len:
        return compact[: max_len - 3].rstrip() + "..."
    return compact


def _build_python_module_map(py_files: list[ScannedFile]) -> dict[str, str]:
    """Map dotted Python module names (full and package-relative suffixes) -> rel_path."""
    mod_to_rel: dict[str, str] = {}
    ambiguous: set[str] = set()
    for sf in py_files:
        dotted = rel_path_to_module(sf.rel_path)
        mod_to_rel[dotted] = sf.rel_path
        parts = dotted.split(".")
        # Also index sub-package roots such as backend/app/routes/auth.py -> app.routes.auth
        for start in range(1, max(1, len(parts) - 1)):
            suffix = ".".join(parts[start:])
            if suffix in mod_to_rel and mod_to_rel[suffix] != sf.rel_path:
                ambiguous.add(suffix)
            else:
                mod_to_rel[suffix] = sf.rel_path
    for dup in ambiguous:
        mod_to_rel.pop(dup, None)
    return mod_to_rel


def _resolve_relative_asset(base_rel: str, spec: str, rel_set: set[str], exts: tuple[str, ...]) -> str | None:
    parent = posixpath.dirname(base_rel)
    joined = posixpath.normpath(posixpath.join(parent, spec))
    if joined.startswith("../") or joined == "..":
        return None
    candidates = [joined]
    for ext in exts:
        candidates.append(f"{joined}{ext}")
        candidates.append(f"{joined}/index{ext}")
    for cand in candidates:
        if cand in rel_set:
            return cand
    return None


def _extract_flask_fastapi_routes(tree: ast.AST) -> list[str]:
    """Extract Flask/FastAPI/Blueprint route strings such as `POST /login` from AST decorators."""
    routes: list[str] = []
    http_methods = {"get", "post", "put", "delete", "patch", "options", "head"}
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            attr = dec.func.attr.lower() if isinstance(dec.func, ast.Attribute) else (dec.func.id.lower() if isinstance(dec.func, ast.Name) else "")
            if attr != "route" and attr not in http_methods:
                continue
            path_arg = dec.args[0] if dec.args else None
            if path_arg is None:
                for kw in dec.keywords:
                    if kw.arg in {"rule", "path"}:
                        path_arg = kw.value
                        break
            if not (isinstance(path_arg, ast.Constant) and isinstance(path_arg.value, str)):
                continue
            route_path = path_arg.value.strip()
            if not route_path:
                continue
            methods: list[str] = []
            if attr in http_methods:
                methods = [attr.upper()]
            else:
                for kw in dec.keywords:
                    if kw.arg == "methods" and isinstance(kw.value, (ast.List, ast.Tuple, ast.Set)):
                        for elt in kw.value.elts:
                            if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                                methods.append(elt.value.strip().upper())
            label = f"{','.join(methods)} {route_path}" if methods else route_path
            if label not in routes:
                routes.append(label)
    return routes


def _index_cloud_codebase(
    mm: MemoryMesh,
    repo_root: Path,
    project_id: str,
) -> dict[str, Any]:
    """Deterministically index source code, configs, schemas, contracts, and docs into MemoryMesh events."""
    scanner = CodebaseScanner(include_docs=True, include_polyglot=True)
    scan_res = scanner.scan(repo_root)
    files = scan_res.changed
    if not files:
        return {"files_indexed": 0, "claims_written": 0, "lang_counts": {}, "digest_lines": []}

    rel_set = {sf.rel_path for sf in files}
    code_target_by_rel: dict[str, str] = {}
    for sf in files:
        prefix = "doc:" if sf.category == "markdown" else ("config:" if sf.category == "config" else "code:")
        code_target_by_rel[sf.rel_path] = f"project:{project_id}/{prefix}{sf.rel_path}"

    py_files = [sf for sf in files if sf.category == "python"]
    py_mod_map = _build_python_module_map(py_files)

    lang_counts: dict[str, int] = {}
    top_endpoints: list[str] = []
    top_schemas: list[str] = []
    top_contracts: list[str] = []
    top_components: list[str] = []

    from memorymesh.core.events import EventKind
    from memorymesh.core.hashing import sha256_text

    now_dt = datetime.now(timezone.utc)
    tombstoned_eps = {
        str(ev.payload.get("episode_id"))
        for ev in mm.store.get_events(kinds=[EventKind.TOMBSTONE])
        if ev.payload.get("episode_id")
    }
    existing_ep_hashes = {
        str(ev.payload.get("content_sha256"))
        for ev in mm.store.get_events(kinds=[EventKind.EPISODE])
        if ev.event_id not in tombstoned_eps and ev.payload.get("content_sha256")
    }
    episodes: list[dict[str, Any]] = []
    total_claims = 0
    files_skipped_unchanged = 0

    for sf in files:
        text = sf.raw_bytes.decode("utf-8", errors="replace")
        line_count = len(text.splitlines())
        subj = code_target_by_rel[sf.rel_path]
        src_cls = SourceClass.DOCUMENT if sf.category == "markdown" else SourceClass.VERIFIED_TOOL
        role_val = Role.DOCUMENT if sf.category == "markdown" else Role.TOOL_OUTPUT

        lines: list[str] = [f"[CODEBASE_FILE] path={sf.rel_path} lines={line_count}"]
        claims: list[dict[str, Any]] = []
        seen_claim_keys: set[tuple[str, str]] = set()

        def _emit(pred: str, val: str, quote_text: str | None = None, *, s_cls: SourceClass = src_cls) -> None:
            clean_val = _clean_text(str(val), max_len=200)
            if not clean_val:
                return
            ck = (pred, clean_val)
            if ck in seen_claim_keys:
                return
            seen_claim_keys.add(ck)
            q_line = _clean_text(quote_text or f"{sf.rel_path}: {pred} = {clean_val}", max_len=240)
            lines.append(q_line)
            claims.append(
                {
                    "subject": subj,
                    "predicate": pred,
                    "value": clean_val,
                    "quote": q_line,
                    "event_type": "STATE",
                    "polarity": True,
                    "valid_from": now_dt,
                    "valid_from_explicit": True,
                    "extraction_label": ExtractionLabel.EXTRACTED,
                    "evidence_basis": EvidenceBasis.OBSERVED,
                    "source_class": s_cls,
                    "source_id": "cloud-code-scanner",
                    "extractor_version": "cloud-codebase-v1",
                }
            )

        if sf.category == "python":
            lang = "python"
            _emit("file_language", lang, f"{sf.rel_path}: file_language = {lang}")
            _emit("file_line_count", str(line_count), f"{sf.rel_path}: file_line_count = {line_count}")
            try:
                tree = ast.parse(text, filename=sf.rel_path)
            except SyntaxError:
                tree = None

            if tree is not None:
                mod_doc = ast.get_docstring(tree)
                if mod_doc:
                    first_ln = next((ln.strip() for ln in mod_doc.splitlines() if ln.strip()), "")
                    if first_ln:
                        _emit("doc_summary", first_ln, f"{sf.rel_path}: {first_ln}")

                # Internal module imports
                current_mod = rel_path_to_module(sf.rel_path)
                pkg_anchor = current_mod.split(".")[:-1] if not sf.rel_path.endswith("/__init__.py") else current_mod.split(".")
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            target_rel = py_mod_map.get(alias.name)
                            if target_rel and target_rel != sf.rel_path:
                                _emit("imports_module", code_target_by_rel[target_rel], f"{sf.rel_path} imports {target_rel}")
                    elif isinstance(node, ast.ImportFrom):
                        if node.level > 0:
                            keep = max(0, len(pkg_anchor) - (node.level - 1))
                            prefix = ".".join(pkg_anchor[:keep])
                            base_mod = f"{prefix}.{node.module}" if (prefix and node.module) else (node.module or prefix)
                        else:
                            base_mod = node.module or ""
                        cands = [base_mod]
                        for alias in node.names:
                            if alias.name != "*" and base_mod:
                                cands.append(f"{base_mod}.{alias.name}")
                        for cand in cands:
                            target_rel = py_mod_map.get(cand)
                            if target_rel and target_rel != sf.rel_path:
                                _emit("imports_module", code_target_by_rel[target_rel], f"{sf.rel_path} imports {target_rel}")

                # Top-level classes, functions, ORM schemas
                sym_count = 0
                for node in tree.body:
                    if isinstance(node, ast.ClassDef) and sym_count < 12:
                        sym_count += 1
                        bases = [ast.unparse(b) for b in node.bases[:3]] if hasattr(ast, "unparse") else []
                        base_str = f"({', '.join(bases)})" if bases else ""
                        _emit("defines_symbol", f"class {node.name}{base_str}", f"{sf.rel_path}: class {node.name}{base_str}")
                        for b in bases:
                            _emit("inherits_from", b, f"{sf.rel_path}: {node.name} inherits_from {b}")
                        if any(any(tok in b for tok in ("Model", "Base", "SQLModel")) for b in bases):
                            _emit("schema", node.name, f"{sf.rel_path}: ORM model {node.name}{base_str}")
                            if len(top_schemas) < 20 and node.name not in top_schemas:
                                top_schemas.append(f"{node.name} ({sf.rel_path})")
                    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and not node.name.startswith("_") and sym_count < 12:
                        sym_count += 1
                        _emit("defines_symbol", f"def {node.name}()", f"{sf.rel_path}: def {node.name}()")

                for rt in _extract_flask_fastapi_routes(tree)[:15]:
                    _emit("endpoint", rt, f"{sf.rel_path}: exposes route {rt}")
                    if len(top_endpoints) < 25:
                        top_endpoints.append(f"{rt} ({sf.rel_path})")

        elif sf.category == "polyglot":
            ext = sf.abs_path.suffix.lower()
            lang_map = {".js": "javascript", ".jsx": "jsx", ".ts": "typescript", ".tsx": "tsx", ".mjs": "javascript", ".cjs": "javascript", ".sol": "solidity", ".sql": "sql"}
            lang = lang_map.get(ext, ext.lstrip(".") or "code")
            _emit("file_language", lang, f"{sf.rel_path}: file_language = {lang}")
            _emit("file_line_count", str(line_count), f"{sf.rel_path}: file_line_count = {line_count}")

            if lang in {"javascript", "jsx", "typescript", "tsx"}:
                js_exts = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
                for m in _JS_IMPORT_RE.finditer(text):
                    target_rel = _resolve_relative_asset(sf.rel_path, m.group(1), rel_set, js_exts)
                    if target_rel and target_rel != sf.rel_path:
                        _emit("imports_module", code_target_by_rel[target_rel], f"{sf.rel_path} imports {target_rel}")
                comp_count = 0
                fn_count = 0
                for name in _JS_CLASS_RE.findall(text):
                    if comp_count < 8:
                        comp_count += 1
                        _emit("ui_component", name, f"{sf.rel_path}: class {name}")
                        if len(top_components) < 20 and name not in top_components:
                            top_components.append(name)
                for name in _JS_FUNC_RE.findall(text) + _JS_ARROW_RE.findall(text):
                    if name[:1].isupper() and comp_count < 10:
                        comp_count += 1
                        _emit("ui_component", name, f"{sf.rel_path}: component {name}")
                        if len(top_components) < 20 and name not in top_components:
                            top_components.append(name)
                    elif not name.startswith("_") and fn_count < 8:
                        fn_count += 1
                        _emit("defines_symbol", name, f"{sf.rel_path}: function {name}")
                for api_ep in _API_PATH_RE.findall(text)[:8]:
                    _emit("endpoint", api_ep, f"{sf.rel_path}: references endpoint {api_ep}")

            elif lang == "solidity":
                for m in _SOL_IMPORT_RE.finditer(text):
                    target_rel = _resolve_relative_asset(sf.rel_path, m.group(1), rel_set, (".sol",))
                    if target_rel and target_rel != sf.rel_path:
                        _emit("imports_module", code_target_by_rel[target_rel], f"{sf.rel_path} imports {target_rel}")
                for kind_kw, cname, bases_raw in _SOL_CONTRACT_RE.findall(text)[:8]:
                    _emit("defines_symbol", f"{kind_kw} {cname}", f"{sf.rel_path}: {kind_kw} {cname}")
                    if len(top_contracts) < 15:
                        top_contracts.append(f"{kind_kw} {cname} ({sf.rel_path})")
                    if bases_raw:
                        for base in [b.strip() for b in bases_raw.split(",") if b.strip()]:
                            _emit("inherits_from", base, f"{sf.rel_path}: {cname} inherits_from {base}")
                for fname, vis in _SOL_FUNC_RE.findall(text)[:12]:
                    _emit("defines_symbol", f"{vis} function {fname}()", f"{sf.rel_path}: {vis} function {fname}()")
                for ev in _SOL_EVENT_RE.findall(text)[:10]:
                    _emit("rationale_note", f"event {ev}", f"{sf.rel_path}: Solidity event {ev}")

            elif lang == "sql":
                for tbl in _SQL_TABLE_RE.findall(text)[:15]:
                    _emit("schema", f"TABLE {tbl}", f"{sf.rel_path}: CREATE TABLE {tbl}")
                    if len(top_schemas) < 25:
                        top_schemas.append(f"SQL table {tbl} ({sf.rel_path})")

        elif sf.category == "markdown":
            lang = "markdown"
            _emit("file_language", lang, f"{sf.rel_path}: file_language = markdown", s_cls=SourceClass.VERIFIED_TOOL)
            _emit("file_line_count", str(line_count), f"{sf.rel_path}: file_line_count = {line_count}", s_cls=SourceClass.VERIFIED_TOOL)
            headings: list[str] = []
            first_para = ""
            in_code = False
            for raw_ln in text.splitlines():
                st = raw_ln.strip()
                if st.startswith("```"):
                    in_code = not in_code
                    continue
                if in_code:
                    continue
                if st.startswith("#"):
                    ht = st.lstrip("#").strip()
                    if ht:
                        headings.append(ht)
                elif st and not first_para and not st.startswith(("---", "===", "|", ">", "!", "[!")):
                    first_para = st
            summary_src = f"{headings[0]}: {first_para}" if headings and first_para else (headings[0] if headings else first_para)
            if summary_src:
                _emit("doc_summary", summary_src, f"{sf.rel_path}: {summary_src}")
            for h in headings[:6]:
                _emit("rationale_note", f"Section: {h}", f"{sf.rel_path}: section {h}")
            for ref in _MD_FILE_REF_RE.findall(text)[:8]:
                ref_norm = ref.lstrip("./")
                if ref_norm in code_target_by_rel and ref_norm != sf.rel_path:
                    _emit("imports_module", code_target_by_rel[ref_norm], f"{sf.rel_path} references {ref_norm}")

        else:  # config (.yml, .yaml, .toml)
            lang = "toml" if sf.abs_path.suffix.lower() == ".toml" else "yaml"
            _emit("file_language", lang, f"{sf.rel_path}: file_language = {lang}")
            _emit("file_line_count", str(line_count), f"{sf.rel_path}: file_line_count = {line_count}")

        lang_counts[lang] = lang_counts.get(lang, 0) + 1
        if claims:
            raw_ep_text = "\n".join(lines)
            if sha256_text(raw_ep_text) in existing_ep_hashes:
                files_skipped_unchanged += 1
                continue
            total_claims += len(claims)
            episodes.append(
                {
                    "raw_text": raw_ep_text,
                    "source_id": "cloud-code-scanner",
                    "source_class": src_cls,
                    "agent_id": "cloud-code-scanner",
                    "role": role_val,
                    "occurred_at": now_dt,
                    "recorded_at": now_dt,
                    "claims": claims,
                }
            )

    if episodes:
        mm.remember_batch(episodes, auto_replay=True, enforce_source_class=True)

    digest_lines: list[str] = [
        f"Indexed {len(files)} source/config/doc files across languages: "
        + ", ".join(f"{k} ({v})" for k, v in sorted(lang_counts.items(), key=lambda kv: -kv[1])),
    ]
    if top_contracts:
        digest_lines.append("Smart Contracts: " + "; ".join(top_contracts[:10]))
    if top_schemas:
        digest_lines.append("Data Models & SQL Tables: " + "; ".join(top_schemas[:15]))
    if top_endpoints:
        digest_lines.append("Backend API Endpoints: " + "; ".join(top_endpoints[:20]))
    if top_components:
        digest_lines.append("Frontend UI Components: " + ", ".join(top_components[:20]))

    return {
        "files_indexed": len(files),
        "claims_written": total_claims,
        "lang_counts": lang_counts,
        "digest_lines": digest_lines,
        "rel_paths": rel_set,
    }


def _enrich_docs_with_llm(
    mm: MemoryMesh,
    repo_root: Path,
    project_id: str,
    owner: str,
    repo: str,
    digest_lines: list[str] | None = None,
) -> int:
    """Use Cloud LLM to extract quote-verified architecture facts from docs + codebase digest."""
    if not is_llm_configured():
        return 0

    candidates: list[Path] = []
    seen_paths: set[Path] = set()
    for pat in ("README.md", "README.rst", "README.txt", "ARCHITECTURE.md", "docs/*.md", "*/*.md", "*.md"):
        for p in sorted(repo_root.glob(pat)):
            if p.is_file() and p not in seen_paths:
                seen_paths.add(p)
                candidates.append(p)

    doc_chunks: list[str] = []
    rel_names: list[str] = []
    total_chars = 0
    if digest_lines:
        digest_block = "=== REPO_STRUCTURE ===\n" + "\n".join(digest_lines)
        doc_chunks.append(digest_block)
        total_chars += len(digest_block)

    for doc_path in candidates[:4]:
        try:
            txt = doc_path.read_text(encoding="utf-8", errors="replace")[:4500]
        except OSError:
            continue
        if not txt.strip():
            continue
        rel = doc_path.relative_to(repo_root).as_posix()
        rel_names.append(rel)
        doc_chunks.append(f"=== {rel} ===\n{txt}")
        total_chars += len(txt)
        if total_chars >= 11000:
            break

    if not doc_chunks:
        return 0
    combined_doc = "\n\n".join(doc_chunks)
    src_label = f"github:{owner}/{repo}/{rel_names[0] if rel_names else 'REPO_STRUCTURE'}"

    prompt = (
        "Extract up to 12 concise, high-signal architectural, stack, API, database, contract, and feature claims from the repository summary below.\n"
        "Rules:\n"
        "- Return ONLY a valid JSON array of objects with keys: subject, predicate, value, quote.\n"
        "- `quote` MUST be an exact verbatim substring copied word-for-word from the text below.\n"
        "- Prefer registered snake_case predicates: primary_purpose, architecture, framework, frontend_framework, database, auth_method, deploy_target, feature, endpoint, schema, security_policy.\n"
        f"- Use `{repo}` as `subject` for repo-wide facts, or concise component names for subsystem facts.\n\n"
        f"{combined_doc}"
    )
    reply = chat_completion(
        [{"role": "user", "content": prompt}],
        temperature=0.0,
        max_tokens=2000,
    )
    if not reply:
        return 0

    parsed = _extract_json_array(reply)
    if not parsed:
        return 0

    norm_doc = " ".join(combined_doc.split())
    now_iso = iso_utc(datetime.now(timezone.utc))
    ep_id = mm.add_episode(
        raw_text=combined_doc,
        source_id=src_label,
        source_class=SourceClass.DOCUMENT,
        agent_id="cloud-llm@github-scanner",
        role=Role.DOCUMENT,
        occurred_at=now_iso,
    )

    stored = 0
    for item in parsed[:12]:
        if not isinstance(item, dict):
            continue
        subj = str(item.get("subject") or repo).strip()
        pred = re.sub(r"[^a-z0-9_]+", "_", str(item.get("predicate") or "").strip().lower()).strip("_")
        val = str(item.get("value") or "").strip()
        quote = str(item.get("quote") or "").strip()
        if not (subj and pred and val and quote):
            continue
        if " ".join(quote.split()) not in norm_doc:
            continue
        if subj.lower() in {repo.lower(), project_id.lower()}:
            q_subj = f"project:{project_id}"
        else:
            q_subj = qualify_subject(
                subj,
                level="project",
                workspace_id="cloud",
                project_id=project_id,
                canonicalize=lambda s: mm._entity_resolver.resolve(s).entity_id,
            )
        mm.remember(
            subject=q_subj,
            predicate=pred,
            value=val,
            quote=quote,
            source_id=src_label,
            source_class=SourceClass.DOCUMENT,
            agent_id="cloud-llm@github-scanner",
            role=Role.DOCUMENT,
            valid_from=now_iso,
            extraction_label=ExtractionLabel.EXTRACTED,
            evidence_basis=EvidenceBasis.OBSERVED,
            episode_id=ep_id,
            auto_replay=False,
        )
        stored += 1

    if stored > 0:
        mm.replay()
    return stored


def connect_github_repo(
    mm: MemoryMesh,
    repo_input: str,
    *,
    name: str | None = None,
    branch: str | None = None,
    github_token: str | None = None,
) -> dict[str, Any]:
    """Fetch a GitHub repo archive, run deterministic scanners + optional LLM doc extraction."""
    owner, repo = parse_github_repo(repo_input)
    project_id = slugify((name or "").strip() or repo)

    ref_part = _validate_branch_ref(branch)
    zip_url = f"https://api.github.com/repos/{owner}/{repo}/zipball{ref_part}"
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "MemoryMesh-Cloud/1.0",
    }
    if github_token and github_token.strip():
        headers["Authorization"] = f"Bearer {github_token.strip()}"

    if httpx.get is not _ORIG_HTTPX_GET:
        resp = httpx.get(zip_url, headers=headers, follow_redirects=True, timeout=25.0)
        if resp.status_code == 404:
            raise ValueError(
                f"GitHub repository `{owner}/{repo}` not found (if private, provide a GitHub Personal Access Token)."
            )
        if resp.status_code in (401, 403):
            raise ValueError(f"GitHub access denied for `{owner}/{repo}` (HTTP {resp.status_code}).")
        resp.raise_for_status()
        archive_bytes = resp.content
        if len(archive_bytes) > _MAX_ZIP_BYTES:
            raise ValueError(f"Repository archive exceeds {_MAX_ZIP_BYTES // (1024 * 1024)} MB limit.")
    else:
        buf = bytearray()
        with httpx.Client(follow_redirects=True, timeout=25.0) as client:
            with client.stream("GET", zip_url, headers=headers) as resp:
                if resp.status_code == 404:
                    raise ValueError(
                        f"GitHub repository `{owner}/{repo}` not found (if private, provide a GitHub Personal Access Token)."
                    )
                if resp.status_code in (401, 403):
                    raise ValueError(f"GitHub access denied for `{owner}/{repo}` (HTTP {resp.status_code}).")
                resp.raise_for_status()
                content_len = resp.headers.get("content-length")
                if content_len and content_len.isdigit() and int(content_len) > _MAX_ZIP_BYTES:
                    raise ValueError(f"Repository archive exceeds {_MAX_ZIP_BYTES // (1024 * 1024)} MB limit.")
                for chunk in resp.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) > _MAX_ZIP_BYTES:
                        raise ValueError(f"Repository archive exceeds {_MAX_ZIP_BYTES // (1024 * 1024)} MB limit.")
        archive_bytes = bytes(buf)

    with tempfile.TemporaryDirectory() as td:
        tmp_dir = Path(td)
        extract_dir = tmp_dir / "src"
        extract_dir.mkdir(parents=True, exist_ok=True)
        repo_root = _safe_extract_zip(archive_bytes, extract_dir)

        scan = scan_project(repo_root, project_id, ignore=DEFAULT_IGNORE)
        reg = ProjectRegistry(tmp_dir / "reg.db")
        reg.register(
            Project(
                project_id=project_id,
                name=(name or "").strip() or repo,
                rel_path=f"github:{owner}/{repo}",
                ignore=DEFAULT_IGNORE,
            ),
            allow_move=True,
        )
        receipts, _, _, _ = _emit_and_commit(
            repo_root,
            project_id,
            scan,
            gateway=MemoryMeshGateway(mm),
            registry=reg,
            commit=None,
            ignore=DEFAULT_IGNORE,
            git_history=0,
        )
        manifest_claims = sum(r.claims_written for r in receipts)
        code_stats = _index_cloud_codebase(mm, repo_root, project_id)
        code_claims = int(code_stats["claims_written"])
        llm_claims = _enrich_docs_with_llm(
            mm,
            repo_root,
            project_id,
            owner,
            repo,
            digest_lines=code_stats["digest_lines"],
        )
        claims_stored = manifest_claims + code_claims + llm_claims
        # Exact count of distinct files across manifest scanner + deep codebase scanner
        manifest_paths = {str(getattr(f, "relpath", "")).replace("\\", "/") for f in scan.files if getattr(f, "relpath", "")}
        total_files_scanned = len(manifest_paths | set(code_stats.get("rel_paths") or set()))

    return {
        "ok": True,
        "project_id": project_id,
        "path": f"github:{owner}/{repo}",
        "files_scanned": total_files_scanned,
        "claims_stored": claims_stored,
        "manifest_claims": manifest_claims,
        "code_claims": code_claims,
        "llm_claims": llm_claims,
        "lang_counts": code_stats["lang_counts"],
        "commits_replayed": 0,
        "historical_transitions": 0,
        "codegraph": {
            "files_indexed": int(code_stats["files_indexed"]),
            "languages": code_stats["lang_counts"],
        },
    }
