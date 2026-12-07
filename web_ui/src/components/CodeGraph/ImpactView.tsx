import { ChevronDown, RefreshCw, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { GraphNode, ImpactResponse } from "../../types/memory";

interface ImpactViewProps {
  project: string | null;
  editMode: boolean;
  onExplainFact: (factId: string) => void;
  onRebuilt: () => void;
}

export function ImpactView({ project, editMode, onExplainFact, onRebuilt }: ImpactViewProps) {
  const [pyFiles, setPyFiles] = useState<GraphNode[]>([]);
  const [selectedFile, setSelectedFile] = useState("");
  const [fileQuery, setFileQuery] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [highlightIdx, setHighlightIdx] = useState(0);
  const [impact, setImpact] = useState<ImpactResponse | null>(null);
  const [rebuilding, setRebuilding] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const pickerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api
      .graph({ kind: "code", project, includeSymbols: false })
      .then((res) => {
        setPyFiles(res.nodes);
        if (res.nodes.length > 0) {
          const paths = new Set(res.nodes.map((n) => n.path || n.label));
          if (!selectedFile || !paths.has(selectedFile)) {
            const preferred =
              res.nodes.find((n) => n.path?.includes("engine.py")) ||
              res.nodes.find((n) => n.degree > 0 && (n.path || "").endsWith(".py")) ||
              res.nodes[0];
            setSelectedFile(preferred.path || preferred.label);
          }
        }
      })
      .catch((e) => setErr(String(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project]);

  useEffect(() => {
    const onDocClick = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) {
        setPickerOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, []);

  const filteredFiles = useMemo(() => {
    const q = fileQuery.trim().toLowerCase();
    const list = pyFiles.map((n) => ({
      node: n,
      path: n.path || n.label,
      base: (n.path || n.label).split("/").pop()?.toLowerCase() || "",
    }));
    const matched = q
      ? list.filter((x) => x.path.toLowerCase().includes(q))
      : list;
    matched.sort((a, b) => {
      if (q) {
        const aExact = a.base === q ? 0 : a.base.includes(q) ? 1 : 2;
        const bExact = b.base === q ? 0 : b.base.includes(q) ? 1 : 2;
        if (aExact !== bExact) return aExact - bExact;
      }
      if (b.node.degree !== a.node.degree) return b.node.degree - a.node.degree;
      return a.path.localeCompare(b.path);
    });
    return matched;
  }, [pyFiles, fileQuery]);

  const visibleMatches = filteredFiles.slice(0, 100);

  useEffect(() => {
    setHighlightIdx(0);
  }, [fileQuery, pickerOpen]);

  useEffect(() => {
    if (!selectedFile) return;
    setErr(null);
    api
      .impact(selectedFile, project)
      .then(setImpact)
      .catch((e) => setErr(String(e)));
  }, [selectedFile, project]);

  const selectPath = (path: string) => {
    setSelectedFile(path);
    setFileQuery("");
    setPickerOpen(false);
  };

  const rebuild = async () => {
    setRebuilding(true);
    setErr(null);
    try {
      await api.rebuildCodegraph(project);
      onRebuilt();
      const res = await api.graph({ kind: "code", project, includeSymbols: false });
      setPyFiles(res.nodes);
      if (selectedFile) {
        setImpact(await api.impact(selectedFile, project));
      }
    } catch (e) {
      setErr(String(e));
    } finally {
      setRebuilding(false);
    }
  };

  return (
    <div className="stage-scroll blueprint-grid">
      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 16 }}>
        <div>
          <h1 style={{ margin: 0, fontSize: 20, letterSpacing: "-0.02em" }}>Polyglot Code Graph &amp; Blast Radius</h1>
          <p style={{ margin: "2px 0 0", fontSize: 13, color: "var(--text-secondary)" }}>
            Inspect direct &amp; transitive reverse importers, related tests, polyglot symbols (Python, JS/TS, Go, Rust, Java, C/C++, SQL, MD/PDF), and linked MemoryMesh facts.
          </p>
        </div>
        <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
          <div ref={pickerRef} style={{ position: "relative", minWidth: 320, maxWidth: "100%" }}>
            <div style={{ position: "relative", display: "flex", alignItems: "center" }}>
              <Search size={13} style={{ position: "absolute", left: 10, color: "var(--cerulean)", pointerEvents: "none" }} />
              <input
                type="text"
                role="combobox"
                aria-label="Target source file"
                aria-expanded={pickerOpen}
                aria-controls="impact-file-listbox"
                className="input-ctl mono"
                value={pickerOpen ? fileQuery : selectedFile}
                placeholder={`Filter ${pyFiles.length} source files…`}
                onFocus={() => {
                  setPickerOpen(true);
                  setFileQuery("");
                }}
                onChange={(e) => {
                  setFileQuery(e.target.value);
                  if (!pickerOpen) setPickerOpen(true);
                }}
                onKeyDown={(e) => {
                  if (e.key === "ArrowDown") {
                    e.preventDefault();
                    setPickerOpen(true);
                    setHighlightIdx((i) => Math.min(visibleMatches.length - 1, i + 1));
                  } else if (e.key === "ArrowUp") {
                    e.preventDefault();
                    setHighlightIdx((i) => Math.max(0, i - 1));
                  } else if (e.key === "Enter" && pickerOpen && visibleMatches[highlightIdx]) {
                    e.preventDefault();
                    selectPath(visibleMatches[highlightIdx].path);
                  } else if (e.key === "Escape") {
                    setPickerOpen(false);
                    setFileQuery("");
                  }
                }}
                style={{ width: "100%", paddingLeft: 30, paddingRight: 52, fontSize: 12 }}
              />
              {pickerOpen && fileQuery ? (
                <button
                  type="button"
                  aria-label="Clear file filter"
                  onClick={() => setFileQuery("")}
                  style={{
                    position: "absolute",
                    right: 26,
                    background: "none",
                    border: "none",
                    cursor: "pointer",
                    color: "var(--text-muted)",
                    display: "inline-flex",
                    padding: 2,
                  }}
                >
                  <X size={13} />
                </button>
              ) : null}
              <button
                type="button"
                aria-label="Toggle file list"
                onClick={() => setPickerOpen((v) => !v)}
                style={{
                  position: "absolute",
                  right: 6,
                  background: "none",
                  border: "none",
                  cursor: "pointer",
                  color: "var(--text-muted)",
                  display: "inline-flex",
                  padding: 2,
                }}
              >
                <ChevronDown size={14} />
              </button>
            </div>

            {pickerOpen && (
              <div
                id="impact-file-listbox"
                role="listbox"
                style={{
                  position: "absolute",
                  top: "calc(100% + 4px)",
                  left: 0,
                  right: 0,
                  maxHeight: 320,
                  overflowY: "auto",
                  background: "var(--white)",
                  border: "1px solid var(--cerulean)",
                  borderRadius: "var(--radius-md)",
                  boxShadow: "var(--shadow-float)",
                  zIndex: 40,
                }}
              >
                <div
                  className="mono"
                  style={{
                    padding: "5px 10px",
                    fontSize: 10.5,
                    color: "var(--text-muted)",
                    background: "var(--bg-subtle)",
                    borderBottom: "1px solid var(--border-solid)",
                    position: "sticky",
                    top: 0,
                  }}
                >
                  {filteredFiles.length} of {pyFiles.length} files
                  {filteredFiles.length > visibleMatches.length ? ` (showing top ${visibleMatches.length} — type to narrow)` : ""}
                </div>
                {visibleMatches.length === 0 ? (
                  <div style={{ padding: "10px 12px", fontSize: 12, color: "var(--text-muted)" }}>
                    No source files match &ldquo;{fileQuery}&rdquo;
                  </div>
                ) : (
                  visibleMatches.map((item, idx) => {
                    const isSel = item.path === selectedFile;
                    const isHi = idx === highlightIdx;
                    return (
                      <button
                        key={item.node.id}
                        type="button"
                        role="option"
                        aria-selected={isSel}
                        onMouseDown={(e) => {
                          e.preventDefault();
                          selectPath(item.path);
                        }}
                        style={{
                          width: "100%",
                          textAlign: "left",
                          padding: "6px 10px",
                          border: "none",
                          borderBottom: "1px solid var(--border-solid)",
                          background: isSel ? "var(--bg-tint-sky-strong)" : isHi ? "var(--bg-tint-sky)" : "transparent",
                          cursor: "pointer",
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: 8,
                        }}
                      >
                        <span
                          className="mono"
                          style={{
                            fontSize: 11.5,
                            color: "var(--deep-space-blue)",
                            fontWeight: isSel ? 700 : 500,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                          title={item.path}
                        >
                          {item.path}
                        </span>
                        <span className="mono" style={{ fontSize: 10, color: "var(--text-muted)", flexShrink: 0 }}>
                          {item.node.degree > 0 ? `${item.node.degree} deg` : item.node.layer}
                        </span>
                      </button>
                    );
                  })
                )}
              </div>
            )}
          </div>
          <button type="button" className="btn btn-primary" disabled={!editMode || rebuilding} onClick={rebuild}>
            <RefreshCw size={13} /> {rebuilding ? "Rebuilding..." : "Rebuild Code Graph"}
          </button>
        </div>
      </div>

      {err && <div className="pill-badge pill-REJECTED" style={{ marginBottom: 12 }}>{err}</div>}

      {pyFiles.length === 0 ? (
        <div className="bracket-card corner-marks" style={{ padding: 24 }}>
          No code graph built yet for this project. Connect a local repo or Enable <strong>Edit On</strong> and click <strong>Rebuild Code Graph</strong>.
        </div>
      ) : impact && (
        <>
          <div className="grid-cards" style={{ marginBottom: 16 }}>
            <div className="bracket-card corner-marks" style={{ padding: 14 }}>
              <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 6 }}>
                DIRECT IMPORTERS ({impact.direct_importers.length})
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
                {impact.direct_importers.length === 0 ? (
                  <span style={{ color: "var(--text-muted)" }}>None</span>
                ) : (
                  impact.direct_importers.map((p) => (
                    <button key={p} type="button" className="cluster-btn mono" onClick={() => setSelectedFile(p)}>
                      {p}
                    </button>
                  ))
                )}
              </div>
            </div>

            <div className="bracket-card" style={{ padding: 14 }}>
              <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 6 }}>
                TRANSITIVE BLAST RADIUS ({impact.transitive_importers.length})
              </div>
              <div style={{ display: "flex", flexWrap: "wrap", gap: 5 }}>
                {impact.transitive_importers.length === 0 ? (
                  <span style={{ color: "var(--text-muted)" }}>None</span>
                ) : (
                  impact.transitive_importers.map((p) => (
                    <button key={p} type="button" className="pill-badge pill-neutral" style={{ cursor: "pointer" }} onClick={() => setSelectedFile(p)}>
                      {p}
                    </button>
                  ))
                )}
              </div>
            </div>

            <div className="bracket-card" style={{ padding: 14 }}>
              <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 6 }}>
                RELATED TESTS ({impact.related_tests.length})
              </div>
              {impact.related_tests.length === 0 ? (
                <span style={{ color: "var(--text-muted)" }}>No internal tests linked</span>
              ) : (
                impact.related_tests.map((t) => (
                  <div key={t} className="pill-badge pill-ACTIVE" style={{ margin: "2px 4px 2px 0" }}>{t}</div>
                ))
              )}
            </div>
          </div>

          <div className="bracket-card" style={{ padding: 14 }}>
            <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 8 }}>
              LINKED MEMORY FACTS ({impact.linked_facts.length})
            </div>
            {impact.linked_facts.length === 0 ? (
              <span style={{ color: "var(--text-muted)" }}>No facts explicitly linked to {impact.target_path}.</span>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {impact.linked_facts.map((f) => (
                  <div key={f.fact_id} className="dotted-row" style={{ paddingBottom: 6, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                    <div>
                      <span className="mono" style={{ fontWeight: 600 }}>{f.entity_id}.{f.predicate}</span> = <strong>{f.value}</strong>
                    </div>
                    <button type="button" className="btn" onClick={() => onExplainFact(f.fact_id)}>Explain</button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </>
      )}
    </div>
  );
}
