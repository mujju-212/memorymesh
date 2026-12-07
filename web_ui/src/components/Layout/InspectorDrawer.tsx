import { ExternalLink, Maximize2, Minimize2, Trash2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { FactRecord, GraphNode } from "../../types/memory";
import type { QueryKind } from "./QueryBar";

export type DrawerState =
  | { kind: "closed" }
  | { kind: "node"; node: GraphNode }
  | {
      kind: "query";
      query: string;
      queryKind: QueryKind;
      hits: FactRecord[];
      answer?: Record<string, unknown>;
      contextText?: string;
      contextMeta?: { tokens: number; budget: number };
    }
  | { kind: "fact"; factId: string };

interface InspectorDrawerProps {
  state: DrawerState;
  editMode: boolean;
  onClose: () => void;
  onFocusNode: (nodeId: string) => void;
  onMutated: () => void;
}

export function InspectorDrawer({
  state,
  editMode,
  onClose,
  onFocusNode,
  onMutated,
}: InspectorDrawerProps) {
  const [wide, setWide] = useState(false);
  const [explainData, setExplainData] = useState<Record<string, unknown> | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && state.kind !== "closed") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [state.kind, onClose]);

  useEffect(() => {
    setErr(null);
    setExplainData(null);
    if (state.kind === "fact") {
      api.explain(state.factId).then(setExplainData).catch((e) => setErr(String(e)));
    }
  }, [state]);

  if (state.kind === "closed") return null;

  const inspectFact = async (factId: string) => {
    setErr(null);
    try {
      const data = await api.explain(factId);
      setExplainData(data);
    } catch (e) {
      setErr(String(e));
    }
  };

  const retractEpisode = async (epId: string) => {
    if (!editMode) return;
    setBusy(true);
    setErr(null);
    try {
      await api.retract(epId, "Retracted from MemoryMesh Inspector");
      onMutated();
      onClose();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const title =
    state.kind === "node"
      ? state.node.label
      : state.kind === "query"
      ? `${state.queryKind.toUpperCase()} · ${state.query}`
      : "Fact Provenance";

  return (
    <aside className="drawer" data-wide={wide} role="dialog" aria-label="Provenance Inspector">
      <div className="drawer-header">
        <div style={{ minWidth: 0 }}>
          <div className="mono" style={{ fontSize: 10, opacity: 0.78 }}>
            PROVENANCE INSPECTOR
          </div>
          <div
            style={{
              fontWeight: 600,
              fontSize: 14,
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
            }}
          >
            {title}
          </div>
        </div>
        <div style={{ display: "inline-flex", gap: 6 }}>
          <button
            type="button"
            className="btn"
            style={{ padding: "4px 7px" }}
            onClick={() => setWide((v) => !v)}
            aria-label={wide ? "Shrink drawer" : "Expand drawer"}
          >
            {wide ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
          </button>
          <button
            type="button"
            className="btn"
            style={{ padding: "4px 7px" }}
            onClick={onClose}
            aria-label="Close inspector"
          >
            <X size={13} />
          </button>
        </div>
      </div>

      <div className="drawer-body">
        {err && <div className="pill-badge pill-REJECTED">{err}</div>}

        {state.kind === "node" && (
          <>
            <div className="bracket-card corner-marks" style={{ padding: 12, borderRadius: "var(--radius-sm)" }}>
              <div className="mono" style={{ fontSize: 12, wordBreak: "break-all", color: "var(--deep-space-blue)" }}>
                {state.node.id}
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
                <span className="pill-badge pill-neutral">{state.node.graph_kind}</span>
                <span className="pill-badge pill-neutral">layer: {state.node.layer}</span>
                <span className="pill-badge pill-neutral">cluster: {state.node.cluster}</span>
                <span className="pill-badge pill-ACTIVE">deg {state.node.degree}</span>
              </div>
              {state.node.summary && <p style={{ margin: "8px 0 0", fontSize: 13 }}>{state.node.summary}</p>}
            </div>

            <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
              STORED CLAIMS ({state.node.facts.length})
            </div>
            {state.node.facts.length === 0 ? (
              <div className="bracket-card" style={{ padding: 12, color: "var(--text-muted)" }}>
                No facts linked directly to this node yet.
              </div>
            ) : (
              state.node.facts.map((f, idx) => (
                <div key={f.fact_id} className="bracket-card" style={{ padding: 12, borderRadius: "var(--radius-sm)" }}>
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
                    <span className="mono" style={{ fontWeight: 600, color: "var(--deep-space-blue)" }}>
                      [{idx + 1}] {f.predicate}
                    </span>
                    <span className={`pill-badge pill-${f.status}`}>{f.status}</span>
                  </div>
                  <div style={{ fontSize: 14, fontWeight: 600, margin: "6px 0" }}>{f.value}</div>
                  {f.quote && <div className="quote-box">{f.quote}</div>}
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 8 }}>
                    <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                      conf={Number(f.confidence || 0).toFixed(2)} · {String(f.valid_from).slice(0, 10)}
                    </span>
                    <button type="button" className="btn" onClick={() => inspectFact(f.fact_id)}>
                      Explain audit
                    </button>
                  </div>
                </div>
              ))
            )}
          </>
        )}

        {state.kind === "query" && (
          <>
            {state.contextText !== undefined && (
              <div className="bracket-card corner-marks" style={{ padding: 12 }}>
                <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 6 }}>
                  BUDGETED CONTEXT ({state.contextMeta?.tokens ?? 0} / {state.contextMeta?.budget ?? 1500} tokens)
                </div>
                <pre className="quote-box" style={{ whiteSpace: "pre-wrap", margin: 0 }}>
                  {state.contextText}
                </pre>
              </div>
            )}

            <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
              MATCHED BELIEFS & CITATIONS ({state.hits.length})
            </div>
            {state.hits.length === 0 ? (
              <div className="bracket-card" style={{ padding: 14, color: "var(--text-muted)" }}>
                No matching active beliefs found for this query.
              </div>
            ) : (
              state.hits.map((h, i) => {
                const subj = String(h.entity_id || h.entity || "");
                const cite = h.citation ?? i + 1;
                return (
                  <div key={h.fact_id || i} className="bracket-card" style={{ padding: 12, borderRadius: "var(--radius-sm)" }}>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                      <div style={{ display: "inline-flex", alignItems: "center", gap: 6, minWidth: 0 }}>
                        <span className="citation-chip">[{cite}]</span>
                        <span className="mono" style={{ fontSize: 12, fontWeight: 600, overflow: "hidden", textOverflow: "ellipsis" }}>
                          {subj}
                        </span>
                      </div>
                      <span className={`pill-badge pill-${h.source_class || h.status || "neutral"}`}>
                        {h.source_class || h.status}
                      </span>
                    </div>
                    <div style={{ margin: "6px 0", fontSize: 13 }}>
                      <span className="mono" style={{ color: "var(--cerulean)" }}>{h.predicate}:</span>{" "}
                      <strong>{h.value}</strong>
                    </div>
                    {h.quote && <div className="quote-box">{h.quote}</div>}
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 8 }}>
                      <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                        {h.rrf_score !== undefined ? `rrf ${h.rrf_score}` : `conf ${Number(h.confidence || 0).toFixed(2)}`}
                      </span>
                      <div style={{ display: "inline-flex", gap: 6 }}>
                        {subj && (
                          <button type="button" className="btn" onClick={() => onFocusNode(subj)}>
                            <ExternalLink size={12} /> Focus node
                          </button>
                        )}
                        {h.fact_id && (
                          <button type="button" className="btn" onClick={() => inspectFact(h.fact_id)}>
                            Provenance
                          </button>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })
            )}
          </>
        )}

        {explainData && (
          <div className="bracket-card corner-marks" style={{ padding: 12, borderRadius: "var(--radius-sm)" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 8 }}>
              <span className="mono" style={{ fontSize: 12, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                AUDIT TRAIL & EPISODE LINEAGE
              </span>
              {editMode && Boolean((explainData.fact as Record<string, unknown> | undefined)?.episode_id) && (
                <button
                  type="button"
                  className="btn"
                  disabled={busy}
                  onClick={() => retractEpisode(String((explainData.fact as Record<string, unknown>).episode_id))}
                >
                  <Trash2 size={12} /> Retract Episode
                </button>
              )}
            </div>
            <pre className="quote-box" style={{ whiteSpace: "pre-wrap", margin: 0, maxHeight: 280, overflowY: "auto" }}>
              {JSON.stringify(explainData, null, 2)}
            </pre>
          </div>
        )}
      </div>
    </aside>
  );
}
