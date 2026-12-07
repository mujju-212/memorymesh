import { AlertTriangle, ArrowRight, CheckCircle2, Scale, ShieldAlert, Sparkles } from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import { api } from "../../api/client";
import type { FactRecord } from "../../types/memory";

export interface PlaygroundViewProps {
  project: string | null;
}

const NOISY_PREDS = new Set(["file_sha256", "file_line_count", "file_status", "file_language"]);

function cleanEntityLabel(raw: string): string {
  if (raw.startsWith("project:") && raw.includes("/")) {
    return raw.split("/", 2)[1];
  }
  if (raw.startsWith("project:")) {
    return raw.slice("project:".length);
  }
  return raw;
}

function buildSuggestedQuestions(facts: FactRecord[], disputeEntities: { entity: string; predicate: string }[]): string[] {
  const out: string[] = [];
  const seen = new Set<string>();
  const add = (q: string) => {
    const key = q.toLowerCase();
    if (!seen.has(key) && out.length < 4) {
      seen.add(key);
      out.push(q);
    }
  };

  for (const d of disputeEntities) {
    const ent = cleanEntityLabel(d.entity);
    const pred = d.predicate.replace(/^unmapped:/i, "").replace(/_/g, " ");
    if (ent && pred) {
      add(`What is the current ${pred} for ${ent}?`);
    }
  }

  const meaningful = facts.filter((f) => {
    const p = String(f.predicate || "");
    return !NOISY_PREDS.has(p) && Boolean(f.entity_id || f.entity);
  });

  for (const f of meaningful) {
    if (f.status === "HISTORICAL") {
      const ent = cleanEntityLabel(String(f.entity_id || f.entity || ""));
      const pred = String(f.predicate || "").replace(/^unmapped:/i, "").replace(/_/g, " ");
      if (ent && pred) add(`What ${pred} does ${ent} currently use?`);
    }
  }

  for (const f of meaningful) {
    const ent = cleanEntityLabel(String(f.entity_id || f.entity || ""));
    const pred = String(f.predicate || "").replace(/^unmapped:/i, "").replace(/_/g, " ");
    if (ent && pred) add(`What ${pred} does ${ent} use?`);
  }

  return out;
}

interface CompareResult {
  question: string;
  memorymesh: {
    beliefs: { entity: string; predicate: string; value: string; status: string; confidence?: number }[];
    disputes: number;
    abstain: boolean;
    stale_leaked: number;
  };
  naive_store: {
    chunks: { entity: string; predicate: string; value: string; status: string; quote?: string }[];
    stale_or_conflicting_count: number;
  };
}

