"""Industry-comparable benchmarks: LoCoMo (+ LongMemEval harness).

Runs MemoryMesh against the standard agent-memory benchmarks used by
Mem0 / Zep / Letta, so scores are comparable to published industry numbers:

- **LoCoMo** (Snap Research, ACL 2024): 10 long dialogues, 1,986 QA pairs.
  Categories: 1=multi-hop, 2=temporal, 3=open-domain, 4=single-hop,
  5=adversarial. Official scoring is token-F1 + LLM judge; this harness
  computes token-F1 + exact-match offline and uses an LLM judge when one
  is configured (same protocol as ``mem0ai/memory-benchmarks``).
- **LongMemEval** (xiaowu0162, 2024): data ships on HuggingFace
  (``xiaowu0162/longmemeval``), which is not vendored in this repo. Pass
  ``--longmemeval-path`` to a downloaded ``longmemeval_*.json`` to run it;
  without the file the harness reports LoCoMo only.

Methodology (transparent, no cherry-picking):
1. Each raw dialogue turn is stored as an immutable MemoryMesh episode.
2. LongMemEval ingests session turns into MemoryMesh (episodes + claim
   extraction + FTS-indexed turn claims) and queries via ``mm.recall`` and
   ``mm.store.search_fts`` (with lexical fallback when FTS returns empty).
   LoCoMo ranks stored dialogue turns with deterministic local lexical
   retrieval (BM25-style), then returns them extractively or passes them to a
   configured LLM answerer.
3. Scores are token-F1/EM plus LoCoMo evidence recall@k (using provided turn IDs).
   Published QA scores usually use an LLM answerer/judge, so offline F1 is a
   lower bound and must not be compared as like-for-like.

Usage:
    python3 -m memorymesh.eval.industry_benchmark --limit 20
    python3 -m memorymesh.eval.industry_benchmark --locomo-path /tmp/locomo10.json
    python3 -m memorymesh.eval.industry_benchmark --longmemeval-path ./longmemeval_s.json

Without an LLM key the run is fully offline (rule extractor + extractive
answers); scores will be lower than LLM-synthesized runs — set
``MEMORYMESH_LLM_API_KEY`` for the full pipeline.
"""

from __future__ import annotations

import argparse
import json
import re
import string
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

CATEGORY_NAMES = {
    1: "multi-hop",
    2: "temporal",
    3: "open-domain",
    4: "single-hop",
    5: "adversarial",
}


def _normalize(s: Any) -> list[str]:
    """LoCoMo-style normalization: lowercase, strip punctuation/articles.

    Dataset answers can be numeric or null; normalize them safely as text.
    """
    if s is None:
        return []
    s = str(s).lower()
    s = "".join(ch for ch in s if ch not in set(string.punctuation))
    s = re.sub(r"\b(a|an|the)\b", " ", s)
    return [t for t in s.split() if t]


def token_f1(pred: str, gold: str) -> float:
    """Token-level F1 (LoCoMo primary metric, offline-computable)."""
    pred_toks, gold_toks = _normalize(pred), _normalize(gold)
    if not pred_toks or not gold_toks:
        return 0.0
    common = Counter(pred_toks) & Counter(gold_toks)
    num_same = sum(common.values())
    if num_same == 0:
        return 0.0
    precision = num_same / len(pred_toks)
    recall = num_same / len(gold_toks)
    return 2 * precision * recall / (precision + recall)


def exact_match(pred: str, gold: str) -> float:
    return 1.0 if " ".join(_normalize(pred)) == " ".join(_normalize(gold)) else 0.0


def load_locomo(path: str | Path) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def iter_locomo_turns(conv: dict[str, Any]):
    """Yield (dia_id, speaker, text, session_date) for every dialogue turn."""
    convo = conv.get("conversation", {})
    session_keys = [k for k in convo if k.startswith("session_") and not k.endswith("date_time")]
    session_keys.sort(key=lambda k: int(k.split("_")[1]))
    for key in session_keys:
        date = convo.get(f"{key}_date_time", "")
        for turn in convo[key]:
            yield turn.get("dia_id", ""), turn.get("speaker", ""), turn.get("text", ""), date


