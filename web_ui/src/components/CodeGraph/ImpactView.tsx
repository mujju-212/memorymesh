import { RefreshCw } from "lucide-react";
import { useEffect, useState } from "react";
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
  const [impact, setImpact] = useState<ImpactResponse | null>(null);
  const [rebuilding, setRebuilding] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api
      .graph({ kind: "code", project, includeSymbols: false })
      .then((res) => {
        setPyFiles(res.nodes);
        if (res.nodes.length > 0 && !selectedFile) {
          const preferred = res.nodes.find((n) => n.path?.includes("engine.py")) || res.nodes[0];
          setSelectedFile(preferred.path || preferred.label);
        }
      })
      .catch((e) => setErr(String(e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project]);

  useEffect(() => {
    if (!selectedFile) return;
    setErr(null);
    api
      .impact(selectedFile, project)
      .then(setImpact)
      .catch((e) => setErr(String(e)));
  }, [selectedFile, project]);

  const rebuild = async () => {
    setRebuilding(true);
    setErr(null);
    try {
      await api.rebuildCodegraph(project);
      onRebuilt();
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
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <select
            className="select-ctl mono"
            aria-label="Target source file"
            value={selectedFile}
            onChange={(e) => setSelectedFile(e.target.value)}
            style={{ minWidth: 240 }}
          >
            {pyFiles.map((n) => (
              <option key={n.id} value={n.path || n.label}>
                {n.path || n.label}
              </option>
            ))}
          </select>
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