export function PlaygroundView({ project }: PlaygroundViewProps) {
  const [suggestedQuestions, setSuggestedQuestions] = useState<string[]>([]);
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [res, setRes] = useState<CompareResult | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setRes(null);
    Promise.all([
      api.facts({ project, limit: 60 }).catch(() => ({ total: 0, facts: [] as FactRecord[] })),
      api.disputes(project).catch(() => ({ disputes: [], review_queue: [] })),
    ]).then(([factsRes, dispRes]) => {
      if (!alive) return;
      const dispPairs = (dispRes.disputes ?? []).flatMap((d) =>
        d.claims.slice(0, 1).map((c) => ({ entity: c.entity, predicate: c.predicate }))
      );
      const next = buildSuggestedQuestions(factsRes.facts ?? [], dispPairs);
      setSuggestedQuestions(next);
      setQ(next[0] ?? "");
    });
    return () => {
      alive = false;
    };
  }, [project]);

  const runCompare = async (questionText: string) => {
    const trimmed = questionText.trim();
    if (!trimmed) return;
    setBusy(true);
    setErr(null);
    try {
      const data = await api.compare(trimmed, project);
      setRes(data as unknown as CompareResult);
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault();
    void runCompare(q);
  };

  return (
    <div className="stage-scroll blueprint-grid">
      <div style={{ maxWidth: 1060 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 4 }}>
          <Scale size={20} style={{ color: "var(--cerulean)" }} />
          <h1 style={{ margin: 0, fontSize: 21, letterSpacing: "-0.02em" }}>
            Live Comparison: MemoryMesh vs. Naive Store
          </h1>
        </div>
        <p style={{ margin: "0 0 18px", fontSize: 13.5, color: "var(--text-secondary)" }}>
          Run any question against your real database and compare MemoryMesh&apos;s conflict-aware, bi-temporal recall
          directly against a naive append-only store (zero mocked results).
        </p>

        <form onSubmit={handleSubmit} style={{ display: "flex", gap: 10, marginBottom: 12, flexWrap: "wrap" }}>
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="Ask a question about your repository or stored beliefs to compare both engines live…"
            aria-label="Comparison question"
            className="input-ctl"
            style={{ flex: "1 1 280px", minWidth: 0 }}
          />
          <button type="submit" className="btn btn-primary" disabled={busy || !q.trim()}>
            <span>{busy ? "Running…" : "Compare Live"}</span>
            <ArrowRight size={14} />
          </button>
        </form>

        {suggestedQuestions.length > 0 && (
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 20 }}>
            {suggestedQuestions.map((pq) => (
              <button
                key={pq}
                type="button"
                onClick={() => {
                  setQ(pq);
                  void runCompare(pq);
                }}
                className="mono"
                style={{
                  fontSize: 11,
                  padding: "4px 9px",
                  borderRadius: 6,
                  border: "1px solid var(--border-solid)",
                  background: "var(--white)",
                  color: "var(--deep-space-blue)",
                  cursor: "pointer",
                  maxWidth: "100%",
                  textAlign: "left",
                  overflowWrap: "anywhere",
                }}
              >
                <Sparkles size={10} style={{ marginRight: 4, verticalAlign: "middle", color: "var(--fresh-sky)" }} />
                {pq}
              </button>
            ))}
          </div>
        )}

        {err && <div className="pill-badge pill-REJECTED" style={{ marginBottom: 14 }}>{err}</div>}

        {res && (
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))", gap: 18 }}>
            {/* MemoryMesh Column */}
            <section className="bracket-card" style={{ padding: 20, borderColor: "#00a8e8", background: "#ffffff" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                  <CheckCircle2 size={18} style={{ color: "#00a8e8" }} /> MemoryMesh (Verified)
                </div>
                <span className="pill-badge pill-ACTIVE">
                  {res.memorymesh.abstain ? "ABSTAINED (DISPUTE)" : "0 stale leaked"}
                </span>
              </div>

              {res.memorymesh.disputes > 0 && (
                <div style={{ padding: 12, borderRadius: 6, background: "#fffbeb", border: "1px solid #d97706", marginBottom: 12, fontSize: 13, color: "#92400e" }}>
                  <AlertTriangle size={14} style={{ verticalAlign: "middle", marginRight: 6 }} />
                  Flagged <strong>{res.memorymesh.disputes} open dispute(s)</strong> and abstained instead of guessing.
                </div>
              )}

              {res.memorymesh.beliefs.length === 0 && res.memorymesh.disputes === 0 ? (
                <div style={{ color: "var(--text-muted)", fontSize: 13 }}>No verified beliefs match this query.</div>
              ) : (
                res.memorymesh.beliefs.map((b, i) => (
                  <div key={i} style={{ padding: "10px 12px", marginBottom: 8, borderRadius: 6, background: "var(--bg-canvas)", border: "1px solid var(--border-solid)" }}>
                    <div className="mono" style={{ fontSize: 12.5, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                      {b.entity}.{b.predicate} = <span style={{ color: "var(--cerulean)" }}>{b.value}</span>
                    </div>
                    <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                      status: {b.status} {b.confidence != null ? `· conf: ${Math.round(b.confidence * 100)}%` : ""}
                    </div>
                  </div>
                ))
              )}
            </section>

            {/* Naive Append-Only Store Column */}
            <section className="bracket-card" style={{ padding: 20, borderColor: "rgba(185,28,28,0.35)", background: "#fffafa" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 12 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "#991b1b" }}>
                  <ShieldAlert size={18} style={{ color: "#b91c1c" }} /> Naive Append-Only / Vector Store
                </div>
                <span className="pill-badge pill-QUARANTINED">
                  {res.naive_store.stale_or_conflicting_count} stale/risky leaked
                </span>
              </div>

              {res.naive_store.chunks.length === 0 ? (
                <div style={{ color: "var(--text-muted)", fontSize: 13 }}>No matching raw records found.</div>
              ) : (
                res.naive_store.chunks.map((c, i) => {
                  const risky = c.status !== "ACTIVE";
                  return (
                    <div
                      key={i}
                      style={{
                        padding: "10px 12px",
                        marginBottom: 8,
                        borderRadius: 6,
                        background: risky ? "#fef2f2" : "#ffffff",
                        border: risky ? "1px solid rgba(185,28,28,0.35)" : "1px solid var(--border-solid)",
                      }}
                    >
                      <div className="mono" style={{ fontSize: 12.5, fontWeight: 600 }}>
                        {c.entity}.{c.predicate} = <strong>{c.value}</strong>
                      </div>
                      <div className="mono" style={{ fontSize: 10.5, color: risky ? "#991b1b" : "var(--text-muted)", marginTop: 3 }}>
                        raw record · actual state: {c.status} {risky ? "(STALE / UNSAFE LEAK)" : ""}
                      </div>
                    </div>
                  );
                })
              )}
            </section>
          </div>
        )}
      </div>
    </div>
  );
}