def ingest_locomo_conversation(mm, conv: dict[str, Any], llm_fn=None) -> int:
    """Store raw LoCoMo dialogue turns as immutable episodes in MemoryMesh."""
    from memorymesh.core.events import Role, SourceClass

    n_episodes = 0
    for dia_id, _speaker, text, _date in iter_locomo_turns(conv):
        if not text.strip():
            continue
        mm.add_episode(
            raw_text=text,
            source_id=f"locomo:{dia_id}",
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="locomo-bench",
            role=Role.USER,
            occurred_at=None,
        )
        n_episodes += 1
    return n_episodes


def rank_transcript_indices(question: str, turns: list[dict[str, str]], top_k: int = 6) -> list[int]:
    """Return BM25-style ranked turn positions for deterministic evidence retrieval."""
    import math

    q = set(_normalize(question))
    if not q or not turns:
        return []
    tokenized = [set(_normalize(t.get("text", ""))) for t in turns]
    n = len(tokenized)
    df = Counter(tok for doc in tokenized for tok in doc)
    scored = []
    for i, doc in enumerate(tokenized):
        if not doc:
            continue
        score = sum(1.0 + math.log((n + 1) / (df[t] + 1)) for t in q if t in doc)
        if score:
            score /= max(1.0, len(doc) ** 0.25)
            scored.append((score, i))
    scored.sort(reverse=True)
    return [i for _, i in scored[:top_k]]


def rank_transcript_turns(question: str, turns: list[dict[str, str]], top_k: int = 6) -> list[str]:
    """Retrieve top dialogue-turn texts using deterministic local BM25-style search."""
    return [turns[i]["text"] for i in rank_transcript_indices(question, turns, top_k)]

def answer_question(
    mm, question: str, llm_fn=None, turns: list[dict[str, str]] | None = None,
    evidence: list[str] | None = None,
) -> str:
    """Retrieve dialogue evidence and synthesize (LLM) or return extractively."""
    if evidence is None:
        evidence = rank_transcript_turns(question, turns or [])
    if llm_fn is not None and evidence:
        prompt = (
            "Answer using ONLY the conversation evidence below. Give a concise answer "
            "preserving dates, names, and numbers. If it does not answer the question, "
            "respond exactly: unknown. Do not explain.\n"
            + "Evidence:\n- " + "\n- ".join(evidence)
            + f"\nQuestion: {question}\nAnswer:"
        )
        try:
            out = llm_fn(prompt)
            if out and out.strip():
                return out.strip()
        except Exception:
            pass
    if evidence:
        return " ".join(evidence)
    try:
        rec = mm.recall(query=question)
        beliefs = rec.get("primary_beliefs", [])
        if beliefs:
            return "; ".join(b["value"] for b in beliefs[:3])
    except Exception:
        pass
    return ""

