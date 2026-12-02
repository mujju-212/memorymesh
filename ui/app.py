"""Streamlit visual explorer for MemoryMesh (PRD §14.1)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone

import networkx as nx
import plotly.graph_objects as go
import streamlit as st

from memorymesh.core.engine import MemoryMesh
from memorymesh.core.events import EventType, Role, SourceClass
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


def _get_engine(db_path: str) -> MemoryMesh:
    if "mm_db_path" not in st.session_state or st.session_state["mm_db_path"] != db_path:
        st.session_state["mm_db_path"] = db_path
        st.session_state["demo_step_idx"] = 0
    return MemoryMesh(db_path=db_path)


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
    for u, v, data in g.edges(data=True):
        x0, y0 = pos[u]
        x1, y1 = pos[v]
        etype = data.get("type", "")
        fig.add_trace(
            go.Scatter(
                x=[x0, x1, None],
                y=[y0, y1, None],
                mode="lines",
                line=dict(
                    width=2,
                    color=edge_colors.get(etype, "#64748b"),
                    dash="dash" if etype == "DEPENDS_ON" else "solid",
                ),
                hoverinfo="text",
                text=etype,
                name=etype,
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


def main() -> None:
    st.set_page_config(page_title="MemoryMesh Explorer", layout="wide")
    st.title("MemoryMesh: Conflict-Aware Long-Term AI Memory")

    db_path = st.sidebar.text_input("SQLite DB Path", value=os.environ.get("MEMORYMESH_DB", "memorymesh_demo.db"))
    mm = _get_engine(db_path)

    st.sidebar.subheader("Demo Controls")
    steps = get_demo_steps()
    if st.sidebar.button("Load Full Demo (Scenarios 1-9)"):
        if os.path.exists(db_path):
            mm.close()
            os.remove(db_path)
            mm = _get_engine(db_path)
        seed_demo(mm, resolve_db_dispute=False)
        st.session_state["demo_step_idx"] = len(steps)
        st.rerun()

    if st.sidebar.button("Step Next Demo Event"):
        idx = st.session_state.get("demo_step_idx", 0)
        if idx < len(steps):
            mm.remember(**steps[idx]["kwargs"])
            st.session_state["demo_step_idx"] = idx + 1
            st.rerun()

    if st.sidebar.button("Reset Database"):
        mm.close()
        if os.path.exists(db_path):
            os.remove(db_path)
        st.session_state["demo_step_idx"] = 0
        st.rerun()

    tabs = st.tabs([
        "1. Ingest & Decisions",
        "2. Memory Graph",
        "3. Bi-Temporal Timeline",
        "4. Disputes & Review",
        "5. Sources & Agents",
        "6. Eval Results",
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
            quote = st.text_input("Quote", "Server A migrated to Python 3.12 in prod.")
            submitted = st.form_submit_button("Ingest Claim")
            if submitted:
                res = mm.remember(
                    subject=subj, predicate=pred, value=val, quote=quote,
                    source_id=src_id, source_class=SourceClass(src_cls), agent_id=ag_id,
                    event_type=EventType(ev_type), context=json.loads(ctx_raw or "{}"),
                    valid_from=vf_raw,
                )
                st.success(f"Ingested! Status={res['fact_status']} Decision={res['decision']}")

        st.subheader("Immutable Decision Audit Log")
        st.dataframe(mm.store.list_decisions(), use_container_width=True)

    with tabs[1]:
        st.subheader("Memory Graph (Status-Colored Nodes & Typed Edges)")
        st.plotly_chart(_render_graph(mm), use_container_width=True)
        st.dataframe(mm.store.list_facts(), use_container_width=True)

    with tabs[2]:
        st.subheader("Bi-Temporal Query & Timeline (as_of vs. known_at)")
        q_subj = st.text_input("Timeline Subject", "Server A")
        q_ctx = st.text_input("Query Context JSON", '{"env": "prod"}')
        c_as, c_kn = st.columns(2)
        as_of_val = c_as.text_input("as_of (World Valid Time)", "2026-06-01T00:00:00Z")
        known_at_val = c_kn.text_input("known_at (Optional System Time)", "")
        if st.button("Run Bi-Temporal Recall"):
            res = mm.recall(
                subject=q_subj,
                context=json.loads(q_ctx or "{}"),
                intent="as_of",
                as_of=as_of_val,
                known_at=known_at_val or None,
                log_recall=False,
            )
            st.json(res)

        facts = [f for f in mm.store.list_facts(entity_id=q_subj) if f["status"] not in {"REJECTED", "QUARANTINED"}]
        if facts:
            fig_tl = go.Figure()
            now_iso = datetime.now(timezone.utc).isoformat()
            for f in facts:
                end_t = f["valid_to"] or now_iso
                fig_tl.add_trace(
                    go.Scatter(
                        x=[f["valid_from"], end_t],
                        y=[f"{f['predicate']}={f['value']} {f['context']}", f"{f['predicate']}={f['value']} {f['context']}"],
                        mode="lines+markers",
                        line=dict(width=10, color=STATUS_COLORS.get(f["status"], "#64748b")),
                        name=f["status"],
                        hovertext=f"{f['status']} (conf={f['confidence']:.2f})",
                    )
                )
            fig_tl.update_layout(height=360, showlegend=True)
            st.plotly_chart(fig_tl, use_container_width=True)

    with tabs[3]:
        st.subheader("Open Disputes & Review Queue")
        disp_bundle = mm.list_disputes()
        for grp in disp_bundle["disputes"]:
            st.warning(f"Dispute on {grp['claims'][0]['entity']}.{grp['claims'][0]['predicate']}")
            st.table(grp["claims"])
            ids = [c["fact_id"] for c in grp["claims"]]
            if len(ids) >= 2:
                winner = st.selectbox("Select winner claim", ids, key=f"sel_{ids[0]}")
                if st.button("Resolve Dispute (Admin)", key=f"btn_{ids[0]}"):
                    losers = [i for i in ids if i != winner]
                    mm.resolve_dispute(winner, losers, "Resolved via Streamlit UI", resolver_agent_id="admin@local")
                    st.rerun()
        st.subheader("Review Queue")
        st.dataframe(disp_bundle["review_queue"], use_container_width=True)

    with tabs[4]:
        st.subheader("Trust Tiers & Agent Ceilings")
        st.json(mm.cfg.trust)
        st.json(mm.cfg.agents)

    with tabs[5]:
        st.subheader("Evaluation Harness (Baselines, Ablations & Wilson 95% CIs)")
        if st.button("Run Evaluation Suite (90 generated + 32 held-out)"):
            rep = run_full_evaluation(n_generated=90, n_held_out=32)
            st.write("Generated Benchmark")
            st.dataframe(rep["generated_benchmark"], use_container_width=True)
            st.write("Held-Out Benchmark")
            st.dataframe(rep["held_out_benchmark"], use_container_width=True)
            st.write("Tau Sensitivity Sweep")
            st.dataframe(rep["tau_sensitivity"], use_container_width=True)

    mm.close()


if __name__ == "__main__":
    main()
