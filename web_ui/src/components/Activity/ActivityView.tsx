import { Activity, RotateCcw } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";

export interface ActivityViewProps {
  project: string | null;
  refreshKey: number;
  editMode: boolean;
  onMutated: () => void;
}

interface ActivityEntry {
  event_id: string;
  kind: string;
  agent_id: string;
  recorded_at: string;
  summary: string;
  episode_id?: string | null;
}

export function ActivityView({ project, refreshKey, editMode, onMutated }: ActivityViewProps) {
  const [items, setItems] = useState<ActivityEntry[]>([]);
  const [agentFilter, setAgentFilter] = useState("all");
  const [busyId, setBusyId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  useEffect(() => {
    setAgentFilter("all");
  }, [project]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setErr(null);
    api
      .activity(120, project)
      .then((res) => alive && setItems(res.events as unknown as ActivityEntry[]))
      .catch((e) => alive && setErr(String(e)))
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [project, refreshKey]);

  const agents = Array.from(new Set(items.map((i) => i.agent_id))).sort();
  const visible = agentFilter === "all" ? items : items.filter((i) => i.agent_id === agentFilter);

  return (
    <div className="stage-scroll blueprint-grid">
      <div style={{ maxWidth: 1040 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12, marginBottom: 14 }}>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Activity size={20} style={{ color: "var(--cerulean)" }} />
              <h1 style={{ margin: 0, fontSize: 21, letterSpacing: "-0.02em" }}>Multi-Agent Activity Ledger</h1>
            </div>
            <p style={{ margin: "2px 0 0", fontSize: 13, color: "var(--text-secondary)" }}>
              Append-only event log showing every agent write, update, resolution, and retraction—with 1-click rollback.
            </p>
          </div>

          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            <button
              type="button"
              className={agentFilter === "all" ? "btn btn-primary" : "btn"}
              onClick={() => setAgentFilter("all")}
            >
              All Agents ({items.length})
            </button>
            {agents.map((a) => (
              <button
                key={a}
                type="button"
                className={agentFilter === a ? "btn btn-sky" : "btn"}
                onClick={() => setAgentFilter(a)}
              >
                {a}
              </button>
            ))}
          </div>
        </div>

        {err && <div className="pill-badge pill-REJECTED" style={{ marginBottom: 12, whiteSpace: "normal" }}>{err}</div>}
        {msg && <div className="pill-badge pill-ACTIVE" style={{ marginBottom: 12, whiteSpace: "normal" }}>{msg}</div>}

        {loading && items.length === 0 ? (
          <div className="bracket-card" style={{ padding: 18, color: "var(--text-secondary)" }}>Loading event ledger…</div>
        ) : (
        <div style={{ overflowX: "auto", WebkitOverflowScrolling: "touch" }}>
          <table className="data-table" style={{ tableLayout: "auto", width: "100%", minWidth: 720 }}>
            <thead>
              <tr>
                <th style={{ minWidth: 140, whiteSpace: "nowrap" }}>Time (UTC)</th>
                <th style={{ minWidth: 150, whiteSpace: "nowrap" }}>Agent</th>
                <th style={{ minWidth: 110, whiteSpace: "nowrap" }}>Event</th>
                <th style={{ minWidth: 260 }}>Summary</th>
                <th style={{ minWidth: 96, whiteSpace: "nowrap" }}>Rollback</th>
              </tr>
            </thead>
            <tbody>
              {visible.map((ev) => (
                <tr key={ev.event_id}>
                  <td className="mono" style={{ fontSize: 11, color: "var(--text-muted)", whiteSpace: "nowrap" }}>
                    {ev.recorded_at.slice(0, 19).replace("T", " ")}
                  </td>
                  <td className="mono" style={{ fontSize: 11.5, fontWeight: 600, color: "var(--deep-space-blue)", whiteSpace: "nowrap" }}>
                    {ev.agent_id}
                  </td>
                  <td style={{ whiteSpace: "nowrap" }}>
                    <span className="pill-badge pill-neutral">{ev.kind}</span>
                  </td>
                  <td style={{ fontSize: 12.5, overflowWrap: "break-word", wordBreak: "break-word" }}>{ev.summary}</td>
                  <td>
                    {editMode && ev.episode_id && ev.kind === "EPISODE" && (
                      <button
                        type="button"
                        className="btn"
                        disabled={busyId === ev.event_id}
                        onClick={async () => {
                          if (!ev.episode_id) return;
                          setBusyId(ev.event_id);
                          try {
                            await api.retract(ev.episode_id, "Rolled back from Multi-Agent Activity Ledger");
                            setMsg(`Rolled back episode ${ev.episode_id.slice(0, 10)}`);
                            onMutated();
                          } finally {
                            setBusyId(null);
                          }
                        }}
                      >
                        <RotateCcw size={12} />
                        <span>Undo</span>
                      </button>
                    )}
                  </td>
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