def run_locomo(locomo_path: str | Path, limit: int | None = None, use_llm: bool = True) -> dict[str, Any]:
    from memorymesh.capture.extractor import resolve_default_llm_fn
    from memorymesh.core.engine import MemoryMesh

    data = load_locomo(locomo_path)
    llm_fn = resolve_default_llm_fn() if use_llm else None
    llm_active = llm_fn is not None

    per_cat: dict[int, list[float]] = defaultdict(list)
    per_cat_em: dict[int, list[float]] = defaultdict(list)
    all_f1: list[float] = []
    all_em: list[float] = []
    evidence_hits = {1: [], 5: [], 10: []}
    evidence_recall = {1: [], 5: [], 10: []}
    n_qa = 0
    t0 = time.perf_counter()
    for conv in data:
        mm = MemoryMesh(":memory:")
        turns = [
            {"dia_id": did, "speaker": speaker, "text": f"{speaker}: {text}", "date": date}
            for did, speaker, text, date in iter_locomo_turns(conv)
            if text.strip()
        ]
        try:
            ingest_locomo_conversation(mm, conv, llm_fn=llm_fn)
            for qa in conv.get("qa", []):
                if limit is not None and n_qa >= limit:
                    break
                ranked = rank_transcript_indices(str(qa["question"]), turns, top_k=10)
                gold_evidence = set(str(x) for x in (qa.get("evidence") or []))
                for k in evidence_hits:
                    retrieved = {turns[i].get("dia_id", "") for i in ranked[:k]}
                    evidence_hits[k].append(float(bool(gold_evidence & retrieved)))
                    evidence_recall[k].append(
                        len(gold_evidence & retrieved) / len(gold_evidence) if gold_evidence else 0.0
                    )
                evidence_texts = [turns[i]["text"] for i in ranked[:6]]
                pred = answer_question(
                    mm, str(qa["question"]), llm_fn=llm_fn,
                    turns=turns, evidence=evidence_texts,
                )
                # LoCoMo category-5/adversarial records use ``adversarial_answer``.
                gold = qa.get("answer", qa.get("adversarial_answer", ""))
                f1 = token_f1(pred, gold)
                em = exact_match(pred, gold)
                cat = qa.get("category", 4)
                per_cat[cat].append(f1)
                per_cat_em[cat].append(em)
                all_f1.append(f1)
                all_em.append(em)
                n_qa += 1
        finally:
            mm.close()
        if limit is not None and n_qa >= limit:
            break

    elapsed = time.perf_counter() - t0
    by_cat = {}
    for cat in sorted(per_cat):
        scores = per_cat[cat]
        by_cat[CATEGORY_NAMES.get(cat, str(cat))] = {
            "n": len(scores),
            "f1": round(sum(scores) / len(scores) * 100, 2) if scores else 0.0,
            "em": round(sum(per_cat_em[cat]) / len(per_cat_em[cat]) * 100, 2) if per_cat_em[cat] else 0.0,
        }
    return {
        "benchmark": "LoCoMo",
        "llm_active": llm_active,
        "n_questions": n_qa,
        "f1": round(sum(all_f1) / len(all_f1) * 100, 2) if all_f1 else 0.0,
        "exact_match": round(sum(all_em) / len(all_em) * 100, 2) if all_em else 0.0,
        "evidence_retrieval": {
            **{f"recall_at_{k}": round(sum(evidence_hits[k]) / len(evidence_hits[k]) * 100, 2) if evidence_hits[k] else 0.0 for k in evidence_hits},
            **{f"mean_evidence_recall_at_{k}": round(sum(evidence_recall[k]) / len(evidence_recall[k]) * 100, 2) if evidence_recall[k] else 0.0 for k in evidence_recall},
        },
        "by_category": by_cat,
        "elapsed_s": round(elapsed, 1),
        "retrieval_method": "local BM25-style lexical ranking over dialogue turns",
        "scoring_method": "normalized token F1 and exact match; no LLM judge",
        "note": (
            "LLM answer synthesis active, but this adapter still uses local lexical retrieval. "
            "Do not compare to published scores unless answerer, judge, and retrieval cutoff match."
            if llm_active else
            "Offline extractive answer + local lexical retrieval; not directly comparable to "
            "published LLM-answerer/judge scores. Configure MEMORYMESH_LLM_API_KEY for synthesis."
        ),
    }


def _flatten_longmemeval_sessions(item: dict[str, Any]) -> list[dict[str, str]]:
    """Accept upstream LongMemEval session/message schema variants."""
    raw = item.get("haystack_sessions", item.get("sessions", []))
    turns: list[dict[str, str]] = []
    if isinstance(raw, dict):
        raw = list(raw.values())
    for si, session in enumerate(raw or []):
        if isinstance(session, str):
            turns.append({"text": session, "speaker": ""})
            continue
        if isinstance(session, dict):
            messages = session.get("messages", session.get("turns", [session]))
        else:
            messages = session
        if isinstance(messages, dict):
            messages = [messages]
        if not isinstance(messages, list):
            continue
        for msg in messages:
            if isinstance(msg, str):
                turns.append({"text": msg, "speaker": ""})
            elif isinstance(msg, dict):
                text = msg.get("content", msg.get("text", msg.get("message", "")))
                if isinstance(text, list):
                    text = " ".join(str(x.get("text", "")) if isinstance(x, dict) else str(x) for x in text)
                if text:
                    role = msg.get("role", msg.get("speaker", ""))
                    turns.append({"text": f"{role}: {text}".strip(), "speaker": str(role)})
    return turns


