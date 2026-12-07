import { FolderGit2, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";

export interface ConnectRepoModalProps {
  open: boolean;
  onClose: () => void;
  onSuccess: () => void;
}

export function ConnectRepoModal({ open, onClose, onSuccess }: ConnectRepoModalProps) {
  const [repoPath, setRepoPath] = useState("");
  const [name, setName] = useState("");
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
    if (!repoPath.trim()) return;
    setBusy(true);
    setStatus(null);
    try {
      const res = await api.connectProject({ path: repoPath.trim(), name: name.trim() || undefined });
      const histMsg =
        (res.commits_replayed ?? 0) > 0
          ? `, replayed ${res.commits_replayed} commits (${res.historical_transitions ?? 0} historical transitions)`
          : "";
      setStatus(
        `Connected '${res.project_id}': scanned ${res.files_scanned} files, stored ${res.claims_stored} claims${histMsg}.`
      );
      onSuccess();
      setTimeout(() => {
        setRepoPath("");
        setName("");
        setStatus(null);
        onClose();
      }, 1000);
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
      aria-label="Connect local repository"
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
        style={{ width: "100%", maxWidth: 520, padding: 24, borderRadius: "var(--radius-lg)", boxShadow: "var(--shadow-float)" }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
          <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, fontSize: 16, color: "var(--deep-space-blue)" }}>
            <FolderGit2 size={18} style={{ color: "var(--fresh-sky)" }} /> Connect Local Repository
          </div>
          <button onClick={onClose} style={{ background: "none", border: "none", cursor: "pointer" }} aria-label="Close">
            <X size={18} />
          </button>
        </div>

        <p style={{ margin: "0 0 14px", fontSize: 13, color: "var(--text-secondary)" }}>
          Point MemoryMesh at any local folder on your machine. It indexes structure, configuration, and Python AST
          imports completely offline—no cloud upload.
        </p>

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <label style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
            Local Folder Path
            <input
              value={repoPath}
              onChange={(e) => setRepoPath(e.target.value)}
              placeholder="/path/to/your/project"
              className="mono"
              style={{ width: "100%", marginTop: 4, padding: "8px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
            />
          </label>
          <label style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
            Project Name (optional)
            <input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Defaults to folder name"
              style={{ width: "100%", marginTop: 4, padding: "8px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
            />
          </label>
        </div>

        {status && (
          <div className="mono" style={{ marginTop: 12, fontSize: 12, color: status.startsWith("Error") ? "#991b1b" : "var(--cerulean)" }}>
            {status}
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 18 }}>
          <button
            onClick={onClose}
            style={{ padding: "8px 14px", borderRadius: 6, border: "1px solid var(--border-solid)", background: "var(--white)", cursor: "pointer" }}
          >
            Cancel
          </button>
          <button
            onClick={submit}
            disabled={busy || !repoPath.trim()}
            style={{
              padding: "8px 16px",
              borderRadius: 6,
              border: "none",
              background: "var(--deep-space-blue)",
              color: "var(--white)",
              fontWeight: 600,
              cursor: busy ? "wait" : "pointer",
              opacity: busy || !repoPath.trim() ? 0.6 : 1,
            }}
          >
            {busy ? "Scanning & Building Graph…" : "Connect & Index Repo"}
          </button>
        </div>
      </div>
    </div>
  );
}
