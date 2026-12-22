"""`memorymesh verify-diff` — diff-aware policy & blast-radius verifier for local dev and CI."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from memorymesh.core.engine import MemoryMesh
from memorymesh.workspace import find_workspace, resolve_runtime_db_path

_NEGATIVE_PREDICATES = {"invariant", "constraint", "convention", "decision"}

_NEGATIVE_RULE_RE = re.compile(
    r"(?:never\s+use|do\s+not\s+use|don't\s+use|must\s+not\s+use|cannot\s+use|"
    r"disallow(?:ed)?\s+(?:using\s+)?|forbid(?:den)?\s+(?:using\s+)?|"
    r"prohibit(?:ed)?\s+(?:using\s+)?|ban(?:ned)?\s+|"
    r"deprecated?\s+|avoid\s+(?:using\s+)?)"
    r"\s*((?:[^\n;!?]|\.(?!\s|$))+)",
    re.IGNORECASE,
)

_SINGLE_TOK_RE = re.compile(
    r"^[`'\"]?((?:@|/)?[A-Za-z_][A-Za-z0-9_./-]*(?:\(\))?|\b[A-Za-z_][A-Za-z0-9_.]*\()[`'\"]?"
)
_CLAUSE_STOP_RE = re.compile(
    r"\s+(?:in|for|because|since|unless|except|when|instead|outside|within|directly)\b",
    re.IGNORECASE,
)
_LIST_SPLIT_RE = re.compile(r"\s+(?:or|and)\s+|,\s*(?:(?:or|and)\s+)?", re.IGNORECASE)
_DOC_SUFFIXES = {".md", ".rst", ".txt"}


def _is_doc_file(relpath: str) -> bool:
    return Path(relpath).suffix.lower() in _DOC_SUFFIXES


def _is_comment_line(line_text: str) -> bool:
    stripped = line_text.lstrip()
    return stripped.startswith(("#", "//", "/*", "*", "--", "<!--"))


_TOKEN_STOPWORDS = {
    "a", "an", "the", "in", "on", "for", "to", "of", "with", "from", "this",
    "that", "it", "is", "are", "be", "and", "or", "as", "by", "at", "all",
    "any", "code", "calls", "call", "method", "methods", "function", "functions",
    "module", "modules", "library", "package", "api", "use", "using", "new",
    "old", "direct", "directly", "raw", "plain", "unsafe", "untrusted",
}

_HUNK_HEADER_RE = re.compile(r"^@@\s+-\d+(?:,\d+)?\s+\+(\d+)(?:,\d+)?\s+@@")


@dataclass
class DiffHunkFile:
    """Changed file extracted from a unified diff with its 1-based added lines."""

    path: str
    added_lines: list[tuple[int, str]] = field(default_factory=list)


def parse_unified_diff(diff_text: str) -> list[DiffHunkFile]:
    """Parse standard unified diff text into per-file added `(line_no, line_text)` entries."""
    files_by_path: dict[str, DiffHunkFile] = {}
    order: list[str] = []
    current_path: str | None = None
    new_line_no: int | None = None

    for raw_line in diff_text.splitlines():
        if raw_line.startswith("diff --git "):
            current_path = None
            new_line_no = None
            continue

        if raw_line.startswith("+++ "):
            target = raw_line[4:].strip()
            if target == "/dev/null":
                current_path = None
                new_line_no = None
                continue
            if target.startswith("b/"):
                target = target[2:]
            target = target.replace("\\", "/").lstrip("./")
            current_path = target
            if target not in files_by_path:
                files_by_path[target] = DiffHunkFile(path=target)
                order.append(target)
            new_line_no = None
            continue

        if raw_line.startswith("--- "):
            continue

        hunk_match = _HUNK_HEADER_RE.match(raw_line)
        if hunk_match:
            new_line_no = int(hunk_match.group(1))
            continue

        if current_path is None or new_line_no is None:
            continue

        if raw_line.startswith("\\"):
            # "\ No newline at end of file"
            continue

        if raw_line.startswith("+"):
            files_by_path[current_path].added_lines.append((new_line_no, raw_line[1:]))
            new_line_no += 1
        elif raw_line.startswith("-"):
            # Removed line does not advance new file line counter.
            continue
        elif raw_line.startswith(" "):
            new_line_no += 1

    return [files_by_path[p] for p in order]


def _extract_forbidden_tokens(text: str) -> list[str]:
    """Extract forbidden code tokens/calls (including hyphenated, scoped, and conjunction lists)."""
    if not text:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for match in _NEGATIVE_RULE_RE.finditer(text):
        clause = _CLAUSE_STOP_RE.split(match.group(1), maxsplit=1)[0]
        for part in _LIST_SPLIT_RE.split(clause):
            part = part.strip().strip("`'\"")
            if not part:
                continue
            tok_m = _SINGLE_TOK_RE.match(part)
            if not tok_m:
                continue
            raw = tok_m.group(1).strip().strip("`'\"")
            if not raw:
                continue
            if raw.endswith("()"):
                raw = raw[:-1]  # normalize eval() -> eval(
            else:
                raw = raw.rstrip(".-/")
            base = raw.rstrip("(").lower()
            if len(base) < 2 or base in _TOKEN_STOPWORDS:
                continue
            key = raw.lower()
            if key not in seen:
                seen.add(key)
                tokens.append(raw)
    return tokens


def _compile_token_pattern(token: str) -> re.Pattern[str]:
    """Compile a boundary-aware regex matching a forbidden token or call."""
    if token.endswith("("):
        stem = token[:-1]
        return re.compile(rf"(?<!\w){re.escape(stem)}\s*\(")
    return re.compile(rf"(?<![\w@-]){re.escape(token)}(?![\w-])")


def _predicate_clean(predicate: Any) -> str:
    return re.sub(r"^unmapped:", "", str(predicate or "")).strip().lower()


def _resolve_quote_text(mm: MemoryMesh, fact: dict[str, Any]) -> str:
    quote = str(fact.get("quote") or "").strip()
    if quote:
        return quote
    try:
        resolver = getattr(mm, "_batch_quote_resolver", None)
        if callable(resolver):
            fn = resolver([fact])
            return str(fn(fact) or "").strip()
    except Exception:
        pass
    return ""


def _read_git_diff(repo_root: Path, base_ref: str | None) -> str:
    cmd = ["git", "diff", f"{base_ref}...HEAD"] if base_ref else ["git", "diff", "HEAD"]
    proc = subprocess.run(
        cmd,
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        raise RuntimeError(f"git diff failed ({' '.join(cmd)}): {stderr}")
    return proc.stdout


def _compute_blast_radius(
    mm: MemoryMesh,
    changed_files: list[str],
    *,
    project_id: str | None,
    repo_root: Path,
) -> dict[str, dict[str, Any]]:
    db_path = getattr(getattr(mm, "store", None), "db_path", None)
    if not db_path or not changed_files:
        return {}

    try:
        from memorymesh.codegraph.store import CodeGraphStore

        cg = CodeGraphStore(db_path)
    except Exception:
        return {}

    proj = project_id or repo_root.name
    results: dict[str, dict[str, Any]] = {}
    for relpath in changed_files:
        try:
            rep = cg.impact(proj, relpath)
            cross_repo = list(getattr(rep, "cross_repo_dependents", ()) or ())
            results[relpath] = {
                "direct_importers": list(getattr(rep, "direct_importers", ()) or ()),
                "transitive_importers": list(getattr(rep, "transitive_importers", ()) or ()),
                "related_tests": list(getattr(rep, "related_tests", ()) or ()),
                "cross_repo_dependents": cross_repo,
            }
        except Exception:
            results[relpath] = {
                "direct_importers": [],
                "transitive_importers": [],
                "related_tests": [],
                "cross_repo_dependents": [],
            }
    return results


def _render_markdown(result: dict[str, Any]) -> str:
    ok = bool(result.get("ok"))
    status = "PASS" if ok else "FAIL"
    lines: list[str] = [
        f"## MemoryMesh Verify Diff — {status}",
        "",
    ]
    if result.get("base_ref"):
        lines.append(f"- **Base ref:** `{result['base_ref']}`")
    changed = result.get("changed_files") or []
    lines.append(f"- **Changed files:** {len(changed)}")
    violations = result.get("violations") or []
    warnings = result.get("warnings") or []
    lines.append(f"- **Violations:** {len(violations)}")
    lines.append(f"- **Warnings:** {len(warnings)}")
    lines.append("")

    if violations:
        lines.append("### Violations")
        lines.append("")
        lines.append("| File:Line | Rule | Line | Fact |")
        lines.append("|---|---|---|---|")
        for v in violations:
            loc = f"`{v.get('file')}:{v.get('line_no')}`"
            pred = v.get("predicate") or ""
            val = str(v.get("value") or "").replace("|", "\\|")
            lt = str(v.get("line_text") or "").strip().replace("|", "\\|")
            fid = v.get("fact_id") or ""
            lines.append(f"| {loc} | `{pred}`: {val} | `{lt}` | `{fid}` |")
        lines.append("")

    if warnings:
        lines.append("### Warnings")
        lines.append("")
        for w in warnings:
            loc = f"{w.get('file')}:{w.get('line_no')}" if w.get("file") else "diff"
            lines.append(f"- **`{loc}`**: {w.get('message') or w.get('detail') or w.get('value')}")
        lines.append("")

    blast = result.get("blast_radius") or {}
    has_impact = any(
        b.get("direct_importers")
        or b.get("transitive_importers")
        or b.get("related_tests")
        or b.get("cross_repo_dependents")
        for b in blast.values()
    )
    if blast and has_impact:
        lines.append("### Blast Radius")
        lines.append("")
        for relpath, info in blast.items():
            parts = []
            if info.get("direct_importers"):
                parts.append(f"direct importers: {len(info['direct_importers'])}")
            if info.get("transitive_importers"):
                parts.append(f"transitive importers: {len(info['transitive_importers'])}")
            if info.get("related_tests"):
                parts.append(f"related tests: {len(info['related_tests'])}")
            if info.get("cross_repo_dependents"):
                parts.append(f"cross-repo dependents: {len(info['cross_repo_dependents'])}")
            if parts:
                lines.append(f"- **`{relpath}`**: " + ", ".join(parts))
        lines.append("")

    if not violations and not warnings:
        lines.append("No MemoryMesh invariant violations or draft contradictions detected in added lines.")
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _render_text(result: dict[str, Any]) -> str:
    status = "PASS" if result.get("ok") else "FAIL"
    lines = [
        f"memorymesh verify-diff: {status} "
        f"(files={len(result.get('changed_files') or [])}, "
        f"violations={len(result.get('violations') or [])}, "
        f"warnings={len(result.get('warnings') or [])})"
    ]
    for v in result.get("violations") or []:
        lines.append(
            f"  [VIOLATION] {v['file']}:{v['line_no']} "
            f"({v.get('entity_id')}.{v.get('predicate')} = {v.get('value')!r}): "
            f"{v['line_text'].strip()}"
        )
        if v.get("quote"):
            lines.append(f"              quote: {v['quote']}")
    for w in result.get("warnings") or []:
        loc = f"{w['file']}:{w['line_no']}" if w.get("file") else "diff"
        lines.append(f"  [WARNING]   {loc}: {w.get('message') or w.get('detail') or w.get('value')}")
    blast = result.get("blast_radius") or {}
    for relpath, info in blast.items():
        if (
            info.get("direct_importers")
            or info.get("transitive_importers")
            or info.get("related_tests")
            or info.get("cross_repo_dependents")
        ):
            lines.append(
                f"  [IMPACT]    {relpath}: "
                f"direct={len(info.get('direct_importers') or [])} "
                f"transitive={len(info.get('transitive_importers') or [])} "
                f"tests={len(info.get('related_tests') or [])} "
                f"cross_repo={len(info.get('cross_repo_dependents') or [])}"
            )
    return "\n".join(lines)


def verify_diff(
    repo_root: Path,
    mm: MemoryMesh,
    *,
    base_ref: str | None = None,
    diff_text: str | None = None,
    project_id: str | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Verify added/modified diff lines against active MemoryMesh facts and compute blast radius."""
    raw_diff = diff_text if diff_text is not None else _read_git_diff(repo_root, base_ref)
    hunk_files = parse_unified_diff(raw_diff)
    changed_files = [hf.path for hf in hunk_files]

    violations: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    seen_violations: set[tuple[str, int, str, str]] = set()

    # 1. Load active facts and extract negative rules for invariant/constraint/convention/decision.
    all_facts = list(mm.store.list_facts())
    active_facts = [f for f in all_facts if str(f.get("status") or "").upper() == "ACTIVE"]

    compiled_rules: list[tuple[dict[str, Any], str, re.Pattern[str], str]] = []
    for fact in active_facts:
        pred = _predicate_clean(fact.get("predicate"))
        if pred not in _NEGATIVE_PREDICATES:
            continue
        value_str = str(fact.get("value") or "")
        tokens = _extract_forbidden_tokens(value_str)
        if not tokens:
            continue
        quote_str = _resolve_quote_text(mm, fact)
        for tok in tokens:
            compiled_rules.append((fact, tok, _compile_token_pattern(tok), quote_str))

    for hf in hunk_files:
        if _is_doc_file(hf.path):
            continue
        for line_no, line_text in hf.added_lines:
            if _is_comment_line(line_text):
                continue
            for fact, tok, pat, quote_str in compiled_rules:
                if pat.search(line_text):
                    fid = str(fact.get("fact_id") or "")
                    dedup_key = (hf.path, line_no, fid, tok.lower())
                    if dedup_key in seen_violations:
                        continue
                    seen_violations.add(dedup_key)
                    violations.append(
                        {
                            "kind": "NEGATIVE_RULE_VIOLATION",
                            "file": hf.path,
                            "line_no": line_no,
                            "line_text": line_text,
                            "token": tok,
                            "fact_id": fid,
                            "entity_id": str(fact.get("entity_id") or ""),
                            "predicate": str(fact.get("predicate") or ""),
                            "value": str(fact.get("value") or ""),
                            "quote": quote_str,
                            "message": (
                                f"Added line matches forbidden token '{tok}' from "
                                f"{fact.get('entity_id')}.{fact.get('predicate')} = '{fact.get('value')}'"
                            ),
                        }
                    )

    # 2. Run MemoryMesh draft verifier across added lines / hunks.
    line_index: list[tuple[str, int, str]] = [
        (hf.path, line_no, line_text)
        for hf in hunk_files
        for line_no, line_text in hf.added_lines
        if line_text.strip()
    ]
    if line_index:
        combined_text = "\n".join(lt for _, _, lt in line_index)
        draft_res: dict[str, Any] = {}
        try:
            verify_fn = getattr(mm, "verify_draft", None)
            if callable(verify_fn):
                draft_res = verify_fn(combined_text, project=project_id) or {}
            else:
                from memorymesh.core.semantic_contradiction import verify_draft_against_memory

                draft_res = verify_draft_against_memory(combined_text, active_facts) or {}
        except TypeError:
            try:
                draft_res = mm.verify_draft(combined_text) or {}  # type: ignore[call-arg]
            except Exception:
                draft_res = {}
        except Exception:
            draft_res = {}

        seen_warnings: set[tuple[str, int, str]] = set()
        for issue in draft_res.get("contradictions") or []:
            sent = str(issue.get("sentence") or "").strip()
            matched_file = ""
            matched_line = 0
            matched_text = sent
            for fpath, lno, ltxt in line_index:
                if sent and (sent in ltxt or ltxt.strip() in sent):
                    matched_file = fpath
                    matched_line = lno
                    matched_text = ltxt
                    break
            issue_kind = str(issue.get("kind") or "DRAFT_CONTRADICTION")
            if issue_kind in {"DRAFT_NEGATION_CLASH", "DRAFT_PROHIBITED_RULE_VIOLATION"}:
                if (matched_file and _is_doc_file(matched_file)) or _is_comment_line(matched_text):
                    continue
            fid = str(issue.get("active_fact_id") or issue.get("fact_id") or "")
            wkey = (matched_file, matched_line, fid)
            if wkey in seen_warnings:
                continue
            seen_warnings.add(wkey)
            warnings.append(
                {
                    "kind": issue_kind,
                    "file": matched_file,
                    "line_no": matched_line,
                    "line_text": matched_text,
                    "fact_id": fid,
                    "entity_id": str(issue.get("entity_id") or ""),
                    "predicate": str(issue.get("predicate") or ""),
                    "value": str(issue.get("active_value") or issue.get("value") or ""),
                    "quote": str(issue.get("active_quote") or issue.get("quote") or ""),
                    "message": str(issue.get("detail") or ""),
                }
            )

    # 3. Compute blast radius for each changed file (fail-safe if no CodeGraph exists).
    blast_radius = _compute_blast_radius(mm, changed_files, project_id=project_id, repo_root=repo_root)

    ok = len(violations) == 0 and (not strict or len(warnings) == 0)
    result: dict[str, Any] = {
        "ok": ok,
        "base_ref": base_ref,
        "changed_files": changed_files,
        "violations": violations,
        "warnings": warnings,
        "blast_radius": blast_radius,
    }
    result["summary_markdown"] = _render_markdown(result)
    return result


