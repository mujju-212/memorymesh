import { MessageSquarePlus, Sparkles, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";

export interface IngestModalProps {
  open: boolean;
  onClose: () => void;
  onSuccess: () => void;
}

const SAMPLE_CAMPUSCONNECT = `{"role": "USER", "source_id": "eng-alice", "source_class": "AUTHORITATIVE_USER", "occurred_at": "2026-03-01T10:00:00Z", "text": "We are building CampusConnect. The production backend currently uses Flask and the database is PostgreSQL."}
{"role": "USER", "source_id": "eng-alice", "source_class": "AUTHORITATIVE_USER", "occurred_at": "2026-03-02T10:00:00Z", "text": "I think we should migrate the backend to FastAPI because we need asynchronous APIs."}
{"role": "USER", "source_id": "eng-alice", "source_class": "AUTHORITATIVE_USER", "occurred_at": "2026-03-03T10:00:00Z", "text": "We have decided to migrate from Flask to FastAPI, but the migration is not complete."}
{"role": "TOOL_OUTPUT", "source_id": "ci-deploy-bot", "source_class": "VERIFIED_TOOL", "occurred_at": "2026-03-05T10:00:00Z", "text": "The migration is complete. Production now uses FastAPI."}
{"role": "DOCUMENT", "source_id": "old-arch-doc", "source_class": "DOCUMENT", "occurred_at": "2026-03-06T10:00:00Z", "text": "CampusConnect production backend: Flask."}`;

export function IngestModal({ open, onClose, onSuccess }: IngestModalProps) {
  const [text, setText] = useState("");
  const [sourceId, setSourceId] = useState("eng-alice");
  const [sourceClass, setSourceClass] = useState("AUTHORITATIVE_USER");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const submit = async () => {
    if (!text.trim()) return;
    setBusy(true);
    setStatus(null);
    try {
      const res = await api.ingest({ text, source_id: sourceId, source_class: sourceClass });
      setStatus(`Ingested ${res.claims_ingested} claims from ${res.episodes_processed} episode(s).`);
      onSuccess();
      setTimeout(() => {
        setText("");
        setStatus(null);
        onClose();
      }, 900);
    } catch (err) {
      setStatus(`Error: ${String(err)}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="Ingest conversation or transcript"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
      style={{
        position: "fixed",
        inset: 0,
        background: "rgba(0, 23, 31, 0.55)",
        display: "flex",
        alignItems: "center",
        justifyContent: "center",
        zIndex: 1000,
        padding: 16,
      }}
    >
      <div
        className="bracket-card"
        style={{ width: "100%", maxWidth: 640, padding: 24, borderRadius: "var(--radius-lg)", boxShadow: "var(--shadow-float)" }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, fontSize: 16, color: "var(--deep-space-blue)" }}>
            <MessageSquarePlus size={18} style={{ color: "var(--fresh-sky)" }} /> Ingest Conversation / JSONL Transcript
          </div>
          <button onClick={onClose} style={{ background: "none", border: "none", cursor: "pointer" }} aria-label="Close">
            <X size={18} />
          </button>
        </div>

        <p style={{ margin: "0 0 12px", fontSize: 13, color: "var(--text-secondary)" }}>
          Paste plain-English conversation turns or JSONL transcript lines. MemoryMesh extracts entities, proposals,
          decisions, updates, and flags contradictions automatically.
        </p>

        <div style={{ display: "flex", gap: 10, marginBottom: 10 }}>
          <input
            value={sourceId}
            onChange={(e) => setSourceId(e.target.value)}
            placeholder="Source ID (e.g. eng-alice)"
            style={{ flex: 1, padding: "7px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
          />
          <select
            value={sourceClass}
            onChange={(e) => setSourceClass(e.target.value)}
            style={{ padding: "7px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
          >
            <option value="AUTHORITATIVE_USER">AUTHORITATIVE_USER</option>
            <option value="VERIFIED_TOOL">VERIFIED_TOOL</option>
            <option value="DOCUMENT">DOCUMENT</option>
            <option value="UNVERIFIED_CHAT">UNVERIFIED_CHAT</option>
          </select>
          <button
            type="button"
            onClick={() => setText(SAMPLE_CAMPUSCONNECT)}
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 6,
              padding: "7px 12px",
              borderRadius: 6,
              border: "1px solid var(--border-sky)",
              background: "var(--bg-tint-sky)",
              color: "var(--deep-space-blue)",
              fontWeight: 600,
              cursor: "pointer",
              fontSize: 12,
            }}
          >
            <Sparkles size={13} /> Load CampusConnect Demo
          </button>
        </div>

        <textarea
          rows={8}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder="Example: Our backend service currently runs on Flask with PostgreSQL and uses JWT authentication."
          className="mono"
          style={{
            width: "100%",
            padding: 10,
            border: "1px solid var(--border-solid)",
            borderRadius: 6,
            fontSize: 12,
            resize: "vertical",
          }}
        />

        {status && (
          <div className="mono" style={{ marginTop: 10, fontSize: 12, color: status.startsWith("Error") ? "#991b1b" : "var(--cerulean)" }}>
            {status}
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 16 }}>
          <button
            onClick={onClose}
            style={{ padding: "8px 14px", borderRadius: 6, border: "1px solid var(--border-solid)", background: "var(--white)", cursor: "pointer" }}
          >
            Cancel
          </button>
          <button
            onClick={submit}
            disabled={busy || !text.trim()}
            style={{
              padding: "8px 16px",
              borderRadius: 6,
              border: "none",
              background: "var(--deep-space-blue)",
              color: "var(--white)",
              fontWeight: 600,
              cursor: busy ? "wait" : "pointer",
              opacity: busy || !text.trim() ? 0.6 : 1,
            }}
          >
            {busy ? "Extracting & Replaying…" : "Ingest into Memory"}
          </button>
        </div>
      </div>
    </div>
  );
}