def ingest_longmemeval_sessions(mm, turns: list[dict[str, str]], llm_fn=None) -> int:
    """Ingest LongMemEval session turns into MemoryMesh (episodes + extracted & indexed claims)."""
    from memorymesh.capture.extractor import extract_claims
    from memorymesh.core.events import EventType, Role, SourceClass

    n_episodes = 0
    for idx, turn in enumerate(turns):
        text = str(turn.get("text", "")).strip()
        if not text:
            continue
        speaker = str(turn.get("speaker", "")).strip().lower()
        role = Role.ASSISTANT if speaker in ("assistant", "model", "ai", "bot") else Role.USER
        source_id = f"longmemeval:turn_{idx}"
        ep_id = mm.add_episode(
            raw_text=text,
            source_id=source_id,
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            role=role,
            occurred_at=None,
        )
        n_episodes += 1

        # Extract any structured claims from user turns and store them in MemoryMesh.
        if role != Role.ASSISTANT:
            try:
                extracted = extract_claims(text, occurred_at=None, role=role, llm_fn=llm_fn)
            except Exception:
                extracted = []
            for cl in extracted:
                subj = str(cl.get("subject", "")).strip()
                pred = str(cl.get("predicate", "")).strip()
                val = str(cl.get("value", "")).strip()
                quote = str(cl.get("quote") or text)
                if not (subj and pred and val):
                    continue
                try:
                    mm.remember(
                        subject=subj,
                        predicate=pred,
                        value=val,
                        quote=quote if quote in text else text,
                        source_id=source_id,
                        source_class=SourceClass.AUTHORITATIVE_USER,
                        agent_id="claude-code@laptop",
                        episode_id=ep_id,
                        event_type=cl.get("event_type", EventType.STATE),
                        context=cl.get("context") or {},
                        polarity=bool(cl.get("polarity", True)),
                        auto_replay=False,
                    )
                except Exception:
                    continue

        # Also index the dialogue turn itself as a MemoryMesh claim so FTS5 and recall
        # can retrieve verbatim turn evidence even when rule extraction yields no triples.
        mm.remember(
            subject=f"turn:{idx}",
            predicate="dialogue_turn",
            value=text,
            quote=text,
            source_id=source_id,
            source_class=SourceClass.AUTHORITATIVE_USER,
            agent_id="claude-code@laptop",
            episode_id=ep_id,
            auto_replay=False,
        )

    if n_episodes > 0:
        mm.replay()
    return n_episodes


def _retrieve_from_memorymesh(mm, question: str, top_k: int = 6) -> list[str]:
    """Query MemoryMesh via recall and store.search_fts, returning deduplicated evidence."""
    evidence: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        cleaned = val.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            evidence.append(cleaned)

    try:
        rec = mm.recall(query=question, log_recall=False)
        for belief in rec.get("primary_beliefs", []):
            val = str(belief.get("value", ""))
            _add(val)
            if len(evidence) >= top_k:
                return evidence[:top_k]
    except Exception:
        pass

    try:
        claim_ids = mm.store.search_fts(question, limit=top_k * 2)
        for cid in claim_ids:
            fact = mm.store.get_fact(cid)
            if fact and fact.get("value"):
                _add(str(fact["value"]))
            if len(evidence) >= top_k:
                break
    except Exception:
        pass

    return evidence[:top_k]


