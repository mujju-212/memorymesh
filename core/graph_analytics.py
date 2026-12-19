"""Community analytics, god-node centrality, k-hop neighborhoods, and standalone HTML graph export."""

from __future__ import annotations

import html as _html
import json
from collections import Counter, deque
from datetime import datetime
from typing import Any

import networkx as nx

from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import ensure_utc, iso_utc
from memorymesh.core.retrieval import is_fact_expired
from memorymesh.core.store import MemoryStore

MAX_NODES_FOR_VIZ = 5_000

RELATIONAL_PREDICATES: frozenset[str] = frozenset(
    {
        "defines_symbol",
        "imports_module",
        "calls_symbol",
        "inherits_from",
        "package_dependency",
    }
)

_COMMUNITY_PALETTE: tuple[str, ...] = (
    "#38bdf8",
    "#34d399",
    "#f472b6",
    "#fbbf24",
    "#a78bfa",
    "#fb7185",
    "#2dd4bf",
    "#60a5fa",
    "#f97316",
    "#c084fc",
    "#4ade80",
    "#facc15",
)


def classify_entity_layer(entity_id: str) -> str:
    """Classify an entity canonical ID into code, doc, config, external, or chat."""
    low = entity_id.lower()
    if low.startswith(("code:", "ast:")):
        return "code"
    if low.startswith("doc:"):
        return "doc"
    if low.startswith("config:"):
        return "config"
    if low.startswith("pkg:"):
        return "external"
    if low.startswith(("project:", "workspace:")) and "/" in low:
        local = low.split("/", 1)[1]
        if local.startswith("dep."):
            return "external"
        if local.startswith(("env:", "dockerfile:", "compose:", "ci:", "make:", "script:", "tool:", "config:")):
            return "config"
        if local.startswith("doc:") or local.endswith((".md", ".mdx", ".rst", ".txt")):
            return "doc"
        if local.startswith(("code:", "file:", "mod:", "class:", "func:")) or local.endswith(
            (".py", ".ts", ".tsx", ".js", ".jsx", ".go", ".rs", ".java", ".c", ".cpp", ".sql")
        ):
            return "code"
    return "chat"


def _short_label(entity_id: str) -> str:
    if entity_id.startswith("ast:file:"):
        return entity_id[len("ast:file:") :]
    if entity_id.startswith("ast:"):
        return entity_id[len("ast:") :]
    if entity_id.startswith("code:symbol:"):
        tail = entity_id[len("code:symbol:") :]
        parts = tail.split(".")
        return ".".join(parts[-2:]) if len(parts) >= 2 else tail
    if entity_id.startswith("code:module:"):
        return entity_id[len("code:module:") :]
    if entity_id.startswith("code:file:"):
        return entity_id[len("code:file:") :]
    if entity_id.startswith(("doc:", "config:", "pkg:")):
        return entity_id.split(":", 1)[1]
    if entity_id.startswith(("project:", "workspace:")) and "/" in entity_id:
        return entity_id.split("/", 1)[1]
    return entity_id


def _is_file_stub(node_id: str, node_meta: dict[str, Any]) -> bool:
    """Identify pure file-container or external library stubs when first-party symbol hubs exist."""
    if node_meta.get("layer") in {"doc", "config", "external"}:
        return True
    return node_id.startswith("code:file:")


def _fact_visible_at(
    fact: dict[str, Any],
    *,
    as_of_dt: datetime | None,
    include_historical: bool,
) -> tuple[bool, str]:
    status = str(fact.get("status", "ACTIVE"))
    if status in {"REJECTED", "QUARANTINED", "RETRACTED"}:
        return False, status

    if as_of_dt is not None:
        vf = ensure_utc(fact["valid_from"])
        vt_raw = fact.get("valid_to")
        vt = ensure_utc(vt_raw) if vt_raw else None
        if vf <= as_of_dt and (vt is None or as_of_dt < vt):
            eff_status = "ACTIVE" if status == "HISTORICAL" else status
            return True, eff_status
        if include_historical and vf <= as_of_dt:
            return True, "HISTORICAL"
        return False, status

    if status == "HISTORICAL" and not include_historical:
        return False, status
    if is_fact_expired(fact):
        return False, status
    return True, status


def _safe_json_for_script(obj: Any) -> str:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return (
        raw.replace("</", "<\\/")
        .replace("<script", "\\u003cscript")
        .replace("<SCRIPT", "\\u003cSCRIPT")
        .replace("<!--", "\\u003c!--")
    )


def _community_label(members: list[str], degrees: dict[str, int]) -> str:
    if not members:
        return "cluster"
    ranked = sorted(members, key=lambda n: (-degrees.get(n, 0), n))
    prefixes: list[str] = []
    for m in ranked[:8]:
        if m.startswith("ast:file:"):
            raw = m[len("ast:file:") :]
            parts = raw.split("/")
            prefixes.append("/".join(parts[:2]) if len(parts) >= 3 else parts[0])
        elif m.startswith("code:module:"):
            raw = m[len("code:module:") :]
            parts = raw.split(".")
            prefixes.append(".".join(parts[:3]) if len(parts) >= 3 else raw)
        elif m.startswith("code:symbol:"):
            raw = m[len("code:symbol:") :]
            parts = raw.split(".")
            prefixes.append(".".join(parts[:3]) if len(parts) >= 3 else ".".join(parts[:2]))
        elif m.startswith(("doc:", "config:")):
            prefixes.append(m.split(":", 1)[0])
        else:
            prefixes.append(_short_label(m))
    top_prefix, _ = Counter(prefixes).most_common(1)[0]
    layer = classify_entity_layer(ranked[0])
    if layer == "chat":
        return f"chat:{top_prefix}"
    return top_prefix


