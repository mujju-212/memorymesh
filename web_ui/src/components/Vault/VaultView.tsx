import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { FactRecord } from "../../types/memory";

interface VaultViewProps {
  project: string | null;
  refreshKey: number;
  onExplainFact: (factId: string) => void;
}

const STATUSES = ["", "ACTIVE", "DISPUTED", "HISTORICAL", "QUARANTINED", "RETRACTED", "INVALIDATED_BY_CASCADE"];

export function VaultView({ project, refreshKey, onExplainFact }: VaultViewProps) {
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [facts, setFacts] = useState<FactRecord[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setErr(null);
    api
      .facts({ project, status: status || undefined, q: q || undefined, limit: 300 })
      .then((res) => {
        if (!alive) return;
        setFacts(res.facts);
        setTotal(res.total);
      })
      .catch((e) => alive && setErr(String(e)))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [project, status, q, refreshKey]);

  return (
    <div className="stage-scroll blueprint-grid">
      <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 16 }}>
        <div>
          <h1 style={{ margin: 0, fontSize: 20, letterSpacing: "-0.02em" }}>Memory Vault</h1>
          <p style={{ margin: "2px 0 0", fontSize: 13, color: "var(--text-secondary)" }}>
            Inspect every fact, verbatim source quote, trust tier, and bi-temporal validity window ({total} matching).
          </p>
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
          <input
            type="search"
            className="input-ctl"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Filter entity, predicate, quote..."
            aria-label="Filter stored facts"
            style={{ width: "min(240px, 100%)" }}
          />
          <select
            className="select-ctl mono"
            aria-label="Filter by fact status"
            value={status}
            onChange={(e) => setStatus(e.target.value)}
          >
            {STATUSES.map((s) => (
              <option key={s || "ALL"} value={s}>
                {s || "ALL STATUSES"}
              </option>
            ))}
          </select>
        </div>
      </div>

      {err && <div className="pill-badge pill-REJECTED">{err}</div>}
      {loading ? (
        <div className="bracket-card" style={{ padding: 20 }}>Loading memory records...</div>
      ) : facts.length === 0 ? (
        <div className="bracket-card corner-marks" style={{ padding: 24, textAlign: "center" }}>
          <p style={{ margin: 0, fontWeight: 600 }}>No facts match the current filter.</p>
          <p style={{ margin: "4px 0 0", color: "var(--text-muted)" }}>
            Switch status filters or enable Edit On to record new durable facts.
          </p>
        </div>
      ) : (
        <div style={{ overflowX: "auto" }}>
          <table className="data-table">
            <thead>
              <tr>
                <th>Entity / Subject</th>
                <th>Predicate</th>
                <th>Value</th>
                <th>Status & Trust</th>
                <th>Valid From</th>
                <th>Quote Evidence</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              {facts.map((f) => (
                <tr key={f.fact_id}>
                  <td className="mono" style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
                    {f.entity_id || f.entity}
                  </td>
                  <td className="mono" style={{ fontSize: 12, color: "var(--cerulean)" }}>{f.predicate}</td>
                  <td style={{ fontWeight: 600, maxWidth: 260, wordBreak: "break-word" }}>{f.value}</td>
                  <td>
                    <div style={{ display: "flex", flexDirection: "column", gap: 4, alignItems: "flex-start" }}>
                      <span className={`pill-badge pill-${f.status}`}>{f.status}</span>
                      {f.source_class && (
                        <span className={`pill-badge pill-${f.source_class}`}>{f.source_class}</span>
                      )}
                    </div>
                  </td>
                  <td className="mono" style={{ fontSize: 11, color: "var(--text-muted)", whiteSpace: "nowrap" }}>
                    {String(f.valid_from).slice(0, 19).replace("T", " ")}
                  </td>
                  <td style={{ maxWidth: 320 }}>
                    {f.quote ? <div className="quote-box">{f.quote}</div> : <span style={{ color: "var(--text-muted)" }}>—</span>}
                  </td>
                  <td>
                    <button type="button" className="btn" onClick={() => onExplainFact(f.fact_id)}>
                      Explain
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
