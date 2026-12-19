import { AlertTriangle, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";

interface RememberModalProps {
  open: boolean;
  project: string | null;
  onClose: () => void;
  onSaved: () => void;
}

export function RememberModal({ open, project, onClose, onSaved }: RememberModalProps) {
  const [subject, setSubject] = useState("");
  const [predicate, setPredicate] = useState("architecture_note");
  const [value, setValue] = useState("");
  const [quote, setQuote] = useState("");
  const [sourceClass, setSourceClass] = useState("AUTHORITATIVE_USER");
  const [contextJson, setContextJson] = useState("");
  const [ttlDays, setTtlDays] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [resultNote, setResultNote] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    setResultNote(null);
    try {
      const ctx = contextJson.trim() ? JSON.parse(contextJson) : undefined;
      const parsedTtl = ttlDays.trim() ? Number(ttlDays.trim()) : NaN;
      const hasValidTtl = Number.isInteger(parsedTtl) && parsedTtl > 0;
      const res = await api.remember({
        subject,
        predicate,
        value,
        quote,
        source_class: sourceClass,
        context: ctx,
        project,
        ...(hasValidTtl ? { ttl_days: parsedTtl } : {}),
      });
      if (res.injection_detected) {
        setResultNote(
          `Prompt injection pattern detected (${(res.injection_rules as string[]).join(", ")}). Claim was stored as QUARANTINED.`
        );
      } else {
        setTtlDays("");
        onSaved();
        onClose();
      }
    } catch (ex) {
      setErr(String(ex));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="Remember new fact"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="modal-panel corner-marks">
        <div className="drawer-header">
          <span style={{ fontWeight: 600 }}>Record Durable Fact</span>
          <button type="button" className="btn" style={{ padding: "3px 6px" }} onClick={onClose} aria-label="Close modal">
            <X size={14} />
          </button>
        </div>

        <form onSubmit={submit} style={{ padding: 16, display: "flex", flexDirection: "column", gap: 10 }}>
          {err && <div className="pill-badge pill-REJECTED">{err}</div>}
          {resultNote && (
            <div className="pill-badge pill-QUARANTINED" style={{ whiteSpace: "normal" }}>
              <AlertTriangle size={14} /> {resultNote}
            </div>
          )}

          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="mono" style={{ fontSize: 11 }}>Subject {project ? `(auto-prefixed with project:${project}/ if bare)` : ""}</span>
            <input className="input-ctl" required value={subject} onChange={(e) => setSubject(e.target.value)} placeholder="e.g. auth-service or core/engine.py" />
          </label>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="mono" style={{ fontSize: 11 }}>Predicate</span>
              <input className="input-ctl mono" required value={predicate} onChange={(e) => setPredicate(e.target.value)} />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="mono" style={{ fontSize: 11 }}>Source Class</span>
              <select className="select-ctl mono" value={sourceClass} onChange={(e) => setSourceClass(e.target.value)}>
                <option value="AUTHORITATIVE_USER">AUTHORITATIVE_USER</option>
                <option value="DOCUMENT">DOCUMENT</option>
                <option value="VERIFIED_TOOL">VERIFIED_TOOL</option>
                <option value="AGENT_INFERRED">AGENT_INFERRED</option>
              </select>
            </label>
          </div>

          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="mono" style={{ fontSize: 11 }}>Value</span>
            <input className="input-ctl" required value={value} onChange={(e) => setValue(e.target.value)} placeholder="e.g. PostgreSQL 16 with WAL enabled" />
          </label>

          <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            <span className="mono" style={{ fontSize: 11 }}>Verbatim Evidence Quote</span>
            <textarea className="textarea-ctl mono" required rows={3} value={quote} onChange={(e) => setQuote(e.target.value)} placeholder="Exact source snippet supporting this claim..." />
          </label>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 160px", gap: 10 }}>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="mono" style={{ fontSize: 11 }}>Context JSON (optional)</span>
              <input className="input-ctl mono" value={contextJson} onChange={(e) => setContextJson(e.target.value)} placeholder='{"env": "prod"}' />
            </label>
            <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
              <span className="mono" style={{ fontSize: 11 }}>TTL (days)</span>
              <input
                type="number"
                min={1}
                step={1}
                className="input-ctl mono"
                value={ttlDays}
                onChange={(e) => setTtlDays(e.target.value)}
                placeholder="Optional (e.g. 7)"
              />
            </label>
          </div>

          <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 6 }}>
            <button type="button" className="btn" onClick={onClose}>Cancel</button>
            <button type="submit" className="btn btn-primary" disabled={busy}>
              {busy ? "Evaluating..." : "Commit Claim"}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
