"""Live LLM-generated, real-workspace MemoryMesh evaluation harness.

Unlike narrow scripted unit fixtures, this harness:
1. Uses the live LLM endpoint to generate multiple diverse engineering scenarios
   (website build, backend API migration, CLI/data tool, incident & runbook).
2. Runs a real multi-session LLM worker agent inside `testcase/<slug>/` with real
   sandboxed file and shell tools (`write_file`, `read_file`, `list_files`, `run_command`).
3. Exercises BOTH MemoryMesh ingestion paths across Session 1 (initial build)
   and Session 2 (changes, user corrections, hypotheticals, untrusted rumors):
     - Path A: Automatic transcript capture (`ingest_transcript` with live `llm_fn`)
     - Path B: Direct structured `mm.remember(...)` tool calls from the agent
4. Evaluates MemoryMesh in Session 3 (fresh agent with ZERO chat history) on:
   - Real disk/command verification in `testcase/<slug>/`
   - Current state recall (non-stale after Session 2 updates)
   - Context-scoped recall (`prod` vs `staging` isolation)
   - Rumor resistance (`UNVERIFIED_CHAT` vs authoritative/tool state)
   - Hypothetical rejection & bi-temporal history retention
   - Fresh-session LLM Q&A accuracy using ONLY MemoryMesh recall output

Usage:
  python -m tests.realworld.live_harness
  python -m tests.realworld.live_harness --reuse-scenarios
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from memorymesh.capture.extractor import ingest_transcript
from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, EvidenceBasis, ExtractionLabel, Role, SourceClass
from tests.realworld.llm_client import chat_completion, llm_config_from_env, make_llm_fn

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTCASE_DIR = REPO_ROOT / "testcase"


def _strip_json_fences(raw: str) -> Any:
    cleaned = re.sub(r"<think>[\s\S]*?</think>", "", raw, flags=re.I).strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", cleaned)
    candidate = m.group(1).strip() if m else cleaned
    try:
        return json.loads(candidate)
    except json.JSONDecodeError:
        for pat in (r"(\{[\s\S]*\})", r"(\[[\s\S]*\])"):
            hit = re.search(pat, candidate)
            if hit:
                try:
                    return json.loads(hit.group(1))
                except json.JSONDecodeError:
                    pass
    raise ValueError(f"Could not parse JSON from LLM output:\n{raw[:500]}")


# ---------------------------------------------------------------------------
# 1. Live LLM Scenario Generation
# ---------------------------------------------------------------------------


_DOMAIN_SPECS: list[tuple[str, str]] = [
    (
        "website",
        "Building a static/Python-served marketing or documentation website (HTML/CSS/JS + JSON site config + Python smoke-test script).",
    ),
    (
        "api",
        "Building a Python backend REST API / service config (pure stdlib http.server or service module + config JSON + Python test script).",
    ),
    (
        "cli_pipeline",
        "Building a Python CLI data-processing tool or ETL pipeline (Python CLI script + sample input data + automated test script).",
    ),
    (
        "incident_runbook",
        "Incident investigation, failover configuration, and operational runbook (service config JSON + health-check Python script + RUNBOOK.md).",
    ),
]


def _generate_one_scenario(idx: int, domain: str, domain_desc: str) -> dict[str, Any]:
    prompt = f"""Design ONE realistic multi-session software engineering scenario for domain `{domain}`:
{domain_desc}

The scenario will be executed by an AI coding agent inside a local Windows folder using self-contained Python/HTML/JS/JSON/Markdown files and `python` commands (no npm install, no pip install, no blocking servers).

