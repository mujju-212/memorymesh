"""Streamlit visual explorer for MemoryMesh (PRD §14.1)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from typing import Any

import networkx as nx
import plotly.graph_objects as go
import streamlit as st
import streamlit.components.v1 as components

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.entities import EntityResolver
from memorymesh.core.events import (
    EventKind,
    EventType,
    ExtractionLabel,
    Role,
    SourceClass,
    ensure_utc,
    iso_utc,
)
from memorymesh.core.replay import replay_store
from memorymesh.core.retrieval import _context_matches_query, _context_matches_query_filter
from memorymesh.eval.extractor_eval import evaluate_extractor
from memorymesh.eval.report import run_full_evaluation
from memorymesh.ui.demo_seed import get_demo_steps, seed_demo

STATUS_COLORS = {
    "ACTIVE": "#22c55e",
    "HISTORICAL": "#9ca3af",
    "DISPUTED": "#f59e0b",
    "REJECTED": "#ef4444",
    "RETRACTED": "#dc2626",
    "QUARANTINED": "#7f1d1d",
    "SUSPECT": "#a855f7",
    "INVALIDATED_BY_CASCADE": "#9333ea",
}


def _remove_db_files(db_path: str) -> None:
    """Remove SQLite DB file and its WAL/SHM sidecars if present."""
    if not db_path or db_path == ":memory:":
        return
    for suffix in ("", "-wal", "-shm"):
        candidate = f"{db_path}{suffix}"
        if os.path.exists(candidate):
            os.remove(candidate)


def _close_cached_engine() -> None:
    """Close any cached MemoryMesh engine in session_state cleanly."""
    old = st.session_state.pop("mm_engine", None)
    if old is not None:
        try:
            old.close()
        except Exception:
            pass


def _get_engine(db_path: str) -> MemoryMesh:
    """Return a cached MemoryMesh engine for db_path, closing stale connections on switch."""
    cached_path = st.session_state.get("mm_db_path")
    cached_engine = st.session_state.get("mm_engine")
    if cached_engine is not None and cached_path == db_path:
        return cached_engine
    _close_cached_engine()
    st.session_state["mm_db_path"] = db_path
    st.session_state["demo_step_idx"] = 0
    engine = MemoryMesh(db_path=db_path)
    st.session_state["mm_engine"] = engine
    return engine


def _reset_engine(db_path: str, delete_file: bool = True) -> MemoryMesh:
    """Close cached engine, optionally delete DB + WAL/SHM files, and return a fresh engine."""
    _close_cached_engine()
    if delete_file:
        _remove_db_files(db_path)
    st.session_state["mm_db_path"] = db_path
    st.session_state["demo_step_idx"] = 0
    engine = MemoryMesh(db_path=db_path)
    st.session_state["mm_engine"] = engine
    return engine


def _parse_json_dict(raw: str, field_name: str = "JSON") -> dict[str, str]:
    text = (raw or "").strip()
    if not text:
        return {}
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError(f"{field_name} must be a JSON object")
    return {str(k): str(v) for k, v in parsed.items()}


def _render_graph(mm: MemoryMesh) -> go.Figure:
    facts = mm.store.list_facts()
    edges = mm.store.list_edges()

    g = nx.DiGraph()
    for f in facts:
        label = f"{f['entity_id']}.{f['predicate']}={f['value']}\n[{f['status']}]"
        g.add_node(f["fact_id"], label=label, status=f["status"], conf=f["confidence"], ctx=f["context"])
    for e in edges:
        if e["from_id"] in g and e["to_id"] in g:
            g.add_edge(e["from_id"], e["to_id"], type=e["type"])

    if len(g.nodes) == 0:
        return go.Figure()

    pos = nx.spring_layout(g, seed=42, k=1.2)
    fig = go.Figure()

    edge_colors = {
        "SUPERSEDES": "#6b7280",
        "MODIFIES": "#3b82f6",
        "CONTRADICTS": "#ef4444",
        "DEPENDS_ON": "#9333ea",
        "EXCEPTION_OF": "#14b8a6",
    }
    mid_x: list[float] = []
    mid_y: list[float] = []
    mid_text: list[str] = []
    mid_colors: list[str] = []

    for u, v, data in g.edges(data=True):
        x0, y0 = pos[u]
        x1, y1 = pos[v]
        etype = data.get("type", "")
        color = edge_colors.get(etype, "#64748b")
        fig.add_trace(
            go.Scatter(
                x=[x0, x1, None],
                y=[y0, y1, None],
                mode="lines",
                line=dict(
                    width=2,
                    color=color,
                    dash="dash" if etype == "DEPENDS_ON" else "solid",
                ),
                hoverinfo="text",
                text=f"{etype}: {u[:8]} -> {v[:8]}",
                name=etype,
                showlegend=False,
            )
        )
        mid_x.append((x0 + x1) / 2.0)
        mid_y.append((y0 + y1) / 2.0)
        mid_text.append(f"{etype}: {u[:8]} -> {v[:8]}")
        mid_colors.append(color)
        fig.add_annotation(
            x=x1,
            y=y1,
            ax=x0,
            ay=y0,
            xref="x",
            yref="y",
            axref="x",
            ayref="y",
            showarrow=True,
            arrowhead=2,
            arrowsize=1.2,
            arrowwidth=1.5,
            arrowcolor=color,
            standoff=12,
            startstandoff=12,
        )

    if mid_x:
        fig.add_trace(
            go.Scatter(
                x=mid_x,
                y=mid_y,
                mode="markers",
                marker=dict(size=10, color=mid_colors, opacity=0.01),
                hoverinfo="text",
                text=mid_text,
                name="edges",
                showlegend=False,
            )
        )

    for status, color in STATUS_COLORS.items():
        nodes = [n for n, d in g.nodes(data=True) if d.get("status") == status]
        if not nodes:
            continue
        fig.add_trace(
            go.Scatter(
                x=[pos[n][0] for n in nodes],
                y=[pos[n][1] for n in nodes],
                mode="markers+text",
                text=[g.nodes[n]["label"].split("\n")[0] for n in nodes],
                textposition="top center",
                hovertext=[f"{g.nodes[n]['label']}<br>ctx={g.nodes[n]['ctx']}<br>conf={g.nodes[n]['conf']:.2f}" for n in nodes],
                hoverinfo="text",
                marker=dict(size=18, color=color, line=dict(width=1, color="#111827")),
                name=status,
            )
        )

    fig.update_layout(
        height=520,
        margin=dict(l=10, r=10, t=20, b=10),
        xaxis=dict(showgrid=False, zeroline=False, showticklabels=False),
        yaxis=dict(showgrid=False, zeroline=False, showticklabels=False),
    )
    return fig


def _query_timeline_facts(
    mm: MemoryMesh,
    subject: str,
    context: dict[str, str] | None = None,
    known_at: str | None = None,
    context_mode: str = "applicable",
) -> list[dict[str, Any]]:
    """Resolve subject alias, optionally replay at known_at, and filter by context."""
    subj_clean = (subject or "").strip()
    resolved_entity = EntityResolver(mm.cfg.aliases).resolve(subj_clean).entity_id if subj_clean else None

    if known_at and known_at.strip():
        replayed = replay_store(mm.store, mm.cfg, known_at=known_at.strip(), persist=False)
        facts: list[dict[str, Any]] = []
        for f in replayed["facts"].values():
            if resolved_entity is not None and f.entity_id != resolved_entity:
                continue
            if f.status.value in {"REJECTED", "QUARANTINED"}:
                continue
            facts.append(
                {
                    "fact_id": f.fact_id,
                    "entity_id": f.entity_id,
                    "predicate": f.predicate,
                    "value": f.value,
                    "context": dict(f.context),
                    "valid_from": iso_utc(f.valid_from),
                    "valid_to": iso_utc(f.valid_to) if f.valid_to else None,
                    "status": f.status.value,
                    "confidence": f.confidence,
                }
            )
    else:
        facts = [
            f
            for f in mm.store.list_facts(entity_id=resolved_entity)
            if f["status"] not in {"REJECTED", "QUARANTINED"}
        ]

    if context:
        q_ctx = {k.strip().lower(): str(v).strip() for k, v in context.items() if v is not None}
        matcher = _context_matches_query_filter if context_mode == "filter" else _context_matches_query
        facts = [f for f in facts if matcher(f.get("context") or {}, q_ctx)]

    facts.sort(key=lambda f: (f["valid_from"], f["fact_id"]))
    return facts


def _render_timeline(facts: list[dict[str, Any]], as_of: str | None = None) -> go.Figure:
    """Render bi-temporal timeline with deduplicated legend, zero-width markers, and as_of line."""
    fig_tl = go.Figure()
    now_iso = iso_utc(datetime.now(timezone.utc))
    seen_statuses: set[str] = set()

    for f in facts:
        vf = f["valid_from"]
        vt = f["valid_to"] or now_iso
        is_zero_width = f["valid_to"] is not None and f["valid_from"] == f["valid_to"]
        status = f["status"]
        color = STATUS_COLORS.get(status, "#64748b")
        show_leg = status not in seen_statuses
        seen_statuses.add(status)
        y_label = f"{f['predicate']}={f['value']} {f['context']}"

        if is_zero_width:
            fig_tl.add_trace(
                go.Scatter(
                    x=[vf],
                    y=[y_label],
                    mode="markers",
                    marker=dict(size=12, symbol="diamond", color=color),
                    name=status,
                    legendgroup=status,
                    showlegend=show_leg,
                    hovertext=f"{status} (zero-width, conf={f['confidence']:.2f})",
                )
            )
        else:
            fig_tl.add_trace(
                go.Scatter(
                    x=[vf, vt],
                    y=[y_label, y_label],
                    mode="lines+markers",
                    line=dict(width=10, color=color),
                    marker=dict(size=8, color=color),
                    name=status,
                    legendgroup=status,
                    showlegend=show_leg,
                    hovertext=f"{status} (conf={f['confidence']:.2f})",
                )
            )

    if as_of and as_of.strip():
        as_of_iso = iso_utc(ensure_utc(as_of.strip()))
        fig_tl.add_vline(x=as_of_iso, line_dash="dash", line_color="#3b82f6", annotation_text="as_of")

    fig_tl.update_layout(height=360, showlegend=True)
    return fig_tl


def _compute_agent_stats(mm: MemoryMesh) -> list[dict[str, Any]]:
    """Compute per-agent event, claim, derived fact, and rejected counts."""
    events = mm.store.get_events()
    facts_by_id = {f["fact_id"]: f for f in mm.store.list_facts()}
    stats: dict[str, dict[str, Any]] = {}

    def _ensure(ag: str) -> dict[str, Any]:
        if ag not in stats:
            stats[ag] = {
                "agent_id": ag,
                "events": 0,
                "claims": 0,
                "facts": 0,
                "rejected": 0,
                "quarantined": 0,
            }
        return stats[ag]

    for ag in mm.cfg.agents.get("agents", {}):
        _ensure(ag)

    for ev in events:
        ag = ev.agent_id
        row = _ensure(ag)
        row["events"] += 1
        if ev.kind == EventKind.CLAIM:
            row["claims"] += 1
            fact = facts_by_id.get(ev.event_id)
            if fact is not None:
                row["facts"] += 1
                if fact["status"] == "REJECTED":
                    row["rejected"] += 1
                elif fact["status"] == "QUARANTINED":
                    row["quarantined"] += 1

    return [stats[k] for k in sorted(stats.keys())]


def _flatten_eval_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split evaluation rows into scalar summary rows and flattened per-category rows."""
    summary_rows: list[dict[str, Any]] = []
    category_rows: list[dict[str, Any]] = []
    for row in rows:
        summary = {k: v for k, v in row.items() if k != "by_category"}
        if isinstance(summary.get("accuracy_ci95"), list):
            lo, hi = summary["accuracy_ci95"]
            summary["accuracy_ci95"] = f"[{lo:.4f}, {hi:.4f}]"
        if isinstance(summary.get("stale_ci95"), list):
            lo, hi = summary["stale_ci95"]
            summary["stale_ci95"] = f"[{lo:.4f}, {hi:.4f}]"
        summary_rows.append(summary)

        for cat, info in sorted((row.get("by_category") or {}).items()):
            ci = info.get("ci95", [0.0, 0.0])
            category_rows.append(
                {
                    "system": row["system"],
                    "category": cat,
                    "hits": info["hits"],
                    "total": info["total"],
                    "rate": info["rate"],
                    "ci95_low": ci[0],
                    "ci95_high": ci[1],
                }
            )
    return summary_rows, category_rows


