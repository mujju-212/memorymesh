import { Check, Cloud, Copy, KeyRound, Laptop, LogOut, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";

interface TokenItem {
  id: string;
  label: string;
  token_prefix: string;
  created_at: string;
  last_used_at?: string | null;
}

export function SyncSettingsView({ sessionEmail, onSignOut }: { sessionEmail?: string | null; onSignOut?: () => void } = {}) {
  const [modeInfo, setModeInfo] = useState<{ mode: string; auth_required: boolean; db_path?: string } | null>(null);
  const [tokens, setTokens] = useState<TokenItem[]>([]);
  const [label, setLabel] = useState("My Laptop");
  const [newToken, setNewToken] = useState<string | null>(null);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = async () => {
    try {
      const m = await api.mode();
      setModeInfo(m);
      const t = await api.listTokens();
      setTokens(t.tokens as unknown as TokenItem[]);
    } catch {
      // ignore
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const createToken = async () => {
    setBusy(true);
    try {
      const res = await api.createToken(label.trim() || "Laptop");
      setNewToken(String(res.token || ""));
      await load();
    } finally {
      setBusy(false);
    }
  };

  const revoke = async (id: string) => {
    setBusy(true);
    try {
      await api.revokeToken(id);
      await load();
    } finally {
      setBusy(false);
    }
  };

  const copy = (key: string, val: string) => {
    navigator.clipboard?.writeText(val);
    setCopiedKey(key);
    setTimeout(() => setCopiedKey(null), 1600);
  };

  const rawOrigin = typeof window !== "undefined" ? window.location.origin : "";
  const origin = rawOrigin && rawOrigin !== "null" ? rawOrigin : "https://your-app.vercel.app";
  const connectSnippet = `memorymesh cloud login ${origin} ${newToken || "mm_tok_YOUR_SECRET_TOKEN"}
memorymesh setup antigravity --global
memorymesh setup claude-code --global
memorymesh cloud sync`;

  return (
    <div className="stage-scroll blueprint-grid">
      <div style={{ maxWidth: 960 }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12, marginBottom: 18 }}>
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <Cloud size={20} style={{ color: "var(--cerulean)" }} />
              <h1 style={{ margin: 0, fontSize: 21, letterSpacing: "-0.02em" }}>Connect &amp; Cloud Sync</h1>
            </div>
            <p style={{ margin: "2px 0 0", fontSize: 13.5, color: "var(--text-secondary)" }}>
              Generate personal sync tokens to link Antigravity, Claude Code, Cursor, and Codex across multiple machines.
            </p>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
            <span className="pill-badge pill-ACTIVE">
              <ShieldCheck size={12} /> {modeInfo?.mode === "cloud" ? "Cloud Mode (Supabase)" : "Local Mode (~/.memorymesh)"}
            </span>
            {modeInfo?.mode === "cloud" && onSignOut && (
              <button type="button" className="btn" onClick={onSignOut} title={sessionEmail || "Signed in"}>
                <LogOut size={13} /> Sign Out
              </button>
            )}
          </div>
        </div>

        {/* Token Generator Card */}
        <section className="bracket-card" style={{ padding: 20, marginBottom: 18, borderRadius: 10 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
            <KeyRound size={16} style={{ color: "var(--cerulean)" }} /> Personal Sync Token (mm_tok_...)
          </div>
          <p style={{ margin: "0 0 12px", fontSize: 13, color: "var(--text-secondary)" }}>
            Each laptop gets its own revocable token. Only its SHA-256 hash is stored; copy the raw token once upon creation.
          </p>

          <div style={{ display: "flex", gap: 10, marginBottom: 14 }}>
            <input
              value={label}
              onChange={(e) => setLabel(e.target.value)}
              placeholder="Device label (e.g. MacBook Pro, Office PC)"
              className="input-ctl"
              style={{ flex: 1, maxWidth: 320 }}
            />
            <button type="button" className="btn btn-primary" disabled={busy} onClick={createToken}>
              <Plus size={14} /> Generate Token
            </button>
          </div>

          {newToken && (
            <div style={{ padding: 14, borderRadius: 8, background: "#171717", color: "#eef2ff", marginBottom: 14 }}>
              <div className="mono" style={{ fontSize: 11, color: "#a5b4fc", marginBottom: 6 }}>
                NEW SECRET TOKEN (COPY NOW — SHOWN ONLY ONCE)
              </div>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10 }}>
                <code className="mono" style={{ fontSize: 12.5, wordBreak: "break-all" }}>{newToken}</code>
                <button
                  type="button"
                  onClick={() => copy("tok", newToken)}
                  style={{ background: "#4338ca", color: "#171717", border: "none", borderRadius: 5, padding: "5px 10px", fontWeight: 700, fontSize: 11.5, cursor: "pointer", display: "inline-flex", alignItems: "center", gap: 4, flexShrink: 0 }}
                >
                  {copiedKey === "tok" ? <Check size={12} /> : <Copy size={12} />} {copiedKey === "tok" ? "Copied" : "Copy"}
                </button>
              </div>
            </div>
          )}

          {/* One-Click Machine Connect Snippet */}
          <div style={{ background: "var(--bg-subtle)", border: "1px dashed var(--border-cerulean)", borderRadius: 8, padding: 14 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 8, marginBottom: 8 }}>
              <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", fontWeight: 700 }}>
                CONNECT ANY LAPTOP &amp; HARNESS (1-TIME SETUP)
              </div>
              <button
                type="button"
                onClick={() => copy("cmd", connectSnippet)}
                className="btn"
                style={{ whiteSpace: "nowrap", flexShrink: 0 }}
              >
                {copiedKey === "cmd" ? <Check size={12} /> : <Copy size={12} />} {copiedKey === "cmd" ? "Copied" : "Copy Commands"}
              </button>
            </div>
            <pre className="mono" style={{ margin: 0, fontSize: 12, color: "var(--ink-black)", overflowX: "auto", lineHeight: 1.6 }}>
              {connectSnippet}
            </pre>
          </div>
        </section>

        {/* Active Tokens / Connected Machines */}
        <section className="bracket-card" style={{ padding: 20, borderRadius: 10 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 12 }}>
            <Laptop size={16} style={{ color: "var(--cerulean)" }} /> Connected Devices &amp; Active Tokens ({tokens.length})
          </div>
          {tokens.length === 0 ? (
            <div style={{ fontSize: 13, color: "var(--text-muted)" }}>
              No sync tokens generated yet. Click <strong>Generate Token</strong> above to link your first machine.
            </div>
          ) : (
            <table className="data-table">
              <thead>
                <tr>
                  <th>Device Label</th>
                  <th>Token Prefix</th>
                  <th>Created</th>
                  <th>Last Synced</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {tokens.map((t) => (
                  <tr key={t.id}>
                    <td style={{ fontWeight: 600 }}>{t.label}</td>
                    <td className="mono" style={{ fontSize: 12 }}>{t.token_prefix}…</td>
                    <td className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>{t.created_at.slice(0, 19).replace("T", " ")}</td>
                    <td className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                      {t.last_used_at ? t.last_used_at.slice(0, 19).replace("T", " ") : "Never"}
                    </td>
                    <td style={{ textAlign: "right" }}>
                      <button
                        type="button"
                        className="btn"
                        disabled={busy}
                        onClick={() => revoke(t.id)}
                        style={{ color: "#991b1b", borderColor: "rgba(185,28,28,0.3)" }}
                      >
                        <Trash2 size={12} /> Revoke
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>
      </div>
    </div>
  );
}
