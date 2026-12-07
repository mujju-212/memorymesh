"""Tests for CodebaseExtractor AST, config, Markdown, secret scrubbing, and Gate 2 quotes."""

from __future__ import annotations

from pathlib import Path

from memorymesh.codebase.extractor import CodebaseExtractor
from memorymesh.codebase.scanner import CodebaseScanner
from memorymesh.core.events import ExtractionLabel


def test_extractor_python_cross_file_calls_rationale_and_gate2_quotes(tmp_path: Path) -> None:
    pkg = tmp_path / "myapp"
    pkg.mkdir()
    (pkg / "__init__.py").write_text('"""MyApp package."""\n', encoding="utf-8")
    (pkg / "auth.py").write_text(
        '"""Auth helpers."""\n\n'
        "def verify_token(token: str) -> bool:\n"
        '    """Check bearer token."""\n'
        "    return bool(token)\n",
        encoding="utf-8",
    )
    (pkg / "service.py").write_text(
        '"""Core service layer."""\n'
        "from myapp.auth import verify_token\n\n"
        "# WHY: Validate callers before touching storage with key sk-1234567890abcdef1234\n"
        "class BaseService:\n"
        "    pass\n\n"
        "class ApiService(BaseService):\n"
        "    def handle(self, req: str, items: list[str]) -> bool:\n"
        "        items.append(req)\n"
        "        return verify_token(req)\n",
        encoding="utf-8",
    )
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "myapp"\nversion = "1.2.3"\nrequires-python = ">=3.11"\ndependencies = ["pydantic>=2.0", "networkx>=3.0"]\n',
        encoding="utf-8",
    )
    (tmp_path / "README.md").write_text(
        "# MyApp\nService overview referencing `myapp/service.py` and `ApiService.handle`.\n",
        encoding="utf-8",
    )

    scanned = CodebaseScanner().scan(tmp_path).added
    extracted = CodebaseExtractor().extract_batch(scanned)
    by_path = {ef.rel_path: ef for ef in extracted}

    svc = by_path["myapp/service.py"]
    # Every quote must appear verbatim in raw_excerpt_text (Replay Gate 2 invariant)
    assert svc.claims
    for cs in svc.claims:
        assert cs.quote in svc.raw_excerpt_text

    # Secrets must be scrubbed from both quotes and excerpts
    assert "sk-1234567890abcdef1234" not in svc.raw_excerpt_text
    assert "[REDACTED_API_KEY]" in svc.raw_excerpt_text

    # Rationale note, inheritance, import, and cross-file EXTRACTED call
    rationale = [c for c in svc.claims if c.predicate == "rationale_note"]
    assert any("Validate callers" in c.value for c in rationale)
    inherits = [c for c in svc.claims if c.predicate == "inherits_from"]
    assert any(c.value == "code:symbol:myapp.service.BaseService" for c in inherits)
    calls = [c for c in svc.claims if c.predicate == "calls_symbol" and c.subject == "code:symbol:myapp.service.ApiService.handle"]
    assert any(c.value == "code:symbol:myapp.auth.verify_token" and c.extraction_label == ExtractionLabel.EXTRACTED for c in calls)
    # Noisy builtin list.append must not pollute calls_symbol
    assert not any(c.value.endswith("append") for c in calls)

    # Config extraction
    cfg = by_path["pyproject.toml"]
    deps = {c.value for c in cfg.claims if c.predicate == "package_dependency"}
    assert {"pydantic", "networkx"} <= deps
    assert any(c.predicate == "version" and c.value == "1.2.3" for c in cfg.claims)

    # Markdown references link back to active code modules/symbols via depends_on
    readme = by_path["README.md"]
    refs = [c for c in readme.claims if c.predicate == "imports_module"]
    assert any(c.value == "code:module:myapp.service" and c.depends_on for c in refs)
    assert any(c.value == "code:symbol:myapp.service.ApiService.handle" and c.depends_on for c in refs)
