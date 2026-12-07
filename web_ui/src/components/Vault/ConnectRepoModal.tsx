import { FolderGit2, GitBranch, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";

export interface ConnectRepoModalProps {
  open: boolean;
  isCloud?: boolean;
  onClose: () => void;
  onSuccess: () => void;
}

export function ConnectRepoModal({ open, isCloud = false, onClose, onSuccess }: ConnectRepoModalProps) {
  const [repoInput, setRepoInput] = useState("");
  const [branch, setBranch] = useState("");
  const [githubToken, setGithubToken] = useState("");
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
    if (!repoInput.trim()) return;
    setBusy(true);
    setStatus(null);
    try {
      const payload = isCloud
        ? {
            repo_url: repoInput.trim(),
            branch: branch.trim() || undefined,
            github_token: githubToken.trim() || undefined,
            name: name.trim() || undefined,
          }
        : {
            path: repoInput.trim(),
            name: name.trim() || undefined,
          };
      const res = await api.connectProject(payload);
      const histMsg =
        (res.commits_replayed ?? 0) > 0
          ? `, replayed ${res.commits_replayed} commits (${res.historical_transitions ?? 0} historical transitions)`
          : "";
      const llmMsg = (res.llm_claims ?? 0) > 0 ? `, +${res.llm_claims} LLM-extracted doc facts` : "";
      setStatus(
        `Connected '${res.project_id}': scanned ${res.files_scanned} files, stored ${res.claims_stored} claims${histMsg}${llmMsg}.`
      );
      onSuccess();
      setTimeout(() => {
        setRepoInput("");
        setBranch("");
        setGithubToken("");
        setName("");
        setStatus(null);
        onClose();
      }, 1100);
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
      aria-label={isCloud ? "Connect GitHub repository" : "Connect local repository"}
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
            {isCloud ? <GitBranch size={18} style={{ color: "var(--fresh-sky)" }} /> : <FolderGit2 size={18} style={{ color: "var(--fresh-sky)" }} />}
            {isCloud ? "Connect GitHub Repository" : "Connect Local Repository"}
          </div>
          <button onClick={onClose} style={{ background: "none", border: "none", cursor: "pointer" }} aria-label="Close">
            <X size={18} />
          </button>
        </div>

        <p style={{ margin: "0 0 14px", fontSize: 13, color: "var(--text-secondary)" }}>
          {isCloud
            ? "Paste a GitHub repository URL or owner/repo. MemoryMesh Cloud fetches a snapshot, indexes its configuration and docs, and syncs the claims to your account."
            : "Point MemoryMesh at any local folder on your machine. It indexes structure, configuration, and Python AST imports completely offline—no cloud upload."}
        </p>

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          <label style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
            {isCloud ? "GitHub Repository URL or owner/repo" : "Local Folder Path"}
            <input
              value={repoInput}
              onChange={(e) => setRepoInput(e.target.value)}
              placeholder={isCloud ? "https://github.com/owner/repo or owner/repo" : "/path/to/your/project"}
              className="mono"
              style={{ width: "100%", marginTop: 4, padding: "8px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
            />
          </label>
          {isCloud && (
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
              <label style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
                Branch (optional)
                <input
                  value={branch}
                  onChange={(e) => setBranch(e.target.value)}
                  placeholder="Default branch"
                  className="mono"
                  style={{ width: "100%", marginTop: 4, padding: "8px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
                />
              </label>
              <label style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
                Project Name (optional)
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Defaults to repo name"
                  style={{ width: "100%", marginTop: 4, padding: "8px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
                />
              </label>
            </div>
          )}
          {!isCloud && (
            <label style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
              Project Name (optional)
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="Defaults to folder name"
                style={{ width: "100%", marginTop: 4, padding: "8px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
              />
            </label>
          )}
          {isCloud && (
            <label style={{ fontSize: 12, fontWeight: 600, color: "var(--deep-space-blue)" }}>
              GitHub Token (optional — private repos only, not stored)
              <input
                type="password"
                value={githubToken}
                onChange={(e) => setGithubToken(e.target.value)}
                placeholder="ghp_... (leave blank for public repos)"
                className="mono"
                style={{ width: "100%", marginTop: 4, padding: "8px 10px", border: "1px solid var(--border-solid)", borderRadius: 6 }}
              />
            </label>
          )}
        </div>

        {status && (
          <div className="mono" style={{ marginTop: 12, fontSize: 12, color: status.startsWith("Error") ? "#991b1b" : "var(--cerulean)" }}>
            {status}
          </div>
        )}

        <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 18 }}>
          <button
            type="button"
            onClick={onClose}
            className="btn"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={submit}
            disabled={busy || !repoInput.trim()}
            className="btn btn-primary"
            style={{
              cursor: busy ? "wait" : "pointer",
            }}
          >
            {busy ? "Scanning & Indexing…" : isCloud ? "Connect & Index GitHub Repo" : "Connect & Index Repo"}
          </button>
        </div>
      </div>
    </div>
  );
}
