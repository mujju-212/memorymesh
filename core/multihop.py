"""Multi-hop bi-temporal memory graph traversal for MemoryMesh (Pillar 4).

Traverses 2-to-3-hop chains across structured memory facts and entity-value links
while respecting bi-temporal validity (`as_of`) and filtering out superseded/retracted edges.

Examples supported:
  - Forward 2-hop:  (Rahul) --[works_on]--> (CampusConnect) --[framework]--> (FastAPI)
    "What backend does Rahul's project use?" -> FastAPI (with quotes at every hop)
  - Reverse 2-hop:  (FastAPI) <--[framework]-- (CampusConnect) <--[works_on]-- (Rahul)
    "Which engineers work on a project using FastAPI?" -> Rahul
  - 3-hop chain:    (Rahul) --[works_on]--> (CampusConnect) --[framework]--> (FastAPI) --[requires]--> (Python 3.12)
"""
from __future__ import annotations

import re
from collections import deque
from datetime import datetime
from typing import Any, Callable

from memorymesh.core.events import ensure_utc
from memorymesh.core.retrieval import is_fact_expired
from memorymesh.scope import parse_subject


def _scope_and_local(s: str) -> tuple[str | None, str]:
    raw = s.strip()
    parsed = parse_subject(raw)
    if parsed is not None:
        owner = f"{parsed.kind}:{parsed.owner_id}"
        return owner, (parsed.local if parsed.local else parsed.owner_id)
    return None, raw


def _norm_key(s: str) -> str:
    _, local = _scope_and_local(s)
    low = local.strip().lower()
    for prefix in ("project:", "workspace:", "person:", "user:", "service:", "team:", "org:", "repo:"):
        if low.startswith(prefix):
            low = low[len(prefix):]
    return re.sub(r"[^a-z0-9]+", "", low)


def _fact_valid_at(fact: dict[str, Any], as_of: datetime | None) -> bool:
    if as_of is None:
        return fact.get("status") in {"ACTIVE", "DISPUTED"} and not is_fact_expired(fact)
    if fact.get("status") in {"RETRACTED", "REJECTED", "CONJECTURE", "PROPOSAL", "QUARANTINED"}:
        return False
    vf_raw = fact.get("valid_from")
    vt_raw = fact.get("valid_to")
    if vf_raw:
        vf = ensure_utc(vf_raw)
        if vf > as_of:
            return False
    if vt_raw:
        vt = ensure_utc(vt_raw)
        if vt <= as_of:
            return False
    return True


def _build_hop_adjacency(
    facts: list[dict[str, Any]],
    *,
    as_of: datetime | None = None,
    resolve_quote: Callable[[dict[str, Any]], str] | None = None,
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, list[dict[str, Any]]],
    dict[str, list[str]],
    dict[str, str],
]:
    """Build forward and reverse adjacency maps across entity nodes and linked value nodes."""
    visible = [f for f in facts if _fact_valid_at(f, as_of)]
    # Map normalized entity names -> canonical entity_id (preferring matching project/workspace scope)
    exact_to_entity: dict[str, str] = {}
    scoped_to_entity: dict[tuple[str, str], str] = {}
    norm_to_entities: dict[str, list[str]] = {}
    norm_to_entity: dict[str, str] = {}
    for f in visible:
        eid = str(f["entity_id"])
        exact_to_entity[eid.strip().lower()] = eid
        owner_scope, _ = _scope_and_local(eid)
        nk = _norm_key(eid)
        if owner_scope is not None:
            scoped_to_entity.setdefault((owner_scope, nk), eid)
        bucket = norm_to_entities.setdefault(nk, [])
        if eid not in bucket:
            bucket.append(eid)
        # Prefer unscoped or workspace-level entity as default fallback when ambiguous
        if nk not in norm_to_entity or owner_scope is None:
            norm_to_entity[nk] = eid

    fwd: dict[str, list[dict[str, Any]]] = {}
    rev: dict[str, list[dict[str, Any]]] = {}

    for f in visible:
        src = str(f["entity_id"])
        src_scope, _ = _scope_and_local(src)
        val = str(f["value"])
        val_norm = _norm_key(val)
        target_eid = exact_to_entity.get(val.strip().lower())
        if target_eid is None and src_scope is not None:
            target_eid = scoped_to_entity.get((src_scope, val_norm))
        if target_eid is None:
            target_eid = norm_to_entity.get(val_norm)
        tgt = target_eid if target_eid else f"val:{val}"
        edge = {
            "fact_id": str(f["fact_id"]),
            "from": src,
            "to": tgt,
            "to_is_entity": target_eid is not None,
            "predicate": str(f["predicate"]),
            "value": val,
            "status": str(f["status"]),
            "valid_from": f.get("valid_from"),
            "quote": "",
        }
        fwd.setdefault(src, []).append(edge)
        rev.setdefault(tgt, []).append(edge)
        # Also index reverse lookup by normalized raw value
        val_node = f"valnorm:{val_norm}"
        rev.setdefault(val_node, []).append(edge)

    return fwd, rev, norm_to_entities, exact_to_entity


