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
          <div style={{ fontSize: 11, fontWeight: 500, color: "var(--text-muted)" }}>
            Provenance inspector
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
                      [{idx + 1}] {String(f.predicate || "").replace(/^unmapped:/i, "")}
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
            {(() => {
              const ans = state.answer as Record<string, unknown> | undefined;
              const llmAnswer = typeof ans?.llm_answer === "string" ? ans.llm_answer : "";
              const rewrite = ans?.rewrite as { rewritten?: boolean; original_query?: string; rewritten_query?: string } | undefined;
              const graphPaths = (ans?.graph_paths as Array<{
                hops: number;
                direction: string;
                answer_value: string;
                summary: string;
                path: Array<{ from: string; predicate: string; value: string; quote?: string }>;
              }> | undefined) ?? [];
              const semConflicts = (ans?.semantic_contradictions as Array<{
                entity_id: string;
                kind: string;
                reason: string;
                fact_a: { predicate: string; value: string; quote?: string };
                fact_b: { predicate: string; value: string; quote?: string };
              }> | undefined) ?? [];
              const evoTimeline = (ans?.evolution_timeline as Array<{
                entity: string;
                predicate: string;
                value: string;
                status: string;
                status_reason?: string;
                valid_from?: string;
                valid_to?: string | null;
              }> | undefined) ?? [];
              return (
                <>
                  {llmAnswer && (
                    <div
                      className="bracket-card corner-marks"
                      style={{
                        padding: 12,
                        borderRadius: "var(--radius-sm)",
                        background: "#f4fafe",
                        borderColor: "rgba(0, 126, 167, 0.35)",
                      }}
                    >
                      <div className="mono" style={{ fontSize: 10.5, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 6 }}>
                        AI SYNTHESIS (GROUNDED IN MEMORYMESH)
                      </div>
                      <div style={{ fontSize: 13, lineHeight: 1.55, color: "var(--ink-black)", whiteSpace: "pre-wrap" }}>
                        {llmAnswer}
                      </div>
                    </div>
                  )}
                  {evoTimeline.length > 0 && (
                    <div className="bracket-card corner-marks" style={{ padding: 12, borderRadius: "var(--radius-sm)" }}>
                      <div className="mono" style={{ fontSize: 11, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 8 }}>
                        EVOLUTION TIMELINE ({evoTimeline.length})
                      </div>
                      <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                        {evoTimeline.slice(0, 12).map((ev, ei) => (
                          <div key={ei} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, fontSize: 12 }}>
                            <div style={{ minWidth: 0 }}>
                              <span className={`pill-badge pill-${ev.status}`} style={{ marginRight: 6 }}>{ev.status}</span>
                              <span className="mono" style={{ color: "var(--cerulean)" }}>{ev.predicate}</span>
                              {" = "}
                              <strong>{ev.value}</strong>
                            </div>
                            <span className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", flexShrink: 0 }}>
                              {String(ev.valid_from || "").slice(0, 10)}
                              {ev.valid_to ? ` → ${String(ev.valid_to).slice(0, 10)}` : ""}
                            </span>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                  {rewrite?.rewritten && (
                    <div
                      className="bracket-card"
                      style={{
                        padding: 10,
                        borderRadius: "var(--radius-sm)",
                        background: "#f0f9ff",
                        borderColor: "rgba(0, 126, 167, 0.35)",
                      }}
                    >
                      <div className="mono" style={{ fontSize: 10.5, fontWeight: 700, color: "var(--cerulean)", marginBottom: 4 }}>
                        CONTEXT-AWARE QUERY REWRITE
                      </div>
                      <div style={{ fontSize: 12.5, color: "var(--ink-black)" }}>
                        <span style={{ opacity: 0.7 }}>{rewrite.original_query}</span>
                        {" → "}
                        <strong>{rewrite.rewritten_query}</strong>
                      </div>
                    </div>
                  )}

                  {graphPaths.length > 0 && (
                    <div className="bracket-card corner-marks" style={{ padding: 12, borderRadius: "var(--radius-sm)" }}>
                      <div className="mono" style={{ fontSize: 11, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 8 }}>
                        MULTI-HOP GRAPH PATHS ({graphPaths.length})
                      </div>
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        {graphPaths.slice(0, 5).map((gp, gi) => (
                          <div
                            key={gi}
                            style={{
                              padding: 9,
                              borderRadius: 6,
                              background: "var(--bg-subtle)",
                              border: "1px solid var(--border-subtle)",
                            }}
                          >
                            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6, marginBottom: 4 }}>
                              <span className="pill-badge pill-ACTIVE">{gp.hops}-HOP ({gp.direction})</span>
                              <strong style={{ fontSize: 13, color: "var(--deep-space-blue)" }}>{gp.answer_value}</strong>
                            </div>
                            <div className="mono" style={{ fontSize: 11.5, color: "var(--ink-black)", lineHeight: 1.5, wordBreak: "break-word" }}>
                              {gp.summary}
                            </div>
                            {gp.path.some((h) => h.quote) && (
                              <div style={{ marginTop: 6, display: "flex", flexDirection: "column", gap: 4 }}>
                                {gp.path.map((hop, hi) =>
                                  hop.quote ? (
                                    <div key={hi} className="quote-box" style={{ fontSize: 11, padding: "4px 8px" }}>
                                      <span className="mono" style={{ opacity: 0.7 }}>Hop {hi + 1}:</span> {hop.quote}
                                    </div>
                                  ) : null
                                )}
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    </div>
                  )}

                  {semConflicts.length > 0 && (
                    <div
                      className="bracket-card"
                      style={{
                        padding: 12,
                        borderRadius: "var(--radius-sm)",
                        background: "#fffbeb",
                        borderColor: "rgba(180, 83, 9, 0.35)",
                      }}
                    >
                      <div className="mono" style={{ fontSize: 11, fontWeight: 700, color: "#92400e", marginBottom: 6 }}>
                        CROSS-PREDICATE SEMANTIC CONTRADICTIONS ({semConflicts.length})
                      </div>
                      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                        {semConflicts.map((sc, si) => (
                          <div key={si} style={{ fontSize: 12.5 }}>
                            <div style={{ display: "flex", justifyContent: "space-between", gap: 6, marginBottom: 3 }}>
                              <strong className="mono" style={{ fontSize: 11.5 }}>{sc.entity_id}</strong>
                              <span className="pill-badge pill-DISPUTED">{sc.kind}</span>
                            </div>
                            <div style={{ fontSize: 12, color: "#78350f", marginBottom: 4 }}>{sc.reason}</div>
                            <div className="mono" style={{ fontSize: 11, color: "var(--ink-black)" }}>
                              • {String(sc.fact_a.predicate || "").replace(/^unmapped:/i, "")} = <strong>{sc.fact_a.value}</strong>
                              <br />• {String(sc.fact_b.predicate || "").replace(/^unmapped:/i, "")} = <strong>{sc.fact_b.value}</strong>
                            </div>
                          </div>
                        ))}
                      </div>
                    </div>
                  )}
                </>
              );
            })()}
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
                      <span className="mono" style={{ color: "var(--cerulean)" }}>{String(h.predicate || "").replace(/^unmapped:/i, "")}:</span>{" "}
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