def main() -> None:
    st.set_page_config(page_title="MemoryMesh Explorer", layout="wide")
    st.title("MemoryMesh: Conflict-Aware Long-Term AI Memory")

    ws = None
    try:
        from memorymesh.workspace import find_workspace

        ws = find_workspace()
    except Exception:
        pass
    default_db = os.environ.get("MEMORYMESH_DB") or (str(ws.db_path) if ws is not None else "memorymesh_demo.db")
    db_path = st.sidebar.text_input("SQLite DB Path", value=default_db)
    mm = _get_engine(db_path)

    st.sidebar.subheader("Demo Controls")
    steps = get_demo_steps()
    if st.sidebar.button("Load Full Demo (Scenarios 1-9)"):
        try:
            mm = _reset_engine(db_path, delete_file=True)
            seed_demo(mm, resolve_db_dispute=False)
            st.session_state["demo_step_idx"] = len(steps)
            st.rerun()
        except Exception as exc:
            st.error(f"Failed to load demo: {exc}")

    if st.sidebar.button("Step Next Demo Event"):
        idx = st.session_state.get("demo_step_idx", 0)
        if idx < len(steps):
            try:
                mm.remember(**steps[idx]["kwargs"])
                st.session_state["demo_step_idx"] = idx + 1
                st.rerun()
            except Exception as exc:
                st.error(f"Failed to step demo event: {exc}")

    if st.sidebar.button("Reset Database"):
        try:
            _reset_engine(db_path, delete_file=True)
            st.rerun()
        except Exception as exc:
            st.error(f"Failed to reset database: {exc}")

    tabs = st.tabs([
        "1. Ingest & Decisions",
        "2. Memory Graph",
        "3. Bi-Temporal Timeline",
        "4. Disputes & Review",
        "5. Sources & Agents",
        "6. Eval Results",
        "7. Codebase & Explorer",
        "8. Health & Code Graph",
    ])

    with tabs[0]:
        st.subheader("Submit Claim / Episode")
        with st.form("ingest_form"):
            c1, c2, c3 = st.columns(3)
            subj = c1.text_input("Subject", "Server A")
            pred = c2.text_input("Predicate", "python_version")
            val = c3.text_input("Value", "3.12")
            c4, c5, c6 = st.columns(3)
            src_id = c4.text_input("Source ID", "ci-deploy-bot")
            src_cls = c5.selectbox("Source Class", [s.value for s in SourceClass], index=0)
            ag_id = c6.text_input("Agent ID", "ci-bot@prod")
            c7, c8, c9 = st.columns(3)
            ev_type = c7.selectbox("Event Type", [e.value for e in EventType], index=0)
            ctx_raw = c8.text_input("Context JSON", '{"env": "prod"}')
            vf_raw = c9.text_input("valid_from (ISO UTC)", "2026-11-01T00:00:00Z")
            c10, c11, c12 = st.columns(3)
            vt_raw = c10.text_input("valid_to (Optional ISO UTC)", "")
            role_val = c11.selectbox("Role", [r.value for r in Role], index=0)
            ext_label_val = c12.selectbox("Extraction Label", [el.value for el in ExtractionLabel], index=0)
            c13, c14 = st.columns(2)
            polarity = c13.checkbox("Polarity (True = positive assertion)", value=True)
            vf_explicit = c14.checkbox("valid_from_explicit", value=True)
            quote = st.text_input("Quote", "Server A migrated to Python 3.12 in prod.")
            submitted = st.form_submit_button("Ingest Claim")
            if submitted:
                try:
                    ctx_dict = _parse_json_dict(ctx_raw, "Context JSON")
                    res = mm.remember(
                        subject=subj,
                        predicate=pred,
                        value=val,
                        quote=quote,
                        source_id=src_id,
                        source_class=SourceClass(src_cls),
                        agent_id=ag_id,
                        role=Role(role_val),
                        event_type=EventType(ev_type),
                        extraction_label=ExtractionLabel(ext_label_val),
                        context=ctx_dict,
                        valid_from=vf_raw,
                        valid_from_explicit=vf_explicit,
                        valid_to=vt_raw.strip() or None,
                        polarity=polarity,
                    )
                    st.success(f"Ingested! Status={res['fact_status']} Decision={res['decision']}")
                except Exception as exc:
                    st.error(f"Ingest failed: {exc}")

        st.subheader("Immutable Decision Audit Log")
        st.dataframe(mm.store.list_decisions(), use_container_width=True)

    with tabs[1]:
        st.subheader("Memory Graph (Status-Colored Nodes & Typed Edges)")
        st.plotly_chart(_render_graph(mm), use_container_width=True)
        st.dataframe(mm.store.list_facts(), use_container_width=True)

    with tabs[2]:
        st.subheader("Bi-Temporal Query & Timeline (as_of vs. known_at)")
        q_subj = st.text_input("Timeline Subject", "Server A")
        c_ctx, c_mode = st.columns([3, 1])
        q_ctx = c_ctx.text_input("Query Context JSON", '{"env": "prod"}')
        ctx_mode = c_mode.selectbox("Context Mode", ["applicable", "filter"], index=0)
        c_as, c_kn = st.columns(2)
        as_of_val = c_as.text_input("as_of (World Valid Time)", "2026-06-01T00:00:00Z")
        known_at_val = c_kn.text_input("known_at (Optional System Time)", "")

        parsed_ctx: dict[str, str] = {}
        ctx_valid = True
        try:
            parsed_ctx = _parse_json_dict(q_ctx, "Query Context JSON")
        except Exception as exc:
            ctx_valid = False
            st.error(f"Invalid Query Context JSON: {exc}")

        if st.button("Run Bi-Temporal Recall") and ctx_valid:
            try:
                res = mm.recall(
                    subject=q_subj,
                    context=parsed_ctx,
                    intent="as_of",
                    as_of=as_of_val,
                    known_at=known_at_val.strip() or None,
                    log_recall=False,
                )
                st.json(res)
            except Exception as exc:
                st.error(f"Bi-temporal recall failed: {exc}")

        if ctx_valid:
            try:
                facts = _query_timeline_facts(
                    mm,
                    subject=q_subj,
                    context=parsed_ctx,
                    known_at=known_at_val.strip() or None,
                    context_mode=ctx_mode,
                )
                if facts:
                    fig_tl = _render_timeline(facts, as_of=as_of_val.strip() or None)
                    st.plotly_chart(fig_tl, use_container_width=True)
            except Exception as exc:
                st.error(f"Timeline rendering failed: {exc}")

    with tabs[3]:
        st.subheader("Open Disputes & Review Queue")
        disp_bundle = mm.list_disputes()
        for idx, grp in enumerate(disp_bundle["disputes"]):
            st.warning(f"Dispute on {grp['claims'][0]['entity']}.{grp['claims'][0]['predicate']}")
            st.table(grp["claims"])
            ids = [c["fact_id"] for c in grp["claims"]]
            if len(ids) >= 2:
                winner = st.selectbox("Select winner claim", ids, key=f"sel_{idx}_{ids[0]}")
                if st.button("Resolve Dispute (Admin)", key=f"btn_{idx}_{ids[0]}"):
                    try:
                        losers = [i for i in ids if i != winner]
                        mm.resolve_dispute(winner, losers, "Resolved via Streamlit UI", resolver_agent_id="admin@local")
                        st.rerun()
                    except Exception as exc:
                        st.error(f"Failed to resolve dispute: {exc}")

        st.subheader("Episode Admin Controls (Retract / Forget)")
        ep_events = mm.store.get_events(kinds=[EventKind.EPISODE])
        ep_ids = [ev.event_id for ev in ep_events]
        c_ep1, c_ep2, c_ep3 = st.columns(3)
        selected_ep = c_ep1.selectbox("Episode ID", ep_ids, key="admin_ep_select") if ep_ids else c_ep1.text_input("Episode ID", "", key="admin_ep_input")
        ep_reason = c_ep2.text_input("Reason", "Admin action via UI", key="admin_ep_reason")
        ep_actor = c_ep3.text_input("Admin Agent ID", "admin@local", key="admin_ep_actor")
        b_ret, b_fgt = st.columns(2)
        if b_ret.button("Retract Episode", key="btn_retract_ep"):
            try:
                if not selected_ep:
                    raise ValueError("Episode ID is required")
                mm.retract_episode(selected_ep, reason=ep_reason, retracted_by=ep_actor)
                st.success(f"Retracted episode {selected_ep}")
                st.rerun()
            except Exception as exc:
                st.error(f"Retract failed: {exc}")
        if b_fgt.button("Forget (Tombstone) Episode", key="btn_forget_ep"):
            try:
                if not selected_ep:
                    raise ValueError("Episode ID is required")
                mm.forget_episode(selected_ep, reason=ep_reason, redacted_by=ep_actor)
                st.success(f"Tombstoned episode {selected_ep}")
                st.rerun()
            except Exception as exc:
                st.error(f"Forget failed: {exc}")

        st.subheader("Review Queue")
        st.dataframe(disp_bundle["review_queue"], use_container_width=True)

    with tabs[4]:
        st.subheader("Trust Tiers & Agent Ceilings")
        st.json(mm.cfg.trust)
        st.json(mm.cfg.agents)
        st.subheader("Sources Registry & Failed Sources")
        st.json(mm.cfg.sources)
        st.subheader("Per-Agent Event & Fact Counts")
        st.dataframe(_compute_agent_stats(mm), use_container_width=True)

    with tabs[5]:
        st.subheader("Evaluation Harness (Baselines, Ablations & Wilson 95% CIs)")
        if st.button("Run Evaluation Suite (90 generated + 32 held-out)"):
            try:
                rep = run_full_evaluation(n_generated=90, n_held_out=32)
                gen_sum, gen_cats = _flatten_eval_rows(rep["generated_benchmark"])
                held_sum, held_cats = _flatten_eval_rows(rep["held_out_benchmark"])
                st.write("Generated Benchmark")
                st.dataframe(gen_sum, use_container_width=True)
                st.write("Generated Benchmark (By Category)")
                st.dataframe(gen_cats, use_container_width=True)
                st.write("Held-Out Benchmark")
                st.dataframe(held_sum, use_container_width=True)
                st.write("Held-Out Benchmark (By Category)")
                st.dataframe(held_cats, use_container_width=True)
                st.write("Tau Sensitivity Sweep")
                st.dataframe(rep["tau_sensitivity"], use_container_width=True)
            except Exception as exc:
                st.error(f"Evaluation failed: {exc}")

        if st.button("Evaluate Extractor"):
            try:
                ext_res = evaluate_extractor()
                st.json(ext_res)
            except Exception as exc:
                st.error(f"Extractor evaluation failed: {exc}")

    with tabs[6]:
        st.subheader("Unified Codebase Intelligence & Interactive Graph Explorer")
        c_idx1, c_idx2, c_idx3 = st.columns([3, 1, 1])
        repo_path_in = c_idx1.text_input("Repository Path", value=".", key="cb_repo_path")
        idx_include_docs = c_idx2.checkbox("Include Docs/Config", value=True, key="cb_inc_docs")
        idx_git_hist = c_idx3.number_input("Git History Commits", min_value=0, max_value=100, value=0, key="cb_git_hist")

        b_init, b_upd = st.columns(2)
        if b_init.button("Initialize Codebase Index", key="btn_cb_init"):
            try:
                rep = mm.init_codebase(
                    repo_path_in,
                    include_docs=idx_include_docs,
                    git_history=int(idx_git_hist),
                )
                st.success(
                    f"Indexed! added={rep['files_added']} modified={rep['files_modified']} "
                    f"claims={rep['claims_emitted']} entities={rep['entities_registered']}"
                )
                st.json(rep)
            except Exception as exc:
                st.error(f"Codebase init failed: {exc}")
        if b_upd.button("Incremental Update", key="btn_cb_update"):
            try:
                rep = mm.update_codebase(repo_path_in, include_docs=idx_include_docs)
                st.success(
                    f"Updated! added={rep['files_added']} modified={rep['files_modified']} "
                    f"deleted={rep['files_deleted']} claims={rep['claims_emitted']} retractions={rep['retractions_emitted']}"
                )
                st.json(rep)
            except Exception as exc:
                st.error(f"Codebase update failed: {exc}")

        f_c1, f_c2, f_c3 = st.columns([2, 2, 1])
        viz_layer = f_c1.selectbox("Layer", ["all", "code", "doc", "config", "chat", "external"], index=0, key="cb_viz_layer")
        viz_as_of = f_c2.text_input("as_of Timestamp (Optional ISO UTC)", "", key="cb_viz_as_of")
        viz_hist = f_c3.checkbox("Include Historical", value=True, key="cb_viz_hist")

        insights = mm.analyze_graph(
            as_of=viz_as_of.strip() or None,
            layer=viz_layer,
            include_historical=viz_hist,
        )
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Indexed Files", len(mm.store.list_code_manifest(include_deleted=False)))
        m2.metric("Graph Nodes", insights["summary"]["total_nodes"])
        m3.metric("Communities", insights["summary"]["communities"])
        m4.metric("Disputed Nodes", insights["summary"]["disputed_nodes"])
        m5.metric("Cascade Alerts", insights["summary"]["cascade_alert_nodes"])

        html_doc = mm.export_graph(
            fmt="html",
            as_of=viz_as_of.strip() or None,
            include_historical=viz_hist,
            layer=viz_layer,
        )
        st.download_button(
            "Download Interactive HTML Graph",
            data=html_doc,
            file_name="memorymesh_knowledge_graph.html",
            mime="text/html",
        )
        components.html(html_doc, height=700, scrolling=True)

        c_left, c_right = st.columns(2)
        with c_left:
            st.markdown("**God Nodes (Architectural Hubs)**")
            st.dataframe(insights.get("god_nodes", []), use_container_width=True)
        with c_right:
            st.markdown("**Cross-Community / Code↔Chat Bridges**")
            st.dataframe(insights.get("bridges", []), use_container_width=True)

    with tabs[7]:
        st.subheader("Memory Health & Python Code Graph")
        from memorymesh.codegraph.store import CodeGraphStore
        from memorymesh.registry import ProjectRegistry
        from memorymesh.workspace import DEFAULT_IGNORE, find_workspace, load_project

        ws_panel = find_workspace()
        if ws_panel is None:
            st.info("No workspace detected from the current directory. Run `memorymesh workspace init` first.")
        else:
            reg = ProjectRegistry(db_path)
            projects = reg.list_projects()
            if not projects:
                st.info("No projects registered in this workspace.")
            else:
                sel_pid = st.selectbox("Project", [p.project_id for p in projects], key="health_pid")
                entry = reg.get(sel_pid)
                proj_dir = (ws_panel.root / entry.rel_path).resolve()
                proj_cfg = load_project(proj_dir, ws_panel.root)
                ignore = proj_cfg.ignore if proj_cfg is not None else DEFAULT_IGNORE

                col_h1, col_h2 = st.columns(2)
                if col_h1.button("Run Verify (Drift + Injection Check)"):
                    from memorymesh.scan.verify import verify_project

                    rep = verify_project(
                        proj_dir,
                        sel_pid,
                        mm,
                        ignore=ignore,
                        last_commit=entry.last_commit,
                    )
                    st.metric("Drifted / Stale Facts", len(rep.drifts))
                    st.metric("Injection Warnings", len(rep.injections))
                    st.metric("Open Disputes", rep.open_disputes)
                    if rep.unmapped_predicates:
                        st.warning(f"Unmapped predicates: {', '.join(rep.unmapped_predicates)}")
                    if rep.drifts:
                        st.dataframe([d.__dict__ for d in rep.drifts], use_container_width=True)
                    if rep.injections:
                        st.error("Prompt-injection patterns detected in docs:")
                        st.dataframe([i.__dict__ for i in rep.injections], use_container_width=True)

                if col_h2.button("Rebuild Python Code Graph"):
                    cg = CodeGraphStore(db_path)
                    stats = cg.build_project(sel_pid, proj_dir, ignore=ignore)
                    stats["linked_claims"] = cg.link_claims(sel_pid, mm.store.list_facts())
                    st.success(f"Code graph rebuilt: {stats}")

                cg = CodeGraphStore(db_path)
                target_file = st.text_input("Impact Analysis Target (relative .py path)", "")
                if target_file.strip():
                    facts_by_id = {f["fact_id"]: f for f in mm.store.list_facts()}
                    imp = cg.impact(sel_pid, target_file.strip(), facts_by_id=facts_by_id)
                    st.json({
                        "direct_importers": list(imp.direct_importers),
                        "transitive_importers": list(imp.transitive_importers),
                        "related_tests": list(imp.related_tests),
                        "linked_facts_count": len(imp.linked_facts),
                    })


if __name__ == "__main__":
    main()