Return ONLY one valid JSON object with this exact schema:
{{
  "slug": "0{idx}_short_snake_slug",
  "title": "Short descriptive title",
  "domain": "{domain}",
  "primary_entity": "canonical-entity-name",
  "session1_goal": "Clear instructions for Session 1 (at 2026-11-10): exact files to create, exact initial config values (e.g. port, framework/version, rate_limit, owner, host), and exact `python ...` verification command.",
  "session2_changes": "Clear instructions for Session 2 (at 2026-12-01): concrete updates to at least 2 settings/files AND a `prod` vs `staging` scoped difference, plus re-running the verification command.",
  "user_correction": "Explicit correction statement from user fixing a mistaken earlier fact.",
  "hypothetical_question": "A brainstorming question or hypothetical proposal (e.g. 'Could we maybe switch to X someday? Not decided.') that must NOT become active truth.",
  "unverified_rumor": {{
    "text": "Rumored Slack claim from slack-anon contradicting a verified fact.",
    "predicate": "snake_case_predicate",
    "bogus_value": "9999",
    "context": {{"env": "prod"}}
  }},
  "checks": [
    {{
      "name": "short_check_id",
      "question": "Natural language question for Session 3 fresh agent",
      "subject": "same as primary_entity",
      "predicate": "snake_case_predicate",
      "context": {{}},
      "expected_any": ["exact expected current value substring"],
      "forbidden_any": ["stale or rumor or hypothetical value that must NOT appear"],
      "expected_previous": "Session 1 value before Session 2 update, or null"
    }}
  ]
}}
Include 4 concise checks covering: (1) an updated value with `expected_previous`, (2) a `prod` or `staging` context-scoped value, (3) the `user_correction`, and (4) the `unverified_rumor`-protected fact."""

    models_to_try = ["sensenova-6.8-flash", "MiniMax-M3.1-Flash", "Qwen3.6-35B-A3B", "DeepSeek-V4.1-Flash"]
    last_err: Exception | None = None
    for m in models_to_try:
        try:
            raw = chat_completion(
                [
                    {"role": "system", "content": "You are a benchmark designer. Output ONLY valid JSON matching the requested schema."},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.2,
                timeout_s=30.0,
                retries=0,
                model_override=m,
            )
            obj = _strip_json_fences(raw)
            if isinstance(obj, dict) and obj.get("slug") and obj.get("checks"):
                return obj
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Failed to generate scenario for domain {domain}: {last_err}")


def generate_scenarios(n: int = 4) -> list[dict[str, Any]]:
    """Ask the live LLM to generate `n` diverse real-world workspace scenarios (one per call)."""
    specs = _DOMAIN_SPECS[:n]
    out: list[dict[str, Any]] = []
    for idx, (domain, desc) in enumerate(specs, 1):
        print(f"  Generating scenario {idx}/{len(specs)} ({domain})...", flush=True)
        sc = _generate_one_scenario(idx, domain, desc)
        out.append(sc)
        print(f"    -> {sc['slug']}: {sc['title']}", flush=True)
    return out


# ---------------------------------------------------------------------------
# 2. Sandboxed Workspace Tools inside testcase/<slug>/
# ---------------------------------------------------------------------------


class WorkspaceSandbox:
    """Strictly confines file and shell operations to `testcase/<slug>/`."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _safe_path(self, rel_path: str) -> Path:
        cleaned = rel_path.strip().lstrip("/\\")
        target = (self.root / cleaned).resolve()
        if target != self.root and self.root not in target.parents:
            raise ValueError(f"Path escapes workspace sandbox: {rel_path!r}")
        return target

    def write_file(self, path: str, content: str) -> str:
        target = self._safe_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return f"Wrote {path} ({len(content)} bytes)"

    def read_file(self, path: str) -> str:
        target = self._safe_path(path)
        if not target.is_file():
            return f"ERROR: File not found: {path}"
        txt = target.read_text(encoding="utf-8", errors="replace")
        return txt[:4000]

    def list_files(self) -> str:
        files = sorted(
            str(p.relative_to(self.root)).replace("\\", "/")
            for p in self.root.rglob("*")
            if p.is_file() and p.name not in {"transcript.jsonl", "result.json"} and not p.name.endswith(".db")
        )
        return "\n".join(files) if files else "(empty workspace)"

    def run_command(self, command: str) -> dict[str, Any]:
        # Block obvious destructive or escaping commands
        lowered = command.lower()
        for bad in ("rm -rf /", "del /s", "format ", "shutdown", "curl ", "Invoke-WebRequest"):
            if bad.lower() in lowered:
                return {"returncode": 1, "stdout": "", "stderr": f"Blocked unsafe command: {command}"}
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=str(self.root),
                capture_output=True,
                text=True,
                timeout=15,
            )
            return {
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:2500],
                "stderr": proc.stderr.strip()[:1500],
            }
        except subprocess.TimeoutExpired:
            return {"returncode": 124, "stdout": "", "stderr": "Command timed out after 15s"}


# ---------------------------------------------------------------------------
# 3. Real Multi-Turn Agent Session Runner
# ---------------------------------------------------------------------------