def build_unified_graph(
    store: MemoryStore,
    *,
    as_of: datetime | str | None = None,
    layer: str = "all",
    include_historical: bool = False,
    subject: str | None = None,
    entity_resolver: EntityResolver | None = None,
    project_id: str | None = None,
) -> tuple[nx.MultiDiGraph, dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Build a typed MultiDiGraph unifying codebase structure and chat/decision facts."""
    as_of_dt = ensure_utc(as_of) if as_of is not None else None
    layer_norm = (layer or "all").strip().lower()
    target_ent = entity_resolver.resolve(subject).entity_id if (subject and entity_resolver) else subject

    all_facts = store.list_facts()
    if project_id:
        proj_prefix = f"project:{project_id}"
        all_facts = [
            f for f in all_facts
            if not str(f["entity_id"]).startswith("project:")
            or str(f["entity_id"]) == proj_prefix
            or str(f["entity_id"]).startswith(proj_prefix + "/")
        ]
    edges_raw = store.list_edges()
    fact_by_id = {f["fact_id"]: f for f in all_facts}

    # Fetch quotes from CLAIM events (resolving blob-backed quote_sha256) for inspector provenance
    quote_by_claim: dict[str, str] = {}
    claim_sha_map: dict[str, str] = {}
    quote_shas: list[str] = []
    for ev in store.list_raw_events_by_kind("CLAIM"):
        p = ev["payload"]
        q = p.get("quote")
        if isinstance(q, str) and q:
            quote_by_claim[ev["event_id"]] = q
        else:
            q_sha = p.get("quote_sha256")
            if isinstance(q_sha, str) and q_sha:
                claim_sha_map[ev["event_id"]] = q_sha
                quote_shas.append(q_sha)
    if quote_shas:
        blobs_map = store.get_blobs_by_hashes(quote_shas)
        for cid, q_sha in claim_sha_map.items():
            q_text = blobs_map.get(q_sha)
            if isinstance(q_text, str) and q_text:
                quote_by_claim[cid] = q_text

    visible_facts: list[dict[str, Any]] = []
    nodes_meta: dict[str, dict[str, Any]] = {}

    def _ensure_node(eid: str, *, default_layer: str | None = None) -> dict[str, Any]:
        meta = nodes_meta.get(eid)
        if meta is None:
            resolved_layer = classify_entity_layer(eid)
            if default_layer is not None and resolved_layer == "chat":
                resolved_layer = default_layer
            meta = {
                "id": eid,
                "label": _short_label(eid),
                "layer": resolved_layer,
                "facts": [],
                "active_count": 0,
                "historical_count": 0,
                "disputed_count": 0,
                "cascade_count": 0,
                "max_trust": 0.0,
                "summary": "",
                "kind": "",
                "deleted": False,
            }
            nodes_meta[eid] = meta
        elif default_layer is None and meta["layer"] == "external":
            meta["layer"] = classify_entity_layer(eid)
        return meta

    for f in all_facts:
        vis, eff_status = _fact_visible_at(f, as_of_dt=as_of_dt, include_historical=include_historical)
        if not vis:
            continue
        visible_facts.append({**f, "_effective_status": eff_status})

    graph_edges: list[dict[str, Any]] = []
    seen_struct_edges: set[tuple[str, str, str, str]] = set()

    for f in visible_facts:
        eid = str(f["entity_id"])
        pred = str(f["predicate"])
        val = str(f["value"])
        eff_status = str(f["_effective_status"])
        pol = bool(f.get("polarity", 1))
        meta = _ensure_node(eid)
        fact_entry = {
            "fact_id": f["fact_id"],
            "predicate": pred,
            "value": val,
            "polarity": pol,
            "status": eff_status,
            "trust": float(f.get("trust", 0.0)),
            "confidence": float(f.get("confidence", 0.0)),
            "valid_from": f["valid_from"],
            "valid_to": f.get("valid_to"),
            "quote": quote_by_claim.get(f["fact_id"], ""),
            "reason": f.get("status_reason") or "",
        }
        meta["facts"].append(fact_entry)
        meta["max_trust"] = max(meta["max_trust"], float(f.get("trust", 0.0)))
        if eff_status == "ACTIVE":
            meta["active_count"] += 1
        elif eff_status == "HISTORICAL":
            meta["historical_count"] += 1
        elif eff_status == "DISPUTED":
            meta["disputed_count"] += 1
        elif eff_status == "INVALIDATED_BY_CASCADE":
            meta["cascade_count"] += 1

        if pred == "symbol_kind" and pol and eff_status == "ACTIVE":
            meta["kind"] = val
        elif pred == "file_status" and val == "deleted" and pol and eff_status == "ACTIVE":
            meta["deleted"] = True
        elif pred in {"doc_summary", "symbol_signature"} and pol and eff_status == "ACTIVE" and not meta["summary"]:
            meta["summary"] = val

        # Structural relationship edge
        if pred in RELATIONAL_PREDICATES and pol:
            if pred == "package_dependency" and not val.startswith("pkg:"):
                tgt = f"pkg:{val}"
            elif pred == "imports_module" and not val.startswith(("code:", "doc:", "config:", "pkg:")) and "." in val:
                tgt = f"code:module:{val}" if f"code:module:{val}" in nodes_meta else val
            else:
                tgt = val
            _ensure_node(tgt, default_layer="external")
            ek = (eid, tgt, pred, eff_status)
            if ek not in seen_struct_edges:
                seen_struct_edges.add(ek)
                graph_edges.append(
                    {
                        "source": eid,
                        "target": tgt,
                        "type": pred,
                        "status": eff_status,
                        "confidence": "INFERRED" if float(f.get("extraction_score", 1.0)) < 0.9 else "EXTRACTED",
                        "fact_id": f["fact_id"],
                    }
                )

    # Project semantic fact edges (DEPENDS_ON, CONTRADICTS, SUPERSEDES, etc.) onto entity graph
    visible_fact_ids = {f["fact_id"]: f for f in visible_facts}
    seen_sem_edges: set[tuple[str, str, str]] = set()
    for e in edges_raw:
        fid_a = str(e["from_id"])
        fid_b = str(e["to_id"])
        etype = str(e["type"])
        fa = visible_fact_ids.get(fid_a) or fact_by_id.get(fid_a)
        fb = visible_fact_ids.get(fid_b) or fact_by_id.get(fid_b)
        if fa is None or fb is None:
            continue
        if fid_a not in visible_fact_ids and not include_historical:
            continue
        if fid_b not in visible_fact_ids and etype != "SUPERSEDES" and not include_historical:
            continue
        ent_a = str(fa["entity_id"])
        ent_b = str(fb["entity_id"])
        _ensure_node(ent_a)
        _ensure_node(ent_b)
        sk = (ent_a, ent_b, etype)
        if ent_a != ent_b and sk not in seen_sem_edges:
            seen_sem_edges.add(sk)
            graph_edges.append(
                {
                    "source": ent_a,
                    "target": ent_b,
                    "type": etype,
                    "status": str(fa.get("status", "ACTIVE")),
                    "confidence": "EXTRACTED",
                    "fact_id": fid_a,
                }
            )

    # Connect scoped entities (project:<id>/<local>) to their root hub and integrate ws_code_* graph + bridges
    present_ids = set(nodes_meta.keys())
    linked_pairs = {(ge["source"], ge["target"]) for ge in graph_edges} | {
        (ge["target"], ge["source"]) for ge in graph_edges
    }
    for eid in list(present_ids):
        if eid.startswith(("project:", "workspace:")) and "/" in eid:
            root_id = eid.split("/", 1)[0]
            if root_id not in nodes_meta:
                _ensure_node(root_id, default_layer="config")
                present_ids.add(root_id)
            if (root_id, eid) not in linked_pairs:
                linked_pairs.add((root_id, eid))
                linked_pairs.add((eid, root_id))
                graph_edges.append(
                    {
                        "source": root_id,
                        "target": eid,
                        "type": "CONTAINS",
                        "status": "ACTIVE",
                        "confidence": "EXTRACTED",
                        "fact_id": "",
                    }
                )

    # Connect cross-entity mentions in chat/doc facts (e.g., value/quote referencing another known entity)
    # Use O(total tokens) inverted-index word matching instead of O(facts * entities) uncompiled regex scans.
    import re as _re

    _word_re = _re.compile(r"\w+")
    simple_token_map: dict[str, list[str]] = {}
    complex_anchor_map: dict[str, list[tuple[str, _re.Pattern[str]]]] = {}
    for eid in nodes_meta:
        if nodes_meta[eid]["layer"] in {"external", "config"}:
            continue
        short = _short_label(eid).strip()
        if len(short) >= 5 and "/" not in short and not short.startswith("<"):
            token_l = short.lower()
            parts = _word_re.findall(token_l)
            if not parts:
                continue
            if len(parts) == 1 and parts[0] == token_l:
                simple_token_map.setdefault(token_l, []).append(eid)
            else:
                anchor = max(parts, key=len)
                pat = _re.compile(rf"(?<!\w){_re.escape(token_l)}(?!\w)")
                complex_anchor_map.setdefault(anchor, []).append((eid, pat))

    if simple_token_map or complex_anchor_map:
        for f in visible_facts:
            src_eid = str(f["entity_id"])
            if src_eid not in nodes_meta:
                continue
            blob = f"{f.get('value', '')} {quote_by_claim.get(f['fact_id'], '')}".lower()
            blob_words = set(_word_re.findall(blob))
            if not blob_words:
                continue
            matched_targets: list[str] = []
            for w in blob_words:
                eids = simple_token_map.get(w)
                if eids:
                    matched_targets.extend(eids)
                complex_cands = complex_anchor_map.get(w)
                if complex_cands:
                    for tgt_eid, pat in complex_cands:
                        if tgt_eid != src_eid and (src_eid, tgt_eid) not in linked_pairs and pat.search(blob):
                            matched_targets.append(tgt_eid)
            for tgt_eid in matched_targets:
                if tgt_eid == src_eid or (src_eid, tgt_eid) in linked_pairs:
                    continue
                linked_pairs.add((src_eid, tgt_eid))
                linked_pairs.add((tgt_eid, src_eid))
                graph_edges.append(
                    {
                        "source": src_eid,
                        "target": tgt_eid,
                        "type": "REFERENCES",
                        "status": str(f.get("_effective_status", "ACTIVE")),
                        "confidence": "INFERRED",
                        "fact_id": f["fact_id"],
                    }
                )

    # Merge CodeGraphStore AST nodes/edges and claim bridges when present
    try:
        with store._write_lock:
            has_cg = store.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='ws_code_nodes'"
            ).fetchone()
            if has_cg:
                if project_id:
                    cg_nodes = store.conn.execute(
                        "SELECT node_id, kind, path, name, lang FROM ws_code_nodes WHERE project_id=? AND kind='file'",
                        (project_id,),
                    ).fetchall()
                    cg_edges = store.conn.execute(
                        "SELECT src, dst, kind FROM ws_code_edges WHERE project_id=? AND kind IN ('imports','tests','references')",
                        (project_id,),
                    ).fetchall()
                    cg_refs = store.conn.execute(
                        "SELECT fact_id, node_id, reason FROM ws_claim_refs WHERE project_id=?",
                        (project_id,),
                    ).fetchall()
                    cg_all_nodes = store.conn.execute(
                        "SELECT node_id, path FROM ws_code_nodes WHERE project_id=?",
                        (project_id,),
                    ).fetchall()
                else:
                    cg_nodes = store.conn.execute(
                        "SELECT node_id, kind, path, name, lang FROM ws_code_nodes WHERE kind='file'"
                    ).fetchall()
                    cg_edges = store.conn.execute(
                        "SELECT src, dst, kind FROM ws_code_edges WHERE kind IN ('imports','tests','references')"
                    ).fetchall()
                    cg_refs = store.conn.execute(
                        "SELECT fact_id, node_id, reason FROM ws_claim_refs"
                    ).fetchall()
                    cg_all_nodes = store.conn.execute(
                        "SELECT node_id, path FROM ws_code_nodes"
                    ).fetchall()

                raw_to_file_ast: dict[str, str] = {}
                path_to_file_ast: dict[str, str] = {}
                for r in cg_nodes:
                    ast_id = f"ast:{r['node_id']}"
                    raw_to_file_ast[str(r["node_id"])] = ast_id
                    path_to_file_ast[str(r["path"])] = ast_id
                    m = _ensure_node(ast_id, default_layer="code")
                    m["kind"] = str(r["kind"])
                    if not m["summary"]:
                        m["summary"] = f"{r['lang']} file {r['path']}"
                for r in cg_all_nodes:
                    rnid = str(r["node_id"])
                    if rnid not in raw_to_file_ast and str(r["path"]) in path_to_file_ast:
                        raw_to_file_ast[rnid] = path_to_file_ast[str(r["path"])]

                for e in cg_edges:
                    s_ast = raw_to_file_ast.get(str(e["src"]))
                    d_ast = raw_to_file_ast.get(str(e["dst"]))
                    if s_ast and d_ast and s_ast != d_ast:
                        ek = (s_ast, d_ast, str(e["kind"]), "ACTIVE")
                        if ek not in seen_struct_edges:
                            seen_struct_edges.add(ek)
                            graph_edges.append(
                                {
                                    "source": s_ast,
                                    "target": d_ast,
                                    "type": str(e["kind"]),
                                    "status": "ACTIVE",
                                    "confidence": "EXTRACTED",
                                    "fact_id": "",
                                }
                            )

                for rr in cg_refs:
                    fact = visible_fact_ids.get(str(rr["fact_id"])) or fact_by_id.get(str(rr["fact_id"]))
                    d_ast = raw_to_file_ast.get(str(rr["node_id"]))
                    if fact is None or d_ast is None:
                        continue
                    src_eid = str(fact["entity_id"])
                    if src_eid not in nodes_meta:
                        continue
                    ek = (src_eid, d_ast, f"LINKED_{str(rr['reason']).upper()}", str(fact.get("status", "ACTIVE")))
                    if ek not in seen_struct_edges:
                        seen_struct_edges.add(ek)
                        graph_edges.append(
                            {
                                "source": src_eid,
                                "target": d_ast,
                                "type": f"LINKED_{str(rr['reason']).upper()}",
                                "status": str(fact.get("status", "ACTIVE")),
                                "confidence": "EXTRACTED",
                                "fact_id": str(rr["fact_id"]),
                            }
                        )
    except Exception:
        pass

    # Apply layer and optional subject neighborhood filters
    if layer_norm and layer_norm != "all":
        allowed = {nid for nid, m in nodes_meta.items() if m["layer"] == layer_norm}
        # Keep directly linked neighbors if one endpoint belongs to requested layer
        for ge in graph_edges:
            if ge["source"] in allowed or ge["target"] in allowed:
                if layer_norm == "chat":
                    # Retain code targets referenced via chat DEPENDS_ON / CONTRADICTS
                    if ge["type"] in {"DEPENDS_ON", "CONTRADICTS", "EXCEPTION_OF", "MODIFIES"}:
                        allowed.add(ge["source"])
                        allowed.add(ge["target"])
        nodes_meta = {nid: m for nid, m in nodes_meta.items() if nid in allowed}
        graph_edges = [ge for ge in graph_edges if ge["source"] in nodes_meta and ge["target"] in nodes_meta]

    if target_ent:
        adj: dict[str, set[str]] = {}
        for ge in graph_edges:
            adj.setdefault(ge["source"], set()).add(ge["target"])
            adj.setdefault(ge["target"], set()).add(ge["source"])
        if target_ent in nodes_meta:
            keep = {target_ent} | adj.get(target_ent, set())
            # Second hop for rich context
            for nb in list(keep):
                keep.update(adj.get(nb, set()))
            nodes_meta = {nid: m for nid, m in nodes_meta.items() if nid in keep}
            graph_edges = [ge for ge in graph_edges if ge["source"] in nodes_meta and ge["target"] in nodes_meta]
        else:
            nodes_meta = {}
            graph_edges = []

    g = nx.MultiDiGraph()
    for nid, m in nodes_meta.items():
        g.add_node(nid, **{k: v for k, v in m.items() if k != "facts"})
    for ge in graph_edges:
        g.add_edge(ge["source"], ge["target"], key=ge["type"], **ge)

    return g, nodes_meta, graph_edges


def _detect_communities(g_undirected: nx.Graph) -> list[list[str]]:
    if g_undirected.number_of_nodes() == 0:
        return []
    if g_undirected.number_of_edges() == 0:
        return [[n] for n in sorted(g_undirected.nodes())]

    try:
        raw_comms = list(nx.community.louvain_communities(g_undirected, seed=42))
    except Exception:
        raw_comms = [set(c) for c in nx.connected_components(g_undirected)]

    total_nodes = g_undirected.number_of_nodes()
    split_limit = max(10, int(0.25 * total_nodes))
    final_comms: list[list[str]] = []

    for comm in raw_comms:
        members = sorted(comm)
        if len(members) > split_limit and total_nodes >= 16:
            sub = g_undirected.subgraph(members)
            if sub.number_of_edges() > 0:
                try:
                    sub_comms = list(nx.community.louvain_communities(sub, resolution=1.6, seed=42))
                    if len(sub_comms) > 1:
                        for sc in sub_comms:
                            final_comms.append(sorted(sc))
                        continue
                except Exception:
                    pass
        final_comms.append(members)

    final_comms.sort(key=lambda c: (-len(c), c[0]))
    return final_comms


def analyze_graph(
    store: MemoryStore,
    *,
    as_of: datetime | str | None = None,
    layer: str = "all",
    include_historical: bool = False,
    subject: str | None = None,
    hops: int = 2,
    entity_resolver: EntityResolver | None = None,
    top_k: int = 10,
    project_id: str | None = None,
) -> dict[str, Any]:
    """Compute Louvain communities, god nodes, code-chat bridges, and optional k-hop neighborhood."""
    g, nodes_meta, graph_edges = build_unified_graph(
        store,
        as_of=as_of,
        layer=layer,
        include_historical=include_historical,
        subject=subject,
        entity_resolver=entity_resolver,
        project_id=project_id,
    )

    g_u = nx.Graph()
    for nid in g.nodes():
        g_u.add_node(nid)
    for ge in graph_edges:
        if ge["source"] != ge["target"]:
            g_u.add_edge(ge["source"], ge["target"])

    degrees = dict(g_u.degree())
    comms = _detect_communities(g_u)
    node_to_comm: dict[str, str] = {}
    community_summaries: list[dict[str, Any]] = []

    for idx, members in enumerate(comms):
        cid = f"comm-{idx}"
        label = _community_label(members, degrees)
        color = _COMMUNITY_PALETTE[idx % len(_COMMUNITY_PALETTE)]
        layers = dict(Counter(nodes_meta[m]["layer"] for m in members))
        disputed = sum(nodes_meta[m]["disputed_count"] for m in members)
        cascades = sum(nodes_meta[m]["cascade_count"] for m in members)
        for m in members:
            node_to_comm[m] = cid
            nodes_meta[m]["community_id"] = cid
            nodes_meta[m]["community_label"] = label
            nodes_meta[m]["color"] = color
        community_summaries.append(
            {
                "community_id": cid,
                "label": label,
                "color": color,
                "size": len(members),
                "layers": layers,
                "disputed_facts": disputed,
                "cascade_alerts": cascades,
                "sample_nodes": [nodes_meta[m]["label"] for m in sorted(members, key=lambda x: (-degrees.get(x, 0), x))[:6]],
            }
        )

    # God nodes ranked by degree + weighted betweenness (preferring semantic/symbol hubs over bare files)
    if g_u.number_of_nodes() <= 1500 and g_u.number_of_edges() > 0:
        betweenness = nx.betweenness_centrality(g_u, k=min(100, g_u.number_of_nodes()), seed=42)
    else:
        betweenness = {n: 0.0 for n in g_u.nodes()}

    non_stub_nodes = [n for n in g_u.nodes() if not _is_file_stub(n, nodes_meta[n])]
    hub_pool = non_stub_nodes if len(non_stub_nodes) >= 3 else list(g_u.nodes())
    god_nodes = [
        {
            "entity_id": nid,
            "label": nodes_meta[nid]["label"],
            "layer": nodes_meta[nid]["layer"],
            "community_id": node_to_comm.get(nid, "comm-0"),
            "degree": int(degrees.get(nid, 0)),
            "betweenness": round(float(betweenness.get(nid, 0.0)), 4),
            "active_facts": int(nodes_meta[nid]["active_count"]),
            "disputed_facts": int(nodes_meta[nid]["disputed_count"]),
            "cascade_alerts": int(nodes_meta[nid]["cascade_count"]),
        }
        for nid in sorted(
            hub_pool,
            key=lambda n: (-degrees.get(n, 0), -betweenness.get(n, 0.0), n),
        )[: max(1, int(top_k))]
        if degrees.get(nid, 0) > 0
    ]

    # Cross-community & cross-layer bridges
    bridges: list[dict[str, Any]] = []
    seen_bridge: set[tuple[str, str, str]] = set()
    for ge in graph_edges:
        src, tgt, etype = ge["source"], ge["target"], ge["type"]
        if src == tgt:
            continue
        c_src = node_to_comm.get(src)
        c_tgt = node_to_comm.get(tgt)
        l_src = nodes_meta[src]["layer"]
        l_tgt = nodes_meta[tgt]["layer"]
        cross_layer = (
            l_src != l_tgt
            and l_src != "external"
            and l_tgt != "external"
            and ("chat" in {l_src, l_tgt} or "doc" in {l_src, l_tgt})
        )
        cross_comm = c_src != c_tgt and l_src != "external" and l_tgt != "external"
        is_risk = ge.get("status") in {"DISPUTED", "INVALIDATED_BY_CASCADE"} or etype in {"CONTRADICTS", "DEPENDS_ON"}
        if cross_layer or is_risk or (cross_comm and degrees.get(src, 0) >= 2 and degrees.get(tgt, 0) >= 2):
            bk = (src, tgt, etype)
            if bk not in seen_bridge:
                seen_bridge.add(bk)
                bridges.append(
                    {
                        "source": src,
                        "target": tgt,
                        "source_label": nodes_meta[src]["label"],
                        "target_label": nodes_meta[tgt]["label"],
                        "source_layer": l_src,
                        "target_layer": l_tgt,
                        "edge_type": etype,
                        "status": ge.get("status", "ACTIVE"),
                        "cross_community": cross_comm,
                        "cross_layer": cross_layer,
                    }
                )
    bridges.sort(
        key=lambda b: (
            0 if b["status"] in {"DISPUTED", "INVALIDATED_BY_CASCADE"} else 1,
            0 if b["cross_layer"] else 1,
            b["source"],
            b["target"],
        )
    )

    neighborhood: dict[str, Any] | None = None
    target_ent = entity_resolver.resolve(subject).entity_id if (subject and entity_resolver) else subject
    if target_ent and target_ent in g_u:
        q = deque([(target_ent, 0)])
        visited = {target_ent: 0}
        max_h = max(1, min(3, int(hops)))
        while q and len(visited) < 80:
            cur, dist = q.popleft()
            if dist >= max_h:
                continue
            for nb in sorted(g_u.neighbors(cur)):
                if nb not in visited:
                    visited[nb] = dist + 1
                    q.append((nb, dist + 1))
        neighborhood = {
            "center": target_ent,
            "hops": max_h,
            "nodes": [
                {
                    "entity_id": nid,
                    "distance": dist,
                    "layer": nodes_meta[nid]["layer"],
                    "active_facts": nodes_meta[nid]["active_count"],
                    "disputed_facts": nodes_meta[nid]["disputed_count"],
                    "cascade_alerts": nodes_meta[nid]["cascade_count"],
                    "summary": nodes_meta[nid]["summary"],
                }
                for nid, dist in sorted(visited.items(), key=lambda kv: (kv[1], kv[0]))
            ],
            "edges": [ge for ge in graph_edges if ge["source"] in visited and ge["target"] in visited],
        }

    disputed_nodes = [
        {"entity_id": nid, "label": m["label"], "layer": m["layer"], "disputed_count": m["disputed_count"]}
        for nid, m in sorted(nodes_meta.items())
        if m["disputed_count"] > 0
    ]
    cascade_nodes = [
        {"entity_id": nid, "label": m["label"], "layer": m["layer"], "cascade_count": m["cascade_count"]}
        for nid, m in sorted(nodes_meta.items())
        if m["cascade_count"] > 0
    ]

    as_of_dt = ensure_utc(as_of) if as_of is not None else None
    layer_norm = (layer or "all").strip().lower()

    return {
        "as_of": iso_utc(as_of_dt) if as_of_dt else None,
        "layer": layer_norm,
        "include_historical": include_historical,
        "summary": {
            "total_nodes": g.number_of_nodes(),
            "total_edges": len(graph_edges),
            "communities": len(community_summaries),
            "disputed_nodes": len(disputed_nodes),
            "cascade_alert_nodes": len(cascade_nodes),
            "layers": dict(Counter(m["layer"] for m in nodes_meta.values())),
        },
        "communities": community_summaries,
        "god_nodes": god_nodes,
        "bridges": bridges[:30],
        "disputed_nodes": disputed_nodes,
        "cascade_nodes": cascade_nodes,
        "neighborhood": neighborhood,
        "_nodes_meta": nodes_meta,
        "_edges": graph_edges,
        "_degrees": degrees,
    }


def render_interactive_html(
    analytics_bundle: dict[str, Any],
    *,
    title: str = "MemoryMesh Unified Knowledge Graph",
) -> str:
    """Render a self-contained offline HTML5 Canvas interactive graph with XSS sanitization."""
    nodes_meta: dict[str, dict[str, Any]] = analytics_bundle.get("_nodes_meta", {})
    edges: list[dict[str, Any]] = analytics_bundle.get("_edges", [])
    degrees: dict[str, int] = analytics_bundle.get("_degrees", {})
    communities: list[dict[str, Any]] = analytics_bundle.get("communities", [])
    summary = dict(analytics_bundle.get("summary", {}))

    meta_mode = False
    if len(nodes_meta) > MAX_NODES_FOR_VIZ:
        meta_mode = True
        comm_nodes: list[dict[str, Any]] = []
        node_to_comm = {nid: m.get("community_id", "comm-0") for nid, m in nodes_meta.items()}
        for c in communities:
            cid = c["community_id"]
            comm_nodes.append(
                {
                    "id": cid,
                    "label": f"{c['label']} ({c['size']})",
                    "layer": max(c["layers"], key=c["layers"].get) if c.get("layers") else "code",
                    "community_id": cid,
                    "community_label": c["label"],
                    "color": c["color"],
                    "degree": c["size"],
                    "active_count": c["size"],
                    "historical_count": 0,
                    "disputed_count": c["disputed_facts"],
                    "cascade_count": c["cascade_alerts"],
                    "summary": f"Aggregated community with {c['size']} nodes: {', '.join(c['sample_nodes'])}",
                    "facts": [],
                }
            )
        edge_counts: Counter[tuple[str, str]] = Counter()
        for ge in edges:
            ca = node_to_comm.get(ge["source"])
            cb = node_to_comm.get(ge["target"])
            if ca and cb and ca != cb:
                pair = (ca, cb) if ca < cb else (cb, ca)
                edge_counts[pair] += 1
        viz_nodes = comm_nodes
        viz_edges = [
            {
                "source": a,
                "target": b,
                "type": f"bridge ({cnt})",
                "status": "ACTIVE",
                "confidence": "EXTRACTED",
            }
            for (a, b), cnt in edge_counts.items()
        ]
    else:
        viz_nodes = [
            {
                "id": nid,
                "label": m["label"],
                "layer": m["layer"],
                "community_id": m.get("community_id", "comm-0"),
                "community_label": m.get("community_label", "cluster"),
                "color": m.get("color", "#38bdf8"),
                "degree": int(degrees.get(nid, 0)),
                "active_count": int(m.get("active_count", 0)),
                "historical_count": int(m.get("historical_count", 0)),
                "disputed_count": int(m.get("disputed_count", 0)),
                "cascade_count": int(m.get("cascade_count", 0)),
                "summary": m.get("summary", ""),
                "deleted": bool(m.get("deleted", False)),
                "facts": m.get("facts", [])[:60],
            }
            for nid, m in sorted(nodes_meta.items())
        ]
        viz_edges = edges

    payload = {
        "title": title,
        "meta_mode": meta_mode,
        "summary": summary,
        "as_of": analytics_bundle.get("as_of"),
        "communities": communities,
        "god_nodes": analytics_bundle.get("god_nodes", []),
        "nodes": viz_nodes,
        "edges": viz_edges,
    }
    safe_title = _html.escape(title, quote=True)
    safe_json = _safe_json_for_script(payload)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{safe_title}</title>
<style>
  :root {{
    --bg: #0b1020; --panel: #131a2e; --border: #25304d; --text: #e2e8f0;
    --muted: #94a3b8; --accent: #38bdf8; --warn: #f59e0b; --danger: #ef4444; --ok: #34d399;
  }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; height: 100%; background: var(--bg); color: var(--text); font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; overflow: hidden; }}
  #app {{ display: grid; grid-template-columns: 280px 1fr 340px; grid-template-rows: 54px 1fr; height: 100vh; }}
  header {{ grid-column: 1 / 4; background: var(--panel); border-bottom: 1px solid var(--border); display: flex; align-items: center; gap: 10px; padding: 0 14px; }}
  header h1 {{ font-size: 15px; font-weight: 600; margin: 0; white-space: nowrap; color: #f8fafc; }}
  .badge {{ font-size: 11px; padding: 2px 7px; border-radius: 999px; background: #1e293b; border: 1px solid var(--border); color: var(--muted); white-space: nowrap; }}
  .badge.warn {{ border-color: var(--warn); color: #fcd34d; }}
  .badge.danger {{ border-color: var(--danger); color: #fca5a5; }}
  #search {{ flex: 1; max-width: 280px; background: #0f172a; border: 1px solid var(--border); color: var(--text); border-radius: 6px; padding: 6px 10px; font-size: 13px; }}
  .btn {{ background: #1e293b; color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 5px 9px; font-size: 12px; cursor: pointer; }}
  .btn:hover {{ border-color: var(--accent); }}
  .btn.active {{ background: #0369a1; border-color: var(--accent); }}
  aside {{ background: var(--panel); overflow-y: auto; padding: 12px; font-size: 12px; }}
  #left {{ border-right: 1px solid var(--border); }}
  #right {{ border-left: 1px solid var(--border); }}
  #stage-wrap {{ position: relative; overflow: hidden; background: radial-gradient(circle at center, #111936 0%, #090d1a 100%); }}
  canvas {{ width: 100%; height: 100%; display: block; cursor: grab; }}
  canvas:active {{ cursor: grabbing; }}
  h2 {{ font-size: 12px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); margin: 12px 0 6px; }}
  h2:first-child {{ margin-top: 0; }}
  .item {{ padding: 6px 8px; border-radius: 6px; margin-bottom: 4px; background: #0f172a; border: 1px solid transparent; cursor: pointer; display: flex; align-items: center; justify-content: space-between; gap: 6px; }}
  .item:hover {{ border-color: var(--border); }}
  .swatch {{ width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }}
  .fact-card {{ background: #0f172a; border: 1px solid var(--border); border-radius: 8px; padding: 8px; margin-bottom: 8px; }}
  .fact-head {{ display: flex; justify-content: space-between; gap: 6px; font-weight: 600; margin-bottom: 4px; font-size: 12px; }}
  .fact-meta {{ font-size: 11px; color: var(--muted); margin-bottom: 4px; }}
  .fact-quote {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 11px; background: #090d1a; padding: 5px; border-radius: 4px; color: #cbd5e1; word-break: break-word; }}
  .st-ACTIVE {{ color: var(--ok); }}
  .st-HISTORICAL {{ color: var(--muted); }}
  .st-DISPUTED {{ color: var(--warn); }}
  .st-INVALIDATED_BY_CASCADE {{ color: var(--danger); }}
  #meta-banner {{ position: absolute; top: 10px; left: 10px; background: rgba(19, 26, 46, 0.92); border: 1px solid var(--warn); padding: 6px 10px; border-radius: 6px; font-size: 12px; display: none; }}
  #hud {{ position: absolute; bottom: 10px; left: 10px; background: rgba(15, 23, 42, 0.85); border: 1px solid var(--border); padding: 5px 9px; border-radius: 6px; font-size: 11px; color: var(--muted); }}
</style>
</head>
<body>
<div id="app">
  <header>
    <h1>{safe_title}</h1>
    <span class="badge" id="stat-nodes">0 nodes</span>
    <span class="badge" id="stat-edges">0 edges</span>
    <span class="badge warn" id="stat-disputes" style="display:none">0 disputed</span>
    <span class="badge danger" id="stat-cascades" style="display:none">0 cascade alerts</span>
    <span class="badge" id="stat-asof" style="display:none"></span>
    <input id="search" type="search" placeholder="Search symbol, module, claim, quote..." />
    <button class="btn layer-btn active" data-layer="all">All</button>
    <button class="btn layer-btn" data-layer="code">Code</button>
    <button class="btn layer-btn" data-layer="doc">Docs</button>
    <button class="btn layer-btn" data-layer="config">Config</button>
    <button class="btn layer-btn" data-layer="chat">Chat</button>
    <button class="btn layer-btn" data-layer="external">Ext</button>
    <button class="btn active" id="btn-historical">Historical</button>
    <button class="btn" id="btn-alerts">Alerts Only</button>
    <button class="btn" id="btn-fit">Fit</button>
  </header>

  <aside id="left">
    <h2>Communities</h2>
    <div id="comm-list"></div>
    <h2>God Nodes (Hubs)</h2>
    <div id="god-list"></div>
  </aside>

  <main id="stage-wrap">
    <div id="meta-banner"></div>
    <canvas id="stage"></canvas>
    <div id="hud">Drag node to move · Drag canvas to pan · Scroll to zoom · Click node to inspect</div>
  </main>

  <aside id="right">
    <h2>Inspector</h2>
    <div id="inspector">Click any node or choose a God Node on the left to inspect its bi-temporal provenance, dependencies, and quotes.</div>
  </aside>
</div>

<script id="mm-graph-data" type="application/json">{safe_json}</script>
<script>
(function() {{
  const DATA = JSON.parse(document.getElementById("mm-graph-data").textContent || "{{}}");
  const canvas = document.getElementById("stage");
  const ctx = canvas.getContext("2d");

  const rawNodes = DATA.nodes || [];
  const rawEdges = DATA.edges || [];
  const nodeMap = new Map();
  const commIndex = new Map();
  (DATA.communities || []).forEach((c, i) => commIndex.set(c.community_id, i));

  // Initial golden-angle clustered placement + deterministic force relaxation
  const totalComms = Math.max(1, (DATA.communities || []).length);
  rawNodes.forEach((n, idx) => {{
    const ci = commIndex.get(n.community_id) || 0;
    const angle = (ci / totalComms) * Math.PI * 2;
    const ring = 140 + (ci % 3) * 110;
    const jitterAngle = ((idx * 137.508) % 360) * Math.PI / 180;
    const jitterR = 25 + (idx % 9) * 12;
    n.x = Math.cos(angle) * ring + Math.cos(jitterAngle) * jitterR;
    n.y = Math.sin(angle) * ring + Math.sin(jitterAngle) * jitterR;
    n.vx = 0; n.vy = 0;
    n.radius = Math.max(5, Math.min(20, 5 + Math.sqrt((n.degree || 0) + 1) * 2.2));
    nodeMap.set(n.id, n);
  }});

  const edges = rawEdges
    .map(e => ({{ ...e, src: nodeMap.get(e.source), tgt: nodeMap.get(e.target) }}))
    .filter(e => e.src && e.tgt);

  // Fast initial layout passes bounded to keep load instantaneous
  const iters = rawNodes.length > 600 ? 35 : 90;
  for (let k = 0; k < iters; k++) {{
    const nLen = rawNodes.length;
    if (nLen <= 900) {{
      for (let i = 0; i < nLen; i++) {{
        const a = rawNodes[i];
        for (let j = i + 1; j < nLen; j++) {{
          const b = rawNodes[j];
          const dx = b.x - a.x || 0.1;
          const dy = b.y - a.y || 0.1;
          const d2 = dx * dx + dy * dy + 25;
          if (d2 > 64000) continue;
          const f = 520 / d2;
          a.vx -= dx * f; a.vy -= dy * f;
          b.vx += dx * f; b.vy += dy * f;
        }}
      }}
    }}
    for (const e of edges) {{
      const dx = e.tgt.x - e.src.x;
      const dy = e.tgt.y - e.src.y;
      const d = Math.hypot(dx, dy) || 1;
      const targetLen = e.src.community_id === e.tgt.community_id ? 65 : 135;
      const f = (d - targetLen) * 0.03;
      const fx = (dx / d) * f, fy = (dy / d) * f;
      e.src.vx += fx; e.src.vy += fy;
      e.tgt.vx -= fx; e.tgt.vy -= fy;
    }}
    for (const n of rawNodes) {{
      n.vx = (n.vx - n.x * 0.008) * 0.72;
      n.vy = (n.vy - n.y * 0.008) * 0.72;
      n.x += n.vx; n.y += n.vy;
    }}
  }}

  const state = {{
    layer: "all",
    showHistorical: true,
    alertsOnly: false,
    search: "",
    hiddenComms: new Set(),
    selectedId: null,
    focusNeighbors: false,
    camX: 0, camY: 0, zoom: 1,
    draggingNode: null, panning: false, lastMouse: null,
  }};

  document.getElementById("stat-nodes").textContent = `${{DATA.summary?.total_nodes ?? rawNodes.length}} nodes`;
  document.getElementById("stat-edges").textContent = `${{DATA.summary?.total_edges ?? edges.length}} edges`;
  if ((DATA.summary?.disputed_nodes || 0) > 0) {{
    const el = document.getElementById("stat-disputes");
    el.textContent = `${{DATA.summary.disputed_nodes}} disputed`;
    el.style.display = "inline-block";
  }}
  if ((DATA.summary?.cascade_alert_nodes || 0) > 0) {{
    const el = document.getElementById("stat-cascades");
    el.textContent = `${{DATA.summary.cascade_alert_nodes}} cascade alerts`;
    el.style.display = "inline-block";
  }}
  if (DATA.as_of) {{
    const el = document.getElementById("stat-asof");
    el.textContent = `as_of: ${{DATA.as_of}}`;
    el.style.display = "inline-block";
  }}
  if (DATA.meta_mode) {{
    const mb = document.getElementById("meta-banner");
    mb.textContent = `Large graph (>5,000 nodes): displaying aggregated community meta-graph. Filter by subject or layer to drill down.`;
    mb.style.display = "block";
  }}

  function esc(s) {{
    return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
  }}

  const commList = document.getElementById("comm-list");
  (DATA.communities || []).forEach(c => {{
    const row = document.createElement("label");
    row.className = "item";
    row.innerHTML = `<span style="display:flex;align-items:center;gap:6px;overflow:hidden"><input type="checkbox" checked data-comm="${{esc(c.community_id)}}" /><span class="swatch" style="background:${{esc(c.color)}}"></span><span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${{esc(c.label)}}</span></span><span class="badge">${{c.size}}</span>`;
    row.querySelector("input").addEventListener("change", ev => {{
      if (ev.target.checked) state.hiddenComms.delete(c.community_id);
      else state.hiddenComms.add(c.community_id);
      draw();
    }});
    commList.appendChild(row);
  }});

  const godList = document.getElementById("god-list");
  (DATA.god_nodes || []).forEach(g => {{
    const btn = document.createElement("div");
    btn.className = "item";
    btn.innerHTML = `<span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${{esc(g.label)}}</span><span class="badge">${{g.degree}}</span>`;
    btn.addEventListener("click", () => {{
      const n = nodeMap.get(g.entity_id);
      if (n) selectNode(n, true);
    }});
    godList.appendChild(btn);
  }});

  function isNodeVisible(n) {{
    if (state.hiddenComms.has(n.community_id)) return false;
    if (state.layer !== "all" && n.layer !== state.layer) return false;
    if (!state.showHistorical && n.active_count === 0 && n.disputed_count === 0 && n.cascade_count === 0 && n.historical_count > 0) return false;
    if (state.alertsOnly && n.disputed_count === 0 && n.cascade_count === 0) return false;
    if (state.search) {{
      const q = state.search.toLowerCase();
      const hitMeta = n.id.toLowerCase().includes(q) || n.label.toLowerCase().includes(q) || (n.summary || "").toLowerCase().includes(q);
      const hitFact = (n.facts || []).some(f => (f.predicate + " " + f.value + " " + (f.quote || "")).toLowerCase().includes(q));
      if (!hitMeta && !hitFact) return false;
    }}
    if (state.focusNeighbors && state.selectedId) {{
      if (n.id === state.selectedId) return true;
      const connected = edges.some(e => (e.source === state.selectedId && e.target === n.id) || (e.target === state.selectedId && e.source === n.id));
      if (!connected) return false;
    }}
    return true;
  }}

  function selectNode(n, centerCam) {{
    state.selectedId = n ? n.id : null;
    if (n && centerCam) {{
      state.camX = n.x;
      state.camY = n.y;
      state.zoom = Math.max(state.zoom, 1.25);
    }}
    renderInspector(n);
    draw();
  }}

  function renderInspector(n) {{
    const box = document.getElementById("inspector");
    if (!n) {{
      box.innerHTML = "Click any node to inspect its bi-temporal facts, provenance quotes, and edges.";
      return;
    }}
    const neighborEdges = edges.filter(e => e.source === n.id || e.target === n.id);
    const factsHtml = (n.facts || []).map(f => `
      <div class="fact-card">
        <div class="fact-head">
          <span>${{esc(f.predicate)}} ${{f.polarity ? "=" : "!="}} ${{esc(f.value)}}</span>
          <span class="st-${{esc(f.status)}}">${{esc(f.status)}}</span>
        </div>
        <div class="fact-meta">trust=${{Number(f.trust).toFixed(2)}} · valid_from=${{esc(f.valid_from)}}${{f.valid_to ? " -> " + esc(f.valid_to) : ""}}</div>
        ${{f.quote ? `<div class="fact-quote">${{esc(f.quote)}}</div>` : ""}}
      </div>
    `).join("");

    const edgeHtml = neighborEdges.slice(0, 25).map(e => {{
      const dir = e.source === n.id ? `-> ${{esc(e.tgt.label)}}` : `<- ${{esc(e.src.label)}}`;
      return `<div class="fact-meta">${{esc(e.type)}} ${{dir}} (${{esc(e.status)}})</div>`;
    }}).join("");

    box.innerHTML = `
      <div style="margin-bottom:8px;">
        <div style="font-weight:700;font-size:14px;word-break:break-all">${{esc(n.label)}}</div>
        <div class="fact-meta">${{esc(n.id)}}</div>
        <span class="badge">${{esc(n.layer)}}</span>
        <span class="badge">${{esc(n.community_label)}}</span>
        <button class="btn" id="btn-focus-nb" style="margin-left:4px">${{state.focusNeighbors ? "Show All" : "Focus Neighbors"}}</button>
      </div>
      ${{n.summary ? `<div class="fact-quote" style="margin-bottom:8px">${{esc(n.summary)}}</div>` : ""}}
      <h2>Facts (${{(n.facts || []).length}})</h2>
      ${{factsHtml || '<div class="fact-meta">Structural target node</div>'}}
      <h2>Edges (${{neighborEdges.length}})</h2>
      ${{edgeHtml || '<div class="fact-meta">No edges in current view</div>'}}
    `;
    const focBtn = document.getElementById("btn-focus-nb");
    if (focBtn) {{
      focBtn.addEventListener("click", () => {{
        state.focusNeighbors = !state.focusNeighbors;
        renderInspector(n);
        draw();
      }});
    }}
  }}

  function fitCamera() {{
    const visible = rawNodes.filter(isNodeVisible);
    if (!visible.length) return;
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of visible) {{
      minX = Math.min(minX, n.x); maxX = Math.max(maxX, n.x);
      minY = Math.min(minY, n.y); maxY = Math.max(maxY, n.y);
    }}
    state.camX = (minX + maxX) / 2;
    state.camY = (minY + maxY) / 2;
    const w = canvas.clientWidth || 800;
    const h = canvas.clientHeight || 600;
    const span = Math.max(200, maxX - minX + 120, maxY - minY + 120);
    state.zoom = Math.max(0.2, Math.min(2.0, Math.min(w, h) / span));
    draw();
  }}

  function resize() {{
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.parentElement.getBoundingClientRect();
    canvas.width = Math.max(1, Math.floor(rect.width * dpr));
    canvas.height = Math.max(1, Math.floor(rect.height * dpr));
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }}

  function toWorld(sx, sy) {{
    const w = canvas.clientWidth, h = canvas.clientHeight;
    return {{ x: (sx - w / 2) / state.zoom + state.camX, y: (sy - h / 2) / state.zoom + state.camY }};
  }}

  function draw() {{
    const w = canvas.clientWidth, h = canvas.clientHeight;
    ctx.clearRect(0, 0, w, h);
    ctx.save();
    ctx.translate(w / 2, h / 2);
    ctx.scale(state.zoom, state.zoom);
    ctx.translate(-state.camX, -state.camY);

    const visibleSet = new Set();
    for (const n of rawNodes) if (isNodeVisible(n)) visibleSet.add(n.id);

    for (const e of edges) {{
      if (!visibleSet.has(e.source) || !visibleSet.has(e.target)) continue;
      if (!state.showHistorical && e.status === "HISTORICAL") continue;
      ctx.save();
      const highlight = state.selectedId && (e.source === state.selectedId || e.target === state.selectedId);
      if (e.status === "HISTORICAL" || e.confidence === "INFERRED") ctx.setLineDash([4, 4]);
      if (e.type === "CONTRADICTS" || e.status === "DISPUTED") ctx.strokeStyle = "#f59e0b";
      else if (e.status === "INVALIDATED_BY_CASCADE") ctx.strokeStyle = "#ef4444";
      else if (e.type === "DEPENDS_ON") ctx.strokeStyle = "#a78bfa";
      else ctx.strokeStyle = highlight ? "#38bdf8" : "rgba(148, 163, 184, 0.28)";
      ctx.lineWidth = highlight ? 2.0 / state.zoom : 1.0 / state.zoom;
      ctx.beginPath();
      ctx.moveTo(e.src.x, e.src.y);
      ctx.lineTo(e.tgt.x, e.tgt.y);
      ctx.stroke();
      ctx.restore();
    }}

    for (const n of rawNodes) {{
      if (!visibleSet.has(n.id)) continue;
      const isSel = n.id === state.selectedId;
      ctx.save();
      ctx.beginPath();
      ctx.arc(n.x, n.y, n.radius, 0, Math.PI * 2);
      ctx.fillStyle = n.color || "#38bdf8";
      if (n.deleted || (n.active_count === 0 && n.disputed_count === 0 && n.cascade_count === 0 && n.historical_count > 0)) ctx.globalAlpha = 0.4;
      ctx.fill();
      if (n.cascade_count > 0) {{ ctx.strokeStyle = "#ef4444"; ctx.lineWidth = 2.8 / state.zoom; ctx.stroke(); }}
      else if (n.disputed_count > 0) {{ ctx.strokeStyle = "#f59e0b"; ctx.lineWidth = 2.5 / state.zoom; ctx.stroke(); }}
      else if (n.deleted) {{ ctx.setLineDash([3, 3]); ctx.strokeStyle = "#94a3b8"; ctx.lineWidth = 1.8 / state.zoom; ctx.stroke(); }}
      else if (isSel) {{ ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 2.5 / state.zoom; ctx.stroke(); }}
      ctx.restore();

      if (state.zoom >= 0.65 || isSel || n.degree >= 3) {{
        ctx.fillStyle = "#e2e8f0";
        ctx.font = `${{Math.max(9, Math.round(11 / Math.sqrt(Math.max(0.5, state.zoom))))}}px system-ui, sans-serif`;
        ctx.fillText(n.label, n.x + n.radius + 3, n.y + 3);
      }}
    }}
    ctx.restore();
  }}

  canvas.addEventListener("mousedown", ev => {{
    const rect = canvas.getBoundingClientRect();
    const wp = toWorld(ev.clientX - rect.left, ev.clientY - rect.top);
    let hit = null;
    for (const n of rawNodes) {{
      if (!isNodeVisible(n)) continue;
      if (Math.hypot(n.x - wp.x, n.y - wp.y) <= n.radius + 4 / state.zoom) {{ hit = n; break; }}
    }}
    state.lastMouse = {{ x: ev.clientX, y: ev.clientY, moved: false }};
    if (hit) state.draggingNode = hit;
    else state.panning = true;
  }});

  window.addEventListener("mousemove", ev => {{
    if (!state.draggingNode && !state.panning) return;
    const dx = ev.clientX - state.lastMouse.x;
    const dy = ev.clientY - state.lastMouse.y;
    if (Math.abs(dx) > 2 || Math.abs(dy) > 2) state.lastMouse.moved = true;
    state.lastMouse.x = ev.clientX;
    state.lastMouse.y = ev.clientY;
    if (state.draggingNode) {{
      state.draggingNode.x += dx / state.zoom;
      state.draggingNode.y += dy / state.zoom;
      draw();
    }} else if (state.panning) {{
      state.camX -= dx / state.zoom;
      state.camY -= dy / state.zoom;
      draw();
    }}
  }});

  window.addEventListener("mouseup", () => {{
    if (state.draggingNode && state.lastMouse && !state.lastMouse.moved) selectNode(state.draggingNode, false);
    else if (state.panning && state.lastMouse && !state.lastMouse.moved) selectNode(null, false);
    state.draggingNode = null;
    state.panning = false;
  }});

  canvas.addEventListener("wheel", ev => {{
    ev.preventDefault();
    const factor = ev.deltaY < 0 ? 1.12 : 0.89;
    state.zoom = Math.max(0.15, Math.min(4.0, state.zoom * factor));
    draw();
  }}, {{ passive: false }});

  document.getElementById("search").addEventListener("input", ev => {{
    state.search = ev.target.value || "";
    draw();
  }});
  document.querySelectorAll(".layer-btn").forEach(b => {{
    b.addEventListener("click", () => {{
      document.querySelectorAll(".layer-btn").forEach(x => x.classList.remove("active"));
      b.classList.add("active");
      state.layer = b.dataset.layer;
      draw();
    }});
  }});
  document.getElementById("btn-historical").addEventListener("click", ev => {{
    state.showHistorical = !state.showHistorical;
    ev.target.classList.toggle("active", state.showHistorical);
    draw();
  }});
  document.getElementById("btn-alerts").addEventListener("click", ev => {{
    state.alertsOnly = !state.alertsOnly;
    ev.target.classList.toggle("active", state.alertsOnly);
    draw();
  }});
  document.getElementById("btn-fit").addEventListener("click", fitCamera);

  window.addEventListener("resize", resize);
  resize();
  fitCamera();
}})();
</script>
</body>
</html>
"""