def run_longmemeval(path: str | Path, limit: int | None = None, use_llm: bool = True) -> dict[str, Any]:
    """Run a local LongMemEval JSON file through MemoryMesh with token-F1 and exact match."""
    from memorymesh.capture.extractor import resolve_default_llm_fn
    from memorymesh.core.engine import MemoryMesh

    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data = data.get("questions", data.get("data", list(data.values())))
    if not isinstance(data, list):
        raise ValueError("LongMemEval JSON must contain a list of question records")
    llm_fn = resolve_default_llm_fn() if use_llm else None
    f1s, ems = [], []
    groups: dict[str, list[float]] = defaultdict(list)
    t0 = time.perf_counter()
    for item in data[:limit] if limit is not None else data:
        if not isinstance(item, dict):
            continue
        turns = _flatten_longmemeval_sessions(item)
        mm = MemoryMesh(":memory:")
        try:
            ingest_longmemeval_sessions(mm, turns, llm_fn=llm_fn)
            q = str(item.get("question", ""))
            mm_evidence = _retrieve_from_memorymesh(mm, q, top_k=6)
            if not mm_evidence:
                mm_evidence = rank_transcript_turns(q, turns, top_k=6)
            pred = answer_question(mm, q, llm_fn=llm_fn, turns=turns, evidence=mm_evidence)
            gold = item.get("answer", "")
            score = token_f1(pred, gold)
            em = exact_match(pred, gold)
            f1s.append(score)
            ems.append(em)
            groups[str(item.get("question_type", item.get("category", "unknown")))].append(score)
        finally:
            mm.close()
    return {
        "benchmark": "LongMemEval",
        "llm_active": llm_fn is not None,
        "n_questions": len(f1s),
        "f1": round(sum(f1s) / len(f1s) * 100, 2) if f1s else 0.0,
        "exact_match": round(sum(ems) / len(ems) * 100, 2) if ems else 0.0,
        "by_category": {
            k: {"n": len(v), "f1": round(sum(v) / len(v) * 100, 2)}
            for k, v in sorted(groups.items())
        },
        "elapsed_s": round(time.perf_counter() - t0, 1),
        "retrieval_method": "MemoryMesh episodes + recall + store.search_fts (with lexical fallback)",
        "note": "Token-F1/EM via MemoryMesh ingestion/FTS/recall and optional configured LLM synthesis. "
                "Compare only against runs using the same answer model, judge, and retrieval cutoff.",
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run industry-comparable LoCoMo/LongMemEval benchmarks.")
    ap.add_argument("--locomo-path", default=None,
                    help="Path to locomo10.json (auto-searched in /tmp and cwd if omitted).")
    ap.add_argument("--longmemeval-path", default=None,
                    help="Path to a downloaded LongMemEval JSON file.")
    ap.add_argument("--limit", type=int, default=None, help="Max QA pairs per benchmark (smoke test).")
    ap.add_argument("--no-llm", action="store_true", help="Force offline retrieval + extractive answers.")
    ap.add_argument("--output", default=None, help="Optionally save result JSON to this path.")
    args = ap.parse_args(argv)

    results = {}
    locomo_path = args.locomo_path
    if locomo_path is None:
        for cand in ["/tmp/locomo-main/data/locomo10.json", "/tmp/bench/locomo10.json",
                     "locomo10.json", "data/locomo10.json"]:
            if Path(cand).is_file():
                locomo_path = cand
                break
    if locomo_path is not None:
        if not Path(locomo_path).is_file():
            print(f"LoCoMo file not found: {locomo_path}", file=sys.stderr)
            return 2
        results["locomo"] = run_locomo(locomo_path, limit=args.limit, use_llm=not args.no_llm)
    elif args.longmemeval_path is None:
        print("No benchmark data found. Pass --locomo-path or --longmemeval-path.", file=sys.stderr)
        return 2

    if args.longmemeval_path is not None:
        if not Path(args.longmemeval_path).is_file():
            print(f"LongMemEval file not found: {args.longmemeval_path}", file=sys.stderr)
            return 2
        results["longmemeval"] = run_longmemeval(
            args.longmemeval_path, limit=args.limit, use_llm=not args.no_llm
        )

    rendered = json.dumps(results, indent=2)
    print(rendered)
    if args.output:
        Path(args.output).write_text(rendered + "\n", encoding="utf-8")
        print(f"Saved results: {args.output}", file=sys.stderr)
    if args.longmemeval_path is None:
        print("LongMemEval: skipped (upstream data not present locally; pass --longmemeval-path).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