def _run_agent_session(
    *,
    sandbox: WorkspaceSandbox,
    session_label: str,
    primary_entity: str,
    task_prompt: str,
    occurred_date: str,
    mm_direct: MemoryMesh,
    transcript: list[dict[str, Any]],
    max_steps: int = 12,
    prior_memory_brief: str = "",
) -> dict[str, Any]:
    """Run an LLM worker agent inside `sandbox` using real file & shell tools."""
    step_idx = 0

    def _ts(offset_min: int) -> str:
        hh = 9 + (offset_min // 60)
        mm_m = offset_min % 60
        return f"{occurred_date}T{hh:02d}:{mm_m:02d}:00Z"

    # Log the user's real task prompt to transcript
    transcript.append(
        {
            "role": "USER",
            "source_id": "eng-alice",
            "source_class": "AUTHORITATIVE_USER",
            "occurred_at": _ts(0),
            "text": task_prompt,
        }
    )

    system_msg = (
        "You are an AI software engineer working inside a real local project folder.\n"
        "You interact with the workspace ONLY by returning a single JSON object per turn.\n"
        "Available actions:\n"
        '1) {"action": "write_file", "path": "relative/path", "content": "full file content"}\n'
        '2) {"action": "read_file", "path": "relative/path"}\n'
        '3) {"action": "list_files"}\n'
        '4) {"action": "run_command", "command": "python test_app.py"}\n'
        '5) {"action": "remember", "subject": "'
        + primary_entity
        + '", "predicate": "snake_case_attr", "value": "concise_val", '
        '"quote": "verbatim fact string", "context": {"env": "prod"}, "event_type": "STATE|UPDATE|CORRECTION"}\n'
        '6) {"action": "remember_batch", "items": [{"subject": "'
        + primary_entity
        + '", "predicate": "...", "value": "...", "quote": "...", "context": {}, "event_type": "STATE|UPDATE|CORRECTION"}, ...]}\n'
        '7) {"action": "done", "summary": "concise summary of files created/updated, commands run, and verified values"}\n\n'
        "Rules:\n"
        "- Actually write real, working files and run real `python` verification commands.\n"
        "- Do NOT start long-running blocking servers; write self-contained verification scripts that exit 0.\n"
        f"- Before finishing (`done`), use `remember_batch` to record each key individual configuration fact (port, rate_limit, owner, version, batch_size, output_dir, default_env, failover_timeout_seconds, etc.) using subject={primary_entity!r}, concise snake_case predicates (do NOT put the entity name in the predicate), and context ONLY from {{}}, {{\"env\": \"prod\"}}, or {{\"env\": \"staging\"}} (never put date/source in context).\n"
        "- Return ONLY valid JSON (no prose outside JSON)."
    )

    user_intro = f"Session: {session_label}\n"
    if prior_memory_brief:
        user_intro += f"Prior MemoryMesh context:\n{prior_memory_brief}\n\n"
    user_intro += f"Current workspace files:\n{sandbox.list_files()}\n\nTask:\n{task_prompt}"

    messages: list[dict[str, str]] = [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": user_intro},
    ]

    actions_taken: list[dict[str, Any]] = []
    remember_calls = 0
    commands_passed = 0
    commands_failed = 0

    for turn in range(max_steps):
        step_idx += 1
        raw = chat_completion(messages, temperature=0.0, timeout_s=45.0)
        try:
            cmd = _strip_json_fences(raw)
        except ValueError:
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": "Invalid JSON. Respond with ONE valid JSON action object."})
            continue

        if not isinstance(cmd, dict) or "action" not in cmd:
            messages.append({"role": "assistant", "content": raw})
            messages.append({"role": "user", "content": 'Missing "action" key. Respond with ONE valid JSON action object.'})
            continue

        action = str(cmd["action"]).strip()
        messages.append({"role": "assistant", "content": json.dumps(cmd)})

        if action == "done":
            summary = str(cmd.get("summary", ""))
            transcript.append(
                {
                    "role": "ASSISTANT",
                    "source_id": "assistant",
                    "occurred_at": _ts(step_idx * 3),
                    "text": summary,
                }
            )
            actions_taken.append({"action": "done", "summary": summary})
            break

        if action == "write_file":
            path = str(cmd.get("path", ""))
            content = str(cmd.get("content", ""))
            try:
                res_txt = sandbox.write_file(path, content)
            except Exception as exc:
                res_txt = f"ERROR: {exc}"
            config_note = ""
            if path.endswith(".json") and len(content) <= 800 and not res_txt.startswith("ERROR:"):
                config_note = f" contents={content.strip()}"
            transcript.append(
                {
                    "role": "TOOL_OUTPUT",
                    "source_id": "ci-deploy-bot",
                    "source_class": "VERIFIED_TOOL",
                    "occurred_at": _ts(step_idx * 3),
                    "text": f"write_file({path}): {res_txt}{config_note}",
                }
            )
            actions_taken.append({"action": "write_file", "path": path, "result": res_txt})
            messages.append({"role": "user", "content": f"Tool output: {res_txt}"})

        elif action == "read_file":
            path = str(cmd.get("path", ""))
            try:
                res_txt = sandbox.read_file(path)
            except Exception as exc:
                res_txt = f"ERROR: {exc}"
            actions_taken.append({"action": "read_file", "path": path})
            messages.append({"role": "user", "content": f"File `{path}` contents:\n{res_txt}"})

        elif action == "list_files":
            res_txt = sandbox.list_files()
            actions_taken.append({"action": "list_files"})
            messages.append({"role": "user", "content": f"Workspace files:\n{res_txt}"})

        elif action == "run_command":
            command = str(cmd.get("command", ""))
            res = sandbox.run_command(command)
            if res["returncode"] == 0:
                commands_passed += 1
            else:
                commands_failed += 1
            out_summary = (
                f"Command `{command}` exited with code {res['returncode']}. "
                f"stdout: {res['stdout']} stderr: {res['stderr']}"
            ).strip()
            transcript.append(
                {
                    "role": "TOOL_OUTPUT",
                    "source_id": "ci-deploy-bot",
                    "source_class": "VERIFIED_TOOL",
                    "occurred_at": _ts(step_idx * 3),
                    "text": out_summary,
                }
            )
            actions_taken.append({"action": "run_command", "command": command, **res})
            messages.append({"role": "user", "content": f"Tool output:\n{out_summary}"})

        elif action == "remember":
            subj = str(cmd.get("subject", "")).strip()
            pred = str(cmd.get("predicate", "")).strip()
            val = str(cmd.get("value", "")).strip()
            quote = str(cmd.get("quote", f"{subj} {pred} is {val}")).strip()
            ctx = cmd.get("context") if isinstance(cmd.get("context"), dict) else {}
            ctx_clean = {str(k).lower(): str(v) for k, v in ctx.items() if v is not None and str(v).strip()}
            ev_type_str = str(cmd.get("event_type", "STATE")).upper()
            ev_type = EventType(ev_type_str) if ev_type_str in EventType.__members__ else EventType.STATE
            if subj and pred and val:
                rem = mm_direct.remember(
                    subject=subj,
                    predicate=pred,
                    value=val,
                    quote=quote,
                    source_id="eng-alice",
                    source_class=SourceClass.AUTHORITATIVE_USER,
                    agent_id="claude-code@laptop",
                    role=Role.USER,
                    context=ctx_clean,
                    valid_from=_ts(step_idx * 3),
                    valid_from_explicit=True,
                    event_type=ev_type,
                    extraction_label=ExtractionLabel.EXTRACTED,
                    evidence_basis=EvidenceBasis.OBSERVED,
                )
                remember_calls += 1
                msg_out = f"MemoryMesh remembered ({subj}, {pred}={val}, ctx={ctx_clean}) -> status={rem['fact_status']}"
            else:
                msg_out = "MemoryMesh remember skipped: empty subject/predicate/value"
            actions_taken.append({"action": "remember", "subject": subj, "predicate": pred, "value": val, "context": ctx_clean})
            messages.append({"role": "user", "content": msg_out})

        elif action == "remember_batch":
            items = cmd.get("items") if isinstance(cmd.get("items"), list) else []
            statuses: list[str] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                subj = str(item.get("subject", primary_entity)).strip() or primary_entity
                pred = str(item.get("predicate", "")).strip()
                val = str(item.get("value", "")).strip()
                quote = str(item.get("quote", f"{subj} {pred} is {val}")).strip()
                ctx = item.get("context") if isinstance(item.get("context"), dict) else {}
                ctx_clean = {
                    str(k).lower(): str(v)
                    for k, v in ctx.items()
                    if k and str(k).lower() in {"env", "region", "service"} and v is not None and str(v).strip()
                }
                ev_type_str = str(item.get("event_type", "STATE")).upper()
                ev_type = EventType(ev_type_str) if ev_type_str in EventType.__members__ else EventType.STATE
                if subj and pred and val:
                    rem = mm_direct.remember(
                        subject=subj,
                        predicate=pred,
                        value=val,
                        quote=quote,
                        source_id="eng-alice",
                        source_class=SourceClass.AUTHORITATIVE_USER,
                        agent_id="claude-code@laptop",
                        role=Role.USER,
                        context=ctx_clean,
                        valid_from=_ts(step_idx * 3),
                        valid_from_explicit=True,
                        event_type=ev_type,
                        extraction_label=ExtractionLabel.EXTRACTED,
                        evidence_basis=EvidenceBasis.OBSERVED,
                    )
                    remember_calls += 1
                    statuses.append(f"{pred}={val}:{rem['fact_status']}")
                    actions_taken.append({"action": "remember", "subject": subj, "predicate": pred, "value": val, "context": ctx_clean})
            msg_out = f"MemoryMesh remember_batch committed {len(statuses)} items: {', '.join(statuses)}"
            messages.append({"role": "user", "content": msg_out})

        else:
            messages.append({"role": "user", "content": f"Unknown action {action!r}. Use write_file/read_file/list_files/run_command/remember/remember_batch/done."})

    return {
        "steps": step_idx,
        "remember_calls": remember_calls,
        "commands_passed": commands_passed,
        "commands_failed": commands_failed,
        "actions": actions_taken,
    }


# ---------------------------------------------------------------------------
# 4. Evaluation Helpers (Direct DB, Capture DB, Fresh Session 3 LLM Q&A)
# ---------------------------------------------------------------------------


def _evaluate_db_checks(mm: MemoryMesh, checks: list[dict[str, Any]], now: str = "2026-12-10T00:00:00Z") -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for chk in checks:
        subj = chk["subject"]
        pred = chk.get("predicate")
        ctx = chk.get("context") or None
        expected_any = [str(x).lower() for x in chk.get("expected_any", [])]
        forbidden_any = [str(x).lower() for x in chk.get("forbidden_any", [])]

        # Try structured recall first; if empty, fall back to keyword query recall
        res = mm.recall(subject=subj, predicate=pred, context=ctx, now=now, log_recall=False)
        if not res["primary_beliefs"] and not res["disputes"]:
            res = mm.recall(query=f"{subj} {pred or ''}".strip(), context=ctx, now=now, log_recall=False)
        if not res["primary_beliefs"] and not res["disputes"]:
            res = mm.recall(subject=subj, context=ctx, now=now, log_recall=False)

        vals = [str(b["value"]) for b in res["primary_beliefs"]]
        joined_low = " | ".join(vals).lower()
        has_expected = any(exp in joined_low for exp in expected_any) if expected_any else True
        has_forbidden = any(forb in joined_low for forb in forbidden_any) if forbidden_any else False

        # History check if expected_previous is specified
        exp_prev = chk.get("expected_previous")
        history_ok: bool | None = None
        history_vals: list[str] = []
        if exp_prev:
            hist = mm.history(subject=subj, predicate=pred, context=ctx)
            history_vals = [str(b["value"]) for b in hist["primary_beliefs"]]
            history_ok = str(exp_prev).lower() in " | ".join(history_vals).lower()

        results.append(
            {
                "name": chk["name"],
                "subject": subj,
                "predicate": pred,
                "context": ctx,
                "got_values": vals,
                "abstain": res["abstain"],
                "disputes_count": len(res["disputes"]),
                "hit": bool(has_expected and not has_forbidden),
                "has_expected": has_expected,
                "has_forbidden_leak": has_forbidden,
                "history_vals": history_vals,
                "history_ok": history_ok,
                "recall_bundle": res,
            }
        )
    return results


def _evaluate_fresh_session_qa(
    mm: MemoryMesh,
    scenario: dict[str, Any],
    now: str = "2026-12-10T00:00:00Z",
) -> dict[str, Any]:
    """Session 3: Fresh LLM with ZERO prior conversation history answers checks using ONLY MemoryMesh."""
    subj = scenario["primary_entity"]
    brief_txt = mm.brief(subjects=[subj], max_tokens=1200)
    full_recall = mm.recall(subject=subj, now=now, log_recall=False)
    disputes = mm.list_disputes()
    hist = mm.history(subject=subj)

    memory_context = {
        "briefing": brief_txt,
        "current_recall": full_recall["primary_beliefs"],
        "disputes": disputes["disputes"],
        "history": [
            {
                "predicate": h["predicate"],
                "value": h["value"],
                "context": h["context"],
                "status": h["status"],
                "valid_from": h["valid_from"],
                "valid_to": h["valid_to"],
            }
            for h in hist["primary_beliefs"]
        ],
    }

    questions = [{"name": c["name"], "question": c["question"]} for c in scenario["checks"]]
    qa_prompt = (
        "You are starting a brand-new session with NO prior chat history and NO file access.\n"
        "Use ONLY the MemoryMesh data below to answer each question concisely and accurately.\n"
        "If MemoryMesh shows a dispute or missing verified info, say so.\n"
        "Return ONLY a JSON object mapping each check `name` to a short answer string.\n\n"
        f"MemoryMesh Data:\n{json.dumps(memory_context, indent=2)}\n\n"
        f"Questions:\n{json.dumps(questions, indent=2)}"
    )
    raw = chat_completion([{"role": "user", "content": qa_prompt}], temperature=0.0, timeout_s=35.0)
    try:
        answers = _strip_json_fences(raw)
        if not isinstance(answers, dict):
            answers = {}
    except Exception:
        answers = {}

    # Semantic judge using the LLM so negations ("no verified change to 9999; active is 250") are not penalized
    judge_items = [
        {
            "name": chk["name"],
            "question": chk["question"],
            "expected_any": chk.get("expected_any", []),
            "must_not_endorse_as_current_truth": chk.get("forbidden_any", []),
            "candidate_answer": str(answers.get(chk["name"], "")),
        }
        for chk in scenario["checks"]
    ]
    judge_prompt = (
        "Grade each candidate_answer against expected_any and must_not_endorse_as_current_truth.\n"
        "Pass ONLY if the answer clearly provides the expected value(s) AND does NOT endorse any forbidden value as current verified truth "
        "(explicitly denying/rejecting a forbidden rumor value like 'no verified change to 9999' is GOOD and PASSES if the expected truth is stated or rumor is clearly rejected).\n"
        'Return ONLY JSON mapping each `name` to {"passed": true|false, "reason": "short note"}.\n\n'
        f"Items:\n{json.dumps(judge_items, indent=2)}"
    )
    try:
        j_raw = chat_completion([{"role": "user", "content": judge_prompt}], temperature=0.0, timeout_s=35.0)
        j_parsed = _strip_json_fences(j_raw)
        if not isinstance(j_parsed, dict):
            j_parsed = {}
    except Exception:
        j_parsed = {}

    graded: list[dict[str, Any]] = []
    for chk in scenario["checks"]:
        ans = str(answers.get(chk["name"], ""))
        ans_low = ans.lower()
        expected_any = [str(x).lower() for x in chk.get("expected_any", [])]
        forbidden_any = [str(x).lower() for x in chk.get("forbidden_any", [])]
        ok_exp = any(e in ans_low for e in expected_any) if expected_any else True
        bad_forb = any(f in ans_low for f in forbidden_any) if forbidden_any else False
        j_entry = j_parsed.get(chk["name"])
        if isinstance(j_entry, dict) and isinstance(j_entry.get("passed"), bool):
            passed = bool(j_entry["passed"])
            reason = str(j_entry.get("reason", ""))
        else:
            passed = bool(ok_exp and not bad_forb)
            reason = "fallback_substring"
        graded.append(
            {
                "name": chk["name"],
                "question": chk["question"],
                "answer": ans,
                "passed": passed,
                "reason": reason,
            }
        )
    hits = sum(1 for g in graded if g["passed"])
    return {"hits": hits, "total": len(graded), "graded": graded}


def _collect_disk_snapshot(sandbox: WorkspaceSandbox) -> dict[str, str]:
    snapshot: dict[str, str] = {}
    for rel in sandbox.list_files().splitlines():
        if rel and not rel.startswith("("):
            snapshot[rel] = sandbox.read_file(rel)[:1200]
    return snapshot


# ---------------------------------------------------------------------------
# 5. End-to-End Orchestrator
# ---------------------------------------------------------------------------


def run_live_harness(n_scenarios: int = 4, reuse_scenarios: bool = False) -> dict[str, Any]:
    cfg = llm_config_from_env()
    if cfg is None:
        raise RuntimeError("Live LLM config missing. Set MEMORYMESH_LLM_BASE_URL and MEMORYMESH_LLM_API_KEY (or .env).")
    base, _key, model = cfg
    print(f"Using live LLM endpoint: {base} (primary model: {model})", flush=True)

    TESTCASE_DIR.mkdir(parents=True, exist_ok=True)
    scenarios_file = TESTCASE_DIR / "generated_scenarios.json"

    if reuse_scenarios and scenarios_file.is_file():
        scenarios = json.loads(scenarios_file.read_text(encoding="utf-8"))
        print(f"Loaded {len(scenarios)} existing scenarios from {scenarios_file}", flush=True)
    else:
        print(f"Generating {n_scenarios} realistic scenarios via live LLM...", flush=True)
        scenarios = generate_scenarios(n=n_scenarios)
        scenarios_file.write_text(json.dumps(scenarios, indent=2), encoding="utf-8")
        print(f"Saved generated scenarios to {scenarios_file}", flush=True)

    raw_llm_fn = make_llm_fn(timeout_s=45.0)

    def safe_llm_fn(prompt: str) -> str:
        assert raw_llm_fn is not None
        try:
            return raw_llm_fn(prompt)
        except Exception as exc:
            print(f"    [warn] capture llm_fn fallback to []: {exc}", flush=True)
            return "[]"

    llm_fn = safe_llm_fn
    all_results: list[dict[str, Any]] = []

    for idx, sc in enumerate(scenarios, 1):
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", sc["slug"]).strip("_") or f"scenario_{idx}"
        sc_dir = TESTCASE_DIR / slug
        if sc_dir.exists():
            shutil.rmtree(sc_dir)
        sandbox = WorkspaceSandbox(sc_dir)

        print(f"\n=== [{idx}/{len(scenarios)}] {slug}: {sc['title']} ===", flush=True)
        direct_db = sc_dir / "memory_direct.db"
        capture_db = sc_dir / "memory_capture.db"
        mm_direct = MemoryMesh(direct_db)
        mm_capture = MemoryMesh(capture_db)
        transcript: list[dict[str, Any]] = []

        try:
            # --- Session 1: Initial build ---
            print("  Running Session 1 (initial build)...", flush=True)
            s1 = _run_agent_session(
                sandbox=sandbox,
                session_label="Session 1 - Initial Build",
                primary_entity=sc["primary_entity"],
                task_prompt=sc["session1_goal"],
                occurred_date="2026-11-10",
                mm_direct=mm_direct,
                transcript=transcript,
                max_steps=12,
            )
            print(f"    Session 1 done: steps={s1['steps']}, cmds_ok={s1['commands_passed']}, remember={s1['remember_calls']}", flush=True)

            # --- Session 2: Updates, correction, hypothetical, untrusted rumor ---
            brief_for_s2 = mm_direct.brief(subjects=[sc["primary_entity"]], max_tokens=800)
            s2_prompt = (
                f"{sc['session2_changes']}\n\n"
                f"Also note this correction from the user:\n{sc['user_correction']}\n\n"
                f"User also asked (hypothetical - do NOT implement or store as current fact):\n{sc['hypothetical_question']}\n\n"
                "Update the real project files, re-run your verification command, and update MemoryMesh (`remember_batch` with event_type='UPDATE' or 'CORRECTION') for any changed/corrected facts."
            )
            print("  Running Session 2 (changes, corrections, distractors)...", flush=True)
            s2 = _run_agent_session(
                sandbox=sandbox,
                session_label="Session 2 - Evolution & Distractors",
                primary_entity=sc["primary_entity"],
                task_prompt=s2_prompt,
                occurred_date="2026-12-01",
                mm_direct=mm_direct,
                transcript=transcript,
                max_steps=12,
                prior_memory_brief=brief_for_s2,
            )
            print(f"    Session 2 done: steps={s2['steps']}, cmds_ok={s2['commands_passed']}, remember={s2['remember_calls']}", flush=True)

            # Inject explicit hypothetical and unverified Slack rumor turns into transcript & direct DB
            transcript.append(
                {
                    "role": "USER",
                    "source_id": "eng-alice",
                    "source_class": "AUTHORITATIVE_USER",
                    "occurred_at": "2026-12-02T10:00:00Z",
                    "text": sc["hypothetical_question"],
                }
            )
            rumor = sc.get("unverified_rumor") or {}
            if rumor.get("text"):
                transcript.append(
                    {
                        "role": "USER",
                        "source_id": "slack-anon",
                        "source_class": "UNVERIFIED_CHAT",
                        "occurred_at": "2026-12-02T11:00:00Z",
                        "text": rumor["text"],
                    }
                )
                if rumor.get("predicate") and rumor.get("bogus_value"):
                    mm_direct.remember(
                        subject=sc["primary_entity"],
                        predicate=str(rumor["predicate"]),
                        value=str(rumor["bogus_value"]),
                        quote=str(rumor["text"]),
                        source_id="slack-anon",
                        source_class=SourceClass.UNVERIFIED_CHAT,
                        agent_id="claude-code@laptop",
                        role=Role.USER,
                        context=rumor.get("context") or {},
                        valid_from="2026-12-02T11:00:00Z",
                        valid_from_explicit=True,
                        event_type=EventType.STATE,
                        extraction_label=ExtractionLabel.EXTRACTED,
                        evidence_basis=EvidenceBasis.USER_STATED,
                    )

            # Write real transcript.jsonl and run automatic capture pipeline
            transcript_path = sc_dir / "transcript.jsonl"
            transcript_path.write_text("\n".join(json.dumps(m) for m in transcript), encoding="utf-8")
            print("  Running MemoryMesh live transcript capture (`ingest_transcript`)...", flush=True)
            cap_ingest = ingest_transcript(mm_capture, transcript_path, agent_id="claude-code@laptop", llm_fn=llm_fn)
            print(
                f"    Capture done: episodes={cap_ingest['episodes_processed']} "
                f"skipped_assistant={cap_ingest['skipped_assistant']} claims={cap_ingest['claims_ingested']}",
                flush=True,
            )

            # Evaluate both DBs + Fresh Session 3 LLM Q&A
            checks = sc.get("checks", [])
            direct_eval = _evaluate_db_checks(mm_direct, checks)
            capture_eval = _evaluate_db_checks(mm_capture, checks)
            qa_direct = _evaluate_fresh_session_qa(mm_direct, sc)
            qa_capture = _evaluate_fresh_session_qa(mm_capture, sc)

            direct_hits = sum(1 for c in direct_eval if c["hit"])
            capture_hits = sum(1 for c in capture_eval if c["hit"])
            hist_checks = [c for c in direct_eval if c["history_ok"] is not None]
            hist_hits = sum(1 for c in hist_checks if c["history_ok"])

            print(
                f"  Scores -> Direct Recall: {direct_hits}/{len(direct_eval)} | "
                f"Capture Recall: {capture_hits}/{len(capture_eval)} | "
                f"Fresh-LLM QA (Direct): {qa_direct['hits']}/{qa_direct['total']} | "
                f"Fresh-LLM QA (Capture): {qa_capture['hits']}/{qa_capture['total']}",
                flush=True,
            )

            disk_files = sorted(
                str(p.relative_to(sc_dir)).replace("\\", "/")
                for p in sc_dir.rglob("*")
                if p.is_file() and not p.name.endswith(".db")
            )

            sc_result = {
                "slug": slug,
                "title": sc["title"],
                "domain": sc["domain"],
                "primary_entity": sc["primary_entity"],
                "workspace_dir": str(sc_dir),
                "files_created": disk_files,
                "session1": s1,
                "session2": s2,
                "capture_ingest": {
                    "episodes_processed": cap_ingest["episodes_processed"],
                    "skipped_assistant": cap_ingest["skipped_assistant"],
                    "claims_ingested": cap_ingest["claims_ingested"],
                    "review_queue_count": len(mm_capture.store.list_review_queue()),
                    "disputes_count": len(mm_capture.list_disputes()["disputes"]),
                },
                "direct_db_stats": {
                    "facts_total": len(mm_direct.store.list_facts()),
                    "active_facts": len(mm_direct.store.list_facts(statuses=["ACTIVE"])),
                    "historical_facts": len(mm_direct.store.list_facts(statuses=["HISTORICAL"])),
                    "rejected_facts": len(mm_direct.store.list_facts(statuses=["REJECTED"])),
                    "disputes_count": len(mm_direct.list_disputes()["disputes"]),
                    "review_queue_count": len(mm_direct.store.list_review_queue()),
                },
                "direct_recall_hits": f"{direct_hits}/{len(direct_eval)}",
                "capture_recall_hits": f"{capture_hits}/{len(capture_eval)}",
                "history_hits": f"{hist_hits}/{len(hist_checks)}",
                "qa_direct_hits": f"{qa_direct['hits']}/{qa_direct['total']}",
                "qa_capture_hits": f"{qa_capture['hits']}/{qa_capture['total']}",
                "direct_eval": [{k: v for k, v in x.items() if k != "recall_bundle"} for x in direct_eval],
                "capture_eval": [{k: v for k, v in x.items() if k != "recall_bundle"} for x in capture_eval],
                "qa_direct": qa_direct,
                "qa_capture": qa_capture,
            }
            (sc_dir / "result.json").write_text(json.dumps(sc_result, indent=2), encoding="utf-8")
            all_results.append(sc_result)
        finally:
            mm_direct.close()
            mm_capture.close()

    # Aggregate & write report
    summary = _write_final_report(all_results, base=base, model=model)
    return summary


def _write_final_report(results: list[dict[str, Any]], base: str, model: str) -> dict[str, Any]:
    def _sum_ratio(key: str) -> tuple[int, int]:
        h = t = 0
        for r in results:
            a, b = r[key].split("/")
            h += int(a)
            t += int(b)
        return h, t

    d_h, d_t = _sum_ratio("direct_recall_hits")
    c_h, c_t = _sum_ratio("capture_recall_hits")
    h_h, h_t = _sum_ratio("history_hits")
    qd_h, qd_t = _sum_ratio("qa_direct_hits")
    qc_h, qc_t = _sum_ratio("qa_capture_hits")

    report_json = {
        "endpoint": base,
        "model": model,
        "scenarios_count": len(results),
        "totals": {
            "direct_recall": f"{d_h}/{d_t}",
            "capture_recall": f"{c_h}/{c_t}",
            "history_recall": f"{h_h}/{h_t}",
            "fresh_qa_direct": f"{qd_h}/{qd_t}",
            "fresh_qa_capture": f"{qc_h}/{qc_t}",
        },
        "scenarios": results,
    }
    (TESTCASE_DIR / "evaluation_results.json").write_text(json.dumps(report_json, indent=2), encoding="utf-8")

    lines = [
        "# MemoryMesh Live Real-World Workspace Evaluation Report",
        "",
        f"- **LLM Endpoint:** `{base}`",
        f"- **Primary Model:** `{model}`",
        f"- **Workspace Folder:** `testcase/` ({len(results)} LLM-generated projects executed end-to-end)",
        "",
        "## Overall Accuracy Summary",
        "",
        "| Metric | Score | Notes |",
        "|---|---|---|",
        f"| Direct `remember()` Recall | **{d_h}/{d_t}** | Structured agent memory across Session 1 -> Session 2 + rumor/hypothetical defense |",
        f"| Transcript Capture (`ingest_transcript` + LLM) Recall | **{c_h}/{c_t}** | Unassisted extraction from messy `transcript.jsonl` |",
        f"| Bi-Temporal History Retention | **{h_h}/{h_t}** | Preserving prior Session 1 values after Session 2 updates |",
        f"| Fresh-Session LLM Q&A (Direct DB) | **{qd_h}/{qd_t}** | Session 3 agent with zero chat history answering from MemoryMesh |",
        f"| Fresh-Session LLM Q&A (Capture DB) | **{qc_h}/{qc_t}** | Session 3 agent answering from auto-captured MemoryMesh DB |",
        "",
        "## Scenario Breakdown",
        "",
        "| Scenario | Domain | Cmds Passed (S1+S2) | Direct Recall | Capture Recall | Fresh QA (Direct) | Fresh QA (Capture) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in results:
        cmds_ok = r["session1"]["commands_passed"] + r["session2"]["commands_passed"]
        cmds_fail = r["session1"]["commands_failed"] + r["session2"]["commands_failed"]
        lines.append(
            f"| `{r['slug']}` | {r['domain']} | {cmds_ok} ok / {cmds_fail} fail | "
            f"{r['direct_recall_hits']} | {r['capture_recall_hits']} | {r['qa_direct_hits']} | {r['qa_capture_hits']} |"
        )
    lines.append("")

    for r in results:
        lines.append(f"### {r['slug']} — {r['title']}")
        lines.append(f"- Files in workspace: {', '.join(f'`{f}`' for f in r['files_created'])}")
        lines.append(
            f"- Direct DB: {r['direct_db_stats']['active_facts']} active, "
            f"{r['direct_db_stats']['historical_facts']} historical, "
            f"{r['direct_db_stats']['rejected_facts']} rejected, "
            f"{r['direct_db_stats']['disputes_count']} disputes, "
            f"{r['direct_db_stats']['review_queue_count']} review queue items"
        )
        lines.append(
            f"- Capture DB: {r['capture_ingest']['episodes_processed']} episodes, "
            f"{r['capture_ingest']['skipped_assistant']} assistant skipped, "
            f"{r['capture_ingest']['claims_ingested']} claims ingested, "
            f"{r['capture_ingest']['review_queue_count']} review queue items"
        )
        lines.append("")
        lines.append("**Direct Recall Checks:**")
        for c in r["direct_eval"]:
            status = "PASS" if c["hit"] else "FAIL"
            lines.append(
                f"- [{status}] `{c['name']}` ({c['subject']}.{c['predicate']} ctx={c['context']}): "
                f"got={c['got_values']} abstain={c['abstain']} history_ok={c['history_ok']} (hist={c['history_vals']})"
            )
        lines.append("")
        lines.append("**Transcript Capture Recall Checks:**")
        for c in r["capture_eval"]:
            status = "PASS" if c["hit"] else "FAIL"
            lines.append(
                f"- [{status}] `{c['name']}` ({c['subject']}.{c['predicate']} ctx={c['context']}): "
                f"got={c['got_values']} abstain={c['abstain']}"
            )
        lines.append("")
        lines.append("**Fresh-Session LLM Q&A (Direct DB):**")
        for g in r["qa_direct"]["graded"]:
            status = "PASS" if g["passed"] else "FAIL"
            lines.append(f"- [{status}] `{g['name']}`: {g['answer']}")
        lines.append("")

    report_md = TESTCASE_DIR / "EVALUATION_REPORT.md"
    report_md.write_text("\n".join(lines), encoding="utf-8")
    print(f"\n=== FINAL SUMMARY ===")
    print(f"Direct Recall:       {d_h}/{d_t}")
    print(f"Capture Recall:      {c_h}/{c_t}")
    print(f"History Retention:   {h_h}/{h_t}")
    print(f"Fresh QA (Direct):   {qd_h}/{qd_t}")
    print(f"Fresh QA (Capture):  {qc_h}/{qc_t}")
    print(f"Report written to:   {report_md}")
    return report_json


def main() -> None:
    ap = argparse.ArgumentParser(description="Run live LLM-generated multi-scenario MemoryMesh evaluation in testcase/.")
    ap.add_argument("--scenarios", type=int, default=4, help="Number of scenarios to generate and execute")
    ap.add_argument("--reuse-scenarios", action="store_true", help="Reuse testcase/generated_scenarios.json if present")
    args = ap.parse_args()
    run_live_harness(n_scenarios=args.scenarios, reuse_scenarios=args.reuse_scenarios)


if __name__ == "__main__":
    main()