def traverse_memory_graph(
    facts: list[dict[str, Any]],
    start_entity: str,
    *,
    target_predicate: str | None = None,
    target_value: str | None = None,
    direction: str = "forward",
    max_hops: int = 3,
    as_of: datetime | str | None = None,
    resolve_quote: Callable[[dict[str, Any]], str] | None = None,
) -> list[dict[str, Any]]:
    """Run BFS up to `max_hops` from `start_entity` (forward or reverse) and return full evidence paths."""
    as_of_dt = ensure_utc(as_of) if as_of is not None else None
    fwd, rev, norm_to_entities, exact_to_entity = _build_hop_adjacency(
        facts, as_of=as_of_dt, resolve_quote=resolve_quote
    )

    start_norm = _norm_key(start_entity)
    exact_match = exact_to_entity.get(start_entity.strip().lower())
    if direction == "reverse":
        start_nodes: list[str] = []
        if exact_match:
            start_nodes.append(exact_match)
        else:
            start_nodes.extend(norm_to_entities.get(start_norm, []))
        start_nodes.append(f"valnorm:{start_norm}")
    else:
        if exact_match:
            start_nodes = [exact_match]
        else:
            matched_ents = norm_to_entities.get(start_norm, [])
            start_nodes = list(matched_ents) if matched_ents else [start_entity]

    adj = rev if direction == "reverse" else fwd
    paths: list[dict[str, Any]] = []
    queue: deque[tuple[str, list[dict[str, Any]], set[str]]] = deque()
    for sn in start_nodes:
        queue.append((sn, [], {sn}))

    t_pred_norm = target_predicate.lower().strip() if target_predicate else None
    t_val_norm = _norm_key(target_value) if target_value else None

    max_popped = 5000
    max_queue = 10000
    popped = 0

    while queue:
        if popped >= max_popped:
            break
        curr, trail, visited = queue.popleft()
        popped += 1
        if len(trail) >= max_hops:
            continue

        for edge in adj.get(curr, []):
            next_node = edge["from"] if direction == "reverse" else edge["to"]
            if next_node in visited:
                continue
            new_trail = trail + [edge]

            ep = edge["predicate"].lower()
            ep_bare = ep.split(":", 1)[-1]
            pred_match = (t_pred_norm is None) or (
                ep == t_pred_norm
                or ep_bare == t_pred_norm
                or ep_bare.endswith(f"_{t_pred_norm}")
            )
            val_match = (t_val_norm is None) or (_norm_key(edge["value"]) == t_val_norm)

            if len(new_trail) >= 2 and pred_match and val_match:
                paths.append(
                    {
                        "hops": len(new_trail),
                        "direction": direction,
                        "start": start_entity,
                        "end_entity": next_node,
                        "answer_value": next_node if direction == "reverse" else edge["value"],
                        "path": new_trail,
                        "summary": " -> ".join(
                            f"{e['from']} --[{e['predicate']}]--> {e['value']}" for e in new_trail
                        ),
                    }
                )
            elif target_predicate is None and target_value is None and len(new_trail) >= 2:
                paths.append(
                    {
                        "hops": len(new_trail),
                        "direction": direction,
                        "start": start_entity,
                        "end_entity": next_node,
                        "answer_value": next_node if direction == "reverse" else edge["value"],
                        "path": new_trail,
                        "summary": " -> ".join(
                            f"{e['from']} --[{e['predicate']}]--> {e['value']}" for e in new_trail
                        ),
                    }
                )

            # Continue exploring if next_node is an entity node
            if (direction == "reverse" or edge["to_is_entity"]) and len(queue) < max_queue:
                queue.append((next_node, new_trail, visited | {next_node}))

    # Deduplicate by summary and sort shortest-hop first
    dedup: dict[str, dict[str, Any]] = {}
    for p in sorted(paths, key=lambda x: (x["hops"], x["summary"])):
        dedup.setdefault(p["summary"], p)
    final_paths = list(dedup.values())[:20]

    # Lazily resolve quotes only for edges present in the final returned paths
    facts_by_id = {str(f["fact_id"]): f for f in facts}
    quote_cache: dict[str, str] = {}
    for p in final_paths:
        for e in p["path"]:
            fid = e["fact_id"]
            if fid not in quote_cache:
                raw_fact = facts_by_id.get(fid)
                if raw_fact is not None:
                    quote_cache[fid] = (
                        resolve_quote(raw_fact)
                        if resolve_quote is not None
                        else str(raw_fact.get("quote") or "")
                    )
                else:
                    quote_cache[fid] = str(e.get("quote") or "")
            e["quote"] = quote_cache[fid]
    return final_paths


