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
  const [semConflicts, setSemConflicts] = useState<
    Array<{
      entity_id: string;
      kind: string;
      reason: string;
      confidence: number;
      fact_a: { fact_id: string; predicate: string; value: string; quote?: string; valid_from?: string };
      fact_b: { fact_id: string; predicate: string; value: string; quote?: string; valid_from?: string };
    }>
  >([]);
  const [draftText, setDraftText] = useState("");
  const [draftResult, setDraftResult] = useState<{
    grounded: boolean;
    contradictions: Array<{ kind: string; sentence: string; detail: string; active_quote?: string }>;
    checked_sentences: number;
    checked_active_facts: number;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [loadingVerify, setLoadingVerify] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [doctorReport, setDoctorReport] = useState<{
    ok: boolean;
    status: string;
    summary: string;
    checks: Array<{ name: string; status: string; summary: string; hint?: string | null }>;
  } | null>(null);
  const [pruneResult, setPruneResult] = useState<{
    dry_run: boolean;
    checked: number;
    expired_count: number;
    pruned_count: number;
    expired: Array<{
      fact_id?: string | null;
      entity_id?: string | null;
      predicate?: string | null;
      value?: string | null;
      expires_at?: string | null;
    }>;
  } | null>(null);
  const [summaryMd, setSummaryMd] = useState<string | null>(null);
  const [diagBusy, setDiagBusy] = useState(false);

  const load = () => {
    setErr(null);
    if (mode === "verify") {
      setLoadingVerify(true);
      setVerifyRep(null);
      api
        .verify(project)
        .then(setVerifyRep)
        .catch((e) => setErr(String(e)))
        .finally(() => setLoadingVerify(false));
    } else {
      api.disputes(project).then(setDisputesData).catch((e) => setErr(String(e)));
      api
        .semanticContradictions()
        .then((r) => setSemConflicts((r.contradictions as never[]) ?? []))
        .catch(() => {});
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

  const runDoctor = async () => {
    setDiagBusy(true);
    setErr(null);
    try {
      const res = await api.doctor();
      setDoctorReport(res);
    } catch (e) {
      setErr(String(e));
    } finally {
      setDiagBusy(false);
    }
  };

  const runPrune = async (dryRun: boolean) => {
    setDiagBusy(true);
    setErr(null);
    try {
      const res = await api.prune(dryRun);
      setPruneResult(res);
      if (!dryRun && res.pruned_count > 0) {
        setStatusMsg(`Pruned ${res.pruned_count} expired fact(s).`);
        onMutated();
      }
    } catch (e) {
      setErr(String(e));
    } finally {
      setDiagBusy(false);
    }
  };

  const loadSummary = async () => {
    setDiagBusy(true);
    setErr(null);
    try {
      const res = await api.summary(project);
      setSummaryMd(res.markdown);
    } catch (e) {
      setErr(String(e));
    } finally {
      setDiagBusy(false);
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

        {err && <div className="pill-badge pill-REJECTED" style={{ marginBottom: 12, whiteSpace: "normal" }}>{err}</div>}
        {statusMsg && <div className="pill-badge pill-ACTIVE" style={{ marginBottom: 12, whiteSpace: "normal" }}>{statusMsg}</div>}

        {loadingVerify && (
          <div className="bracket-card corner-marks" style={{ padding: 18, marginBottom: 16, color: "var(--text-secondary)" }}>
            Verifying repository files &amp; scanning docs for drift and prompt injections…
          </div>
        )}

        {!loadingVerify && !verifyRep && err && (
          <div className="bracket-card" style={{ padding: 18, borderColor: "rgba(185, 28, 28, 0.35)", color: "#991b1b" }}>
            Verification failed to load. Check that the local MemoryMesh server is running and click <strong>Re-verify</strong> to retry.
          </div>
        )}

        {verifyRep && (
          <>
            {verifyRep.error && (
              <div className="pill-badge pill-DISPUTED" style={{ marginBottom: 12, whiteSpace: "normal" }}>
                {verifyRep.error}
              </div>
            )}
            {(verifyRep.warnings ?? []).length > 0 && !verifyRep.error && (
              <div className="pill-badge pill-DISPUTED" style={{ marginBottom: 12, whiteSpace: "normal" }}>
                {verifyRep.warnings!.join(" · ")}
              </div>
            )}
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

        <div className="bracket-card corner-marks" style={{ padding: 16, marginTop: 16 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10, marginBottom: 10 }}>
            <div>
              <div className="mono" style={{ fontSize: 11, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                DIAGNOSTICS &amp; MAINTENANCE
              </div>
              <p style={{ margin: "2px 0 0", fontSize: 12.5, color: "var(--text-secondary)" }}>
                Run workspace health checks, preview or prune expired TTL facts, and inspect the live <code>SUMMARY.md</code> snapshot.
              </p>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button type="button" className="btn" disabled={diagBusy} onClick={runDoctor}>
                Run Doctor
              </button>
              <button type="button" className="btn" disabled={diagBusy} onClick={() => runPrune(true)}>
                Preview Prune (Dry-Run)
              </button>
              <button type="button" className="btn btn-primary" disabled={!editMode || diagBusy} onClick={() => runPrune(false)}>
                Prune Expired
              </button>
              <button type="button" className="btn" disabled={diagBusy} onClick={loadSummary}>
                View Summary (SUMMARY.md)
              </button>
            </div>
          </div>

          {doctorReport && (
            <div style={{ marginTop: 10 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6 }}>
                <span className={`pill-badge ${doctorReport.status === "fail" ? "pill-REJECTED" : doctorReport.status === "warn" ? "pill-DISPUTED" : "pill-ACTIVE"}`}>
                  doctor: {doctorReport.status}
                </span>
                <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                  {doctorReport.summary}
                </span>
              </div>
              <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                {doctorReport.checks.map((chk) => (
                  <div key={chk.name} className="bracket-card" style={{ padding: "8px 10px", display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 10 }}>
                    <div>
                      <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>{chk.name}</span>
                      <div style={{ fontSize: 12.5, color: "var(--text-secondary)", marginTop: 2 }}>{chk.summary}</div>
                      {chk.hint && (
                        <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
                          hint: {chk.hint}
                        </div>
                      )}
                    </div>
                    <span className={`pill-badge ${chk.status === "fail" ? "pill-REJECTED" : chk.status === "warn" ? "pill-DISPUTED" : "pill-ACTIVE"}`}>
                      {chk.status}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {pruneResult && (
            <div style={{ marginTop: 12 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 6, flexWrap: "wrap" }}>
                <span className={`pill-badge ${pruneResult.dry_run ? "pill-neutral" : "pill-ACTIVE"}`}>
                  {pruneResult.dry_run ? "Dry-Run Preview" : "Prune Completed"}
                </span>
                <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                  checked={pruneResult.checked} · expired={pruneResult.expired_count} · pruned={pruneResult.pruned_count}
                </span>
              </div>
              {pruneResult.expired.length > 0 && (
                <div className="quote-box mono" style={{ fontSize: 11.5 }}>
                  {pruneResult.expired.map((item, idx) => (
                    <div key={item.fact_id || idx}>
                      {item.entity_id}.{item.predicate} = {item.value} (expires_at={item.expires_at || "unknown"})
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}

          {summaryMd !== null && (
            <div style={{ marginTop: 12 }}>
              <div className="mono" style={{ fontSize: 11, marginBottom: 4, color: "var(--text-muted)" }}>
                SUMMARY.md SNAPSHOT
              </div>
              <pre
                className="quote-box mono"
                style={{
                  fontSize: 11.5,
                  whiteSpace: "pre-wrap",
                  maxHeight: 280,
                  overflowY: "auto",
                  margin: 0,
                }}
              >
                {summaryMd}
              </pre>
            </div>
          )}
        </div>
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
                  {grp.claims[0]?.entity}.{String(grp.claims[0]?.predicate || "").replace(/^unmapped:/, "")}
                </div>
                <div className="grid-cards">
                  {grp.claims.map((c) => (
                    <div key={c.fact_id} className="bracket-card" style={{ padding: 12 }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                        <strong>{c.value}</strong>
                        <span className="pill-badge pill-DISPUTED">conf {Number(c.confidence).toFixed(2)}</span>
                      </div>
                      <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", margin: "6px 0" }}>
                        source: {c.source}{c.valid_from ? ` · ${String(c.valid_from).slice(0, 10)}` : ""}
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

        {/* Cross-Predicate Semantic Contradictions (Pillar 3) */}
        <div style={{ marginTop: 10 }}>
          <div className="mono" style={{ fontSize: 11, marginBottom: 6, color: "var(--deep-space-blue)", fontWeight: 700 }}>
            CROSS-PREDICATE SEMANTIC CONTRADICTIONS ({semConflicts.length})
          </div>
          {semConflicts.length === 0 ? (
            <div className="bracket-card" style={{ padding: 14, fontSize: 13, color: "var(--text-muted)" }}>
              No cross-predicate negation or mutual-exclusion clashes detected across active beliefs.
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {semConflicts.map((sc, idx) => (
                <div
                  key={idx}
                  className="bracket-card corner-marks"
                  style={{ padding: 14, borderColor: "rgba(180, 83, 9, 0.35)" }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 8 }}>
                    <span className="mono" style={{ fontWeight: 700, color: "var(--deep-space-blue)" }}>
                      {sc.entity_id}
                    </span>
                    <span className="pill-badge pill-DISPUTED">{sc.kind}</span>
                  </div>
                  <div style={{ fontSize: 12.5, color: "#92400e", marginBottom: 10 }}>{sc.reason}</div>
                  <div className="grid-cards">
                    {[sc.fact_a, sc.fact_b].map((f, fi) => (
                      <div key={fi} className="bracket-card" style={{ padding: 11 }}>
                        <div className="mono" style={{ fontSize: 11, color: "var(--cerulean)" }}>{String(f.predicate || "").replace(/^unmapped:/, "")}</div>
                        <div style={{ fontWeight: 700, margin: "4px 0" }}>{f.value}</div>
                        {f.quote && <div className="quote-box" style={{ fontSize: 12 }}>{f.quote}</div>}
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {/* Post-Generation Draft Verifier (Pillar 3) */}
        <div className="bracket-card" style={{ padding: 16, marginTop: 10 }}>
          <div className="mono" style={{ fontSize: 11, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 6 }}>
            VERIFY LLM DRAFT AGAINST ACTIVE MEMORY
          </div>
          <p style={{ margin: "0 0 10px", fontSize: 12.5, color: "var(--text-secondary)" }}>
            Paste any drafted answer to check for superseded stale values or policy contradictions before sending.
          </p>
          <div style={{ display: "flex", gap: 8, alignItems: "flex-start", flexWrap: "wrap" }}>
            <input
              value={draftText}
              onChange={(e) => setDraftText(e.target.value)}
              placeholder="e.g. The backend service currently runs on FastAPI with MySQL."
              className="input-ctl"
              style={{ flex: "1 1 260px", minWidth: 0 }}
            />
            <button
              type="button"
              className="btn btn-primary"
              disabled={busy || !draftText.trim()}
              onClick={async () => {
                setBusy(true);
                try {
                  const res = await api.verifyDraft(draftText);
                  setDraftResult(res as never);
                } catch (ex) {
                  setErr(String(ex));
                } finally {
                  setBusy(false);
                }
              }}
            >
              Verify Draft
            </button>
          </div>
          {draftResult && (
            <div style={{ marginTop: 10 }}>
              <span className={`pill-badge ${draftResult.grounded ? "pill-ACTIVE" : "pill-REJECTED"}`}>
                {draftResult.grounded
                  ? `Grounded (${draftResult.checked_active_facts} active facts checked)`
                  : `${draftResult.contradictions.length} Contradiction(s) Found in Draft`}
              </span>
              {draftResult.contradictions.map((c, ci) => (
                <div key={ci} className="quote-box" style={{ marginTop: 8, borderLeftColor: "#b91c1c" }}>
                  <div className="mono" style={{ fontSize: 11, fontWeight: 700, color: "#991b1b" }}>{c.kind}</div>
                  <div style={{ fontSize: 12.5, margin: "3px 0" }}>{c.detail}</div>
                  {c.active_quote && (
                    <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                      Active evidence: &ldquo;{c.active_quote}&rdquo;
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        {(disputesData?.unmapped_predicates ?? []).length > 0 && (
          <div className="bracket-card" style={{ padding: 14, marginTop: 10 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginBottom: 8 }}>
              <div className="mono" style={{ fontSize: 11, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                CUSTOM / UNMAPPED PREDICATES ({disputesData!.unmapped_predicates!.length})
              </div>
              <button
                type="button"
                className="btn btn-primary"
                disabled={!editMode || busy}
                onClick={async () => {
                  setBusy(true);
                  try {
                    for (const up of disputesData!.unmapped_predicates!) {
                      await api.promotePredicate(up.name, "single", up.inferred_type || "string");
                    }
                    onMutated();
                    load();
                  } catch (ex) {
                    setErr(String(ex));
                  } finally {
                    setBusy(false);
                  }
                }}
              >
                Promote All ({disputesData!.unmapped_predicates!.length})
              </button>
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              {disputesData!.unmapped_predicates!.map((up) => (
                <div key={up.name} className="bracket-card" style={{ padding: "8px 10px", display: "flex", alignItems: "center", gap: 8 }}>
                  <div>
                    <span className="mono" style={{ fontSize: 12, fontWeight: 600 }}>{up.name}</span>
                    <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)", marginLeft: 6 }}>
                      ({up.count}× · {up.inferred_type})
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn"
                    disabled={!editMode || busy}
                    onClick={async () => {
                      setBusy(true);
                      try {
                        await api.promotePredicate(up.name, "single", up.inferred_type || "string");
                        onMutated();
                        load();
                      } catch (ex) {
                        setErr(String(ex));
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    Promote
                  </button>
                </div>
              ))}
            </div>
          </div>
        )}

        {(disputesData?.review_queue ?? []).length > 0 && (
          <div style={{ marginTop: 12 }}>
            <div className="mono" style={{ fontSize: 11, marginBottom: 6 }}>
              SCHEMA &amp; ENTITY REVIEW QUEUE ({disputesData!.review_queue.length})
            </div>
            <div style={{ overflowX: "auto" }}>
              <table className="data-table" style={{ tableLayout: "fixed", width: "100%", minWidth: 0 }}>
                <thead>
                  <tr>
                    <th style={{ width: "19%" }}>Kind</th>
                    <th style={{ width: "16%" }}>Claim ID</th>
                    <th style={{ width: "49%" }}>Detail</th>
                    <th style={{ width: "16%" }}>Action</th>
                  </tr>
                </thead>
                <tbody>
                  {disputesData!.review_queue.map((rq) => {
                    const det = (rq.detail as Record<string, unknown> | undefined) ?? {};
                    const predName = String(det.raw_predicate || det.predicate || "");
                    return (
                      <tr key={rq.item_id}>
                        <td><span className="pill-badge pill-neutral" style={{ maxWidth: "100%", overflowWrap: "anywhere", whiteSpace: "normal" }}>{rq.kind}</span></td>
                        <td className="mono" style={{ fontSize: 11, overflowWrap: "anywhere" }}>{rq.claim_id.slice(0, 12)}…</td>
                        <td className="mono" style={{ fontSize: 11, overflowWrap: "anywhere", wordBreak: "break-word" }}>{JSON.stringify(rq.detail)}</td>
                        <td>
                          {rq.kind === "UNMAPPED_PREDICATE" && predName ? (
                            <button
                              type="button"
                              className="btn"
                              disabled={!editMode || busy}
                              onClick={async () => {
                                setBusy(true);
                                try {
                                  await api.promotePredicate(predName);
                                  onMutated();
                                  load();
                                } finally {
                                  setBusy(false);
                                }
                              }}
                            >
                              Promote
                            </button>
                          ) : (
                            <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>tracked</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
