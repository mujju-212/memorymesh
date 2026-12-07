import { AlertTriangle, CheckCircle2, RefreshCw, ShieldAlert } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { DisputesResponse, VerifyReport } from "../../types/memory";

interface HealthProps {
  mode: "verify" | "disputes";
  project: string | null;
  editMode: boolean;
  refreshKey: number;
  onMutated: () => void;
}

export function VerifyDisputesView({ mode, project, editMode, refreshKey, onMutated }: HealthProps) {
  const [verifyRep, setVerifyRep] = useState<VerifyReport | null>(null);
  const [disputesData, setDisputesData] = useState<DisputesResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  const load = () => {
    setErr(null);
    if (mode === "verify") {
      api.verify(project).then(setVerifyRep).catch((e) => setErr(String(e)));
    } else {
      api.disputes(project).then(setDisputesData).catch((e) => setErr(String(e)));
    }
  };

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mode, project, refreshKey]);

  const runUpdate = async () => {
    setBusy(true);
    setErr(null);
    try {
      const res = await api.updateProject(project);
      setStatusMsg(`Update completed: ${String(res.summary || "done")}`);
      onMutated();
      load();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const resolveDispute = async (winnerId: string, allIds: string[]) => {
    setBusy(true);
    setErr(null);
    try {
      await api.resolveDispute({
        winner_claim_id: winnerId,
        loser_claim_ids: allIds.filter((x) => x !== winnerId),
        reason: "Resolved via MemoryMesh Web UI",
      });
      onMutated();
      load();
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  if (mode === "verify") {
    return (
      <div className="stage-scroll blueprint-grid">
        <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 12, marginBottom: 16 }}>
          <div>
            <h1 style={{ margin: 0, fontSize: 20, letterSpacing: "-0.02em" }}>Health, Drift &amp; Prompt-Injection Audit</h1>
            <p style={{ margin: "2px 0 0", fontSize: 13, color: "var(--text-secondary)" }}>
              Non-destructive rescan comparing live config/CI/dependency files against active MemoryMesh facts + scanning docs for injection payloads.
            </p>
          </div>
          <div style={{ display: "flex", gap: 8 }}>
            <button type="button" className="btn" onClick={load}><RefreshCw size={13} /> Re-verify</button>
            <button type="button" className="btn btn-primary" disabled={!editMode || busy} onClick={runUpdate}>
              Sync Update
            </button>
          </div>
        </div>

        {err && <div className="pill-badge pill-REJECTED" style={{ marginBottom: 12 }}>{err}</div>}
        {statusMsg && <div className="pill-badge pill-ACTIVE" style={{ marginBottom: 12 }}>{statusMsg}</div>}

        {verifyRep && (
          <>
            <div className="bracket-card corner-marks" style={{ padding: 16, marginBottom: 16, display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                {verifyRep.ok ? (
                  <CheckCircle2 size={22} style={{ color: "var(--cerulean)" }} />
                ) : (
                  <AlertTriangle size={22} style={{ color: "#b45309" }} />
                )}
                <div>
                  <div style={{ fontWeight: 700, fontSize: 15 }}>
                    {verifyRep.ok ? "Memory matches repository state" : "Drift or security warnings detected"}
                  </div>
                  <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    HEAD={verifyRep.head?.slice(0, 8) || "none"} · LAST_SCAN={verifyRep.last_commit?.slice(0, 8) || "none"}
                  </div>
                </div>
              </div>
              <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                <span className={`pill-badge ${verifyRep.drifts.length ? "pill-DISPUTED" : "pill-ACTIVE"}`}>
                  drifts: {verifyRep.drifts.length}
                </span>
                <span className={`pill-badge ${verifyRep.injections.length ? "pill-QUARANTINED" : "pill-ACTIVE"}`}>
                  injections: {verifyRep.injections.length}
                </span>
                <span className="pill-badge pill-neutral">disputes: {verifyRep.open_disputes}</span>
              </div>
            </div>

            {verifyRep.drifts.length > 0 && (
              <div style={{ marginBottom: 16, overflowX: "auto" }}>
                <div className="mono" style={{ fontSize: 11, marginBottom: 6 }}>FILE VS MEMORY DRIFTS</div>
                <table className="data-table">
                  <thead>
                    <tr><th>Kind</th><th>Subject</th><th>Predicate</th><th>In Memory</th><th>On Disk</th></tr>
                  </thead>
                  <tbody>
                    {verifyRep.drifts.map((d, i) => (
                      <tr key={i}>
                        <td><span className="pill-badge pill-DISPUTED">{d.kind}</span></td>
                        <td className="mono" style={{ fontSize: 12 }}>{d.subject}</td>
                        <td className="mono" style={{ fontSize: 12 }}>{d.predicate}</td>
                        <td className="mono">{d.memory_value ?? "—"}</td>
                        <td className="mono">{d.file_value ?? "—"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {verifyRep.injections.length > 0 && (
              <div>
                <div className="mono" style={{ fontSize: 11, marginBottom: 6 }}>PROMPT-INJECTION WARNINGS</div>
                {verifyRep.injections.map((hit, i) => (
                  <div key={i} className="bracket-card" style={{ padding: 12, marginBottom: 8 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 6 }}>
                      <span className="mono" style={{ fontWeight: 600 }}>{hit.path}:{hit.line}</span>
                      <span className="pill-badge pill-QUARANTINED"><ShieldAlert size={12} /> {hit.rule}</span>
                    </div>
                    <div className="quote-box">{hit.snippet}</div>
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    );
  }

  return (
    <div className="stage-scroll blueprint-grid">
      <div style={{ marginBottom: 16 }}>
        <h1 style={{ margin: 0, fontSize: 20, letterSpacing: "-0.02em" }}>Open Disputes &amp; Review Queue</h1>
        <p style={{ margin: "2px 0 0", fontSize: 13, color: "var(--text-secondary)" }}>
          Conflicting equal-trust claims abstain cleanly until resolved by an administrator.
        </p>
      </div>

      {err && <div className="pill-badge pill-REJECTED" style={{ marginBottom: 12 }}>{err}</div>}

      <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
        {(disputesData?.disputes ?? []).length === 0 ? (
          <div className="bracket-card corner-marks" style={{ padding: 20 }}>
            No open disputes. All active beliefs have unambiguous winning support.
          </div>
        ) : (
          disputesData!.disputes.map((grp, idx) => {
            const ids = grp.claims.map((c) => c.fact_id);
            return (
              <div key={idx} className="bracket-card corner-marks" style={{ padding: 14 }}>
                <div className="mono" style={{ fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  {grp.claims[0]?.entity}.{grp.claims[0]?.predicate}
                </div>
                <div className="grid-cards">
                  {grp.claims.map((c) => (
                    <div key={c.fact_id} className="bracket-card" style={{ padding: 12 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <strong>{c.value}</strong>
                        <span className="pill-badge pill-DISPUTED">conf {Number(c.confidence).toFixed(2)}</span>
                      </div>
                      <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", margin: "6px 0" }}>
                        source: {c.source} · {String(c.valid_from).slice(0, 10)}
                      </div>
                      {c.quote && <div className="quote-box" style={{ marginBottom: 8 }}>{c.quote}</div>}
                      <button
                        type="button"
                        className="btn btn-primary"
                        disabled={!editMode || busy}
                        onClick={() => resolveDispute(c.fact_id, ids)}
                      >
                        Select as Winner
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            );
          })
        )}

        {(disputesData?.review_queue ?? []).length > 0 && (
          <div style={{ marginTop: 12 }}>
            <div className="mono" style={{ fontSize: 11, marginBottom: 6 }}>
              SCHEMA &amp; ENTITY REVIEW QUEUE ({disputesData!.review_queue.length})
            </div>
            <table className="data-table">
              <thead><tr><th>Kind</th><th>Claim ID</th><th>Detail</th></tr></thead>
              <tbody>
                {disputesData!.review_queue.map((rq) => (
                  <tr key={rq.item_id}>
                    <td><span className="pill-badge pill-neutral">{rq.kind}</span></td>
                    <td className="mono" style={{ fontSize: 11 }}>{rq.claim_id}</td>
                    <td className="mono" style={{ fontSize: 11 }}>{JSON.stringify(rq.detail)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
