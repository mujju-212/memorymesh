import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { FactRecord } from "../../types/memory";

interface TimelineViewProps {
  project: string | null;
  onExplainFact: (factId: string) => void;
}

export function TimelineView({ project, onExplainFact }: TimelineViewProps) {
  const [asOf, setAsOf] = useState("");
  const [knownAt, setKnownAt] = useState("");
  const [fromTime, setFromTime] = useState("2025-01-01T00:00:00Z");
  const [toTime, setToTime] = useState(new Date().toISOString());
  const [facts, setFacts] = useState<FactRecord[]>([]);
  const [diffRes, setDiffRes] = useState<Record<string, unknown> | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const runTimeTravel = () => {
    setErr(null);
    api
      .facts({ project, asOf: asOf || undefined, knownAt: knownAt || undefined, limit: 200 })
      .then((res) => setFacts(res.facts))
      .catch((e) => setErr(String(e)));
  };

  const runDiff = () => {
    setErr(null);
    api
      .diff(fromTime, toTime, undefined, project)
      .then(setDiffRes)
      .catch((e) => setErr(String(e)));
  };

  useEffect(() => {
    setDiffRes(null);
    runTimeTravel();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [project]);

  return (
    <div className="stage-scroll blueprint-grid">
      <div style={{ marginBottom: 16 }}>
        <h1 style={{ margin: 0, fontSize: 20, letterSpacing: "-0.02em" }}>Bi-Temporal Time Travel</h1>
        <p style={{ margin: "2px 0 0", fontSize: 13, color: "var(--text-secondary)" }}>
          Replay memory state at any world validity timestamp (as_of) or system knowledge cutoff (known_at), or compute diffs.
        </p>
      </div>

      {err && <div className="pill-badge pill-REJECTED" style={{ marginBottom: 12 }}>{err}</div>}

      <div className="grid-cards" style={{ marginBottom: 18 }}>
        <div className="bracket-card corner-marks" style={{ padding: 14, minWidth: 0 }}>
          <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 8 }}>
            POINT-IN-TIME SNAPSHOT
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))", gap: 8, marginBottom: 10 }}>
            <input className="input-ctl mono" style={{ minWidth: 0, width: "100%" }} value={asOf} onChange={(e) => setAsOf(e.target.value)} placeholder="as_of (ISO UTC)" />
            <input className="input-ctl mono" style={{ minWidth: 0, width: "100%" }} value={knownAt} onChange={(e) => setKnownAt(e.target.value)} placeholder="known_at (ISO UTC)" />
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="btn btn-primary" onClick={runTimeTravel}>Replay Snapshot</button>
            <button type="button" className="btn" onClick={() => { setAsOf(""); setKnownAt(""); }}>Reset Now</button>
          </div>
        </div>

        <div className="bracket-card" style={{ padding: 14, minWidth: 0 }}>
          <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 8 }}>
            BELIEF DIFF (FROM -&gt; TO)
          </div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))", gap: 8, marginBottom: 10 }}>
            <input className="input-ctl mono" style={{ minWidth: 0, width: "100%" }} value={fromTime} onChange={(e) => setFromTime(e.target.value)} />
            <input className="input-ctl mono" style={{ minWidth: 0, width: "100%" }} value={toTime} onChange={(e) => setToTime(e.target.value)} />
          </div>
          <button type="button" className="btn btn-sky" onClick={runDiff}>Compute Diff</button>
        </div>
      </div>

      {diffRes && (
        <div className="bracket-card corner-marks" style={{ padding: 14, marginBottom: 18 }}>
          <div className="mono" style={{ fontSize: 12, fontWeight: 700, marginBottom: 6 }}>
            STATE DELTA ({String(diffRes.from_time)} -&gt; {String(diffRes.to_time)})
          </div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
            <span className="pill-badge pill-ACTIVE">added: {(diffRes.added as unknown[] | undefined)?.length ?? 0}</span>
            <span className="pill-badge pill-HISTORICAL">superseded: {(diffRes.superseded as unknown[] | undefined)?.length ?? 0}</span>
            <span className="pill-badge pill-DISPUTED">disputed: {(diffRes.newly_disputed as unknown[] | undefined)?.length ?? 0}</span>
            <span className="pill-badge pill-RETRACTED">retracted: {(diffRes.retracted as unknown[] | undefined)?.length ?? 0}</span>
          </div>
        </div>
      )}

      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        {facts.map((f) => (
          <div key={f.fact_id} className="bracket-card" style={{ padding: 12, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
            <div style={{ minWidth: 0 }}>
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
                <span className={`pill-badge pill-${f.status}`}>{f.status}</span>
                <span className="mono" style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>{f.entity_id || f.entity}</span>
                <span className="mono" style={{ fontSize: 12, color: "var(--cerulean)" }}>{String(f.predicate || "").replace(/^unmapped:/, "")}</span>
                <strong>{f.value}</strong>
              </div>
              <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                valid: {String(f.valid_from)} .. {f.valid_to ? String(f.valid_to) : "present"} · recorded: {String(f.recorded_at)}
              </div>
            </div>
            <button type="button" className="btn" onClick={() => onExplainFact(f.fact_id)}>Explain</button>
          </div>
        ))}
      </div>
    </div>
  );
}