def answer_multihop_question(
    question: str,
    facts: list[dict[str, Any]],
    *,
    subject: str | None = None,
    predicate: str | None = None,
    as_of: datetime | str | None = None,
    resolve_quote: Callable[[dict[str, Any]], str] | None = None,
) -> list[dict[str, Any]]:
    """Infer whether a natural question requires forward or reverse multi-hop traversal."""
    ql = question.lower()
    paths: list[dict[str, Any]] = []

    # Case 1: Forward multi-hop from a known subject (e.g., "What backend does Rahul's project use?")
    if subject:
        paths.extend(
            traverse_memory_graph(
                facts,
                subject,
                target_predicate=predicate,
                direction="forward",
                max_hops=3,
                as_of=as_of,
                resolve_quote=resolve_quote,
            )
        )

    # Case 2: Reverse multi-hop from a value mentioned in the question
    # e.g., "Which engineers work on a project using FastAPI?"
    if not paths or re.search(r"\b(who|which\s+(?:engineer|developer|person|people|team|member|project|service))\b", ql):
        as_of_dt = ensure_utc(as_of) if as_of is not None else None
        visible = [f for f in facts if _fact_valid_at(f, as_of_dt)]
        mentioned_vals: list[str] = []
        for f in visible:
            val = str(f["value"]).strip()
            if len(val) >= 3 and re.search(rf"(?<!\w){re.escape(val)}(?!\w)", question, re.I):
                if val not in mentioned_vals:
                    mentioned_vals.append(val)
        for mv in sorted(mentioned_vals, key=len, reverse=True)[:3]:
            rev_paths = traverse_memory_graph(
                facts,
                mv,
                direction="reverse",
                max_hops=3,
                as_of=as_of,
                resolve_quote=resolve_quote,
            )
            paths.extend(rev_paths)

    dedup: dict[str, dict[str, Any]] = {}
    for p in sorted(paths, key=lambda x: (x["hops"], x["summary"])):
        dedup.setdefault(p["summary"], p)
    return list(dedup.values())[:15]