def _resolve_db_path(repo_root: Path, db_override: str | None) -> str:
    if db_override:
        return str(Path(db_override).expanduser().resolve())
    ws = find_workspace(repo_root)
    return resolve_runtime_db_path(None, ws, os.environ)


def cmd_verify_diff(args: argparse.Namespace) -> int:
    repo_root = Path(getattr(args, "repo", None) or ".").expanduser().resolve()
    diff_text: str | None = None
    diff_file = getattr(args, "diff_file", None)
    if diff_file:
        diff_text = Path(diff_file).read_text(encoding="utf-8")

    db_path = _resolve_db_path(repo_root, getattr(args, "db", None))
    mm = MemoryMesh(db_path=db_path)
    try:
        result = verify_diff(
            repo_root,
            mm,
            base_ref=getattr(args, "base", None),
            diff_text=diff_text,
            project_id=getattr(args, "project", None),
            strict=bool(getattr(args, "strict", False)),
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    finally:
        mm.close()

    fmt = getattr(args, "format", "text")
    if fmt == "json":
        print(json.dumps(result, indent=2, default=str))
    elif fmt == "markdown":
        print(result["summary_markdown"], end="")
    else:
        print(_render_text(result))

    return 0 if result["ok"] else 1


def register_verify_diff_command(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "verify-diff",
        help="Check a git diff or patch file against active MemoryMesh invariants and compute blast radius",
    )
    p.add_argument("--db", default=None, help="Explicit SQLite database path")
    p.add_argument("--repo", default=".", help="Repository root path (default: '.')")
    p.add_argument("--base", default=None, help="Base git ref to diff against (uses git diff <base>...HEAD)")
    p.add_argument("--diff-file", dest="diff_file", default=None, help="Path to a unified diff file")
    p.add_argument(
        "--format",
        default="text",
        choices=["text", "json", "markdown"],
        help="Output format (default: text)",
    )
    p.add_argument(
        "--json",
        dest="format",
        action="store_const",
        const="json",
        help="Output as JSON (alias for --format json)",
    )
    p.add_argument("--strict", action="store_true", help="Fail (exit 1) on warnings as well as violations")
    p.add_argument("--project", default=None, help="Project ID for CodeGraph impact lookup")
    p.set_defaults(func=cmd_verify_diff)
