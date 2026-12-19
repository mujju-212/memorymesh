import { AlertTriangle, FolderGit2, Home, Lock, Menu, MessageSquarePlus, Network, Plus, RefreshCw, ShieldCheck, Unlock } from "lucide-react";
import type { OverviewResponse } from "../../types/memory";

interface TopBarProps {
  overview: OverviewResponse | null;
  selectedProject: string | null;
  onSelectProject: (pid: string | null) => void;
  editMode: boolean;
  onToggleEditMode: () => void;
  onOpenRemember: () => void;
  onOpenIngest?: () => void;
  onOpenConnectRepo?: () => void;
  onRefresh: () => void;
  onToggleRail: () => void;
  onOpenLanding?: () => void;
  loading: boolean;
}

export function TopBar({
  overview,
  selectedProject,
  onSelectProject,
  editMode,
  onToggleEditMode,
  onOpenRemember,
  onOpenIngest,
  onOpenConnectRepo,
  onRefresh,
  onToggleRail,
  onOpenLanding,
  loading,
}: TopBarProps) {
  const counts = overview?.counts;
  const projects = overview?.projects ?? [];

  return (
    <header className="topbar">
      <div className="topbar-left">
        <button
          type="button"
          className="btn mobile-only"
          onClick={onToggleRail}
          aria-label="Toggle navigation sidebar"
        >
          <Menu size={16} />
        </button>

        {onOpenLanding ? (
          <button
            type="button"
            className="brand"
            onClick={onOpenLanding}
            title="Return to MemoryMesh Landing Page"
            style={{ background: "none", border: "none", padding: 0, cursor: "pointer", font: "inherit" }}
          >
            <span className="brand-mark" aria-hidden="true">
              <Network size={15} />
            </span>
            <span>MemoryMesh</span>
            {overview?.workspace_id && (
              <span className="pill-badge pill-neutral workspace-badge">{overview.workspace_id}</span>
            )}
          </button>
        ) : (
          <div className="brand">
            <span className="brand-mark" aria-hidden="true">
              <Network size={15} />
            </span>
            <span>MemoryMesh</span>
            {overview?.workspace_id && (
              <span className="pill-badge pill-neutral workspace-badge">{overview.workspace_id}</span>
            )}
          </div>
        )}

        {onOpenLanding && (
          <button
            type="button"
            className="btn"
            onClick={onOpenLanding}
            title="Return to MemoryMesh Overview & Benchmarks"
          >
            <Home size={13} />
            <span>Overview</span>
          </button>
        )}

        {projects.length > 0 && (
          <label style={{ display: "inline-flex", alignItems: "center", gap: 5, flexShrink: 0, whiteSpace: "nowrap" }}>
            <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
              project
            </span>
            <select
              aria-label="Active project"
              className="select-ctl mono"
              value={selectedProject ?? ""}
              onChange={(e) => onSelectProject(e.target.value || null)}
            >
              <option value="">All projects</option>
              {projects.map((p) => (
                <option key={p.project_id} value={p.project_id}>
                  {p.project_id}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>

      <div className="topbar-metrics">
        <span className="pill-badge pill-neutral">{counts?.events ?? 0} {(counts?.events ?? 0) === 1 ? "event" : "events"}</span>
        <span className="pill-badge pill-ACTIVE">{counts?.facts ?? 0} {(counts?.facts ?? 0) === 1 ? "fact" : "facts"}</span>
        <span className="pill-badge pill-neutral">{counts?.code_nodes ?? 0} {(counts?.code_nodes ?? 0) === 1 ? "code node" : "code nodes"}</span>
        <span className="pill-badge pill-neutral">{counts?.vectors ?? 0} {(counts?.vectors ?? 0) === 1 ? "vec" : "vecs"}</span>
        {(counts?.disputes ?? 0) > 0 ? (
          <span className="pill-badge pill-DISPUTED">
            <AlertTriangle size={11} /> {counts?.disputes} {(counts?.disputes ?? 0) === 1 ? "dispute" : "disputes"}
          </span>
        ) : (
          <span className="pill-badge pill-ACTIVE">
            <ShieldCheck size={11} /> synced
          </span>
        )}
      </div>

      <div className="topbar-right">
        <button
          type="button"
          className={editMode ? "btn btn-sky" : "btn"}
          onClick={onToggleEditMode}
          aria-pressed={editMode}
          title="Toggle write actions (Remember, Resolve Dispute, Retract, Rebuild)"
        >
          {editMode ? <Unlock size={14} /> : <Lock size={14} />}
          <span>{editMode ? "Edit On" : "Inspector"}</span>
        </button>

        {onOpenConnectRepo && (
          <button
            type="button"
            className="btn"
            onClick={onOpenConnectRepo}
            title="Connect and index a local repository"
          >
            <FolderGit2 size={14} />
            <span>Connect Repo</span>
          </button>
        )}

        {onOpenIngest && (
          <button
            type="button"
            className="btn btn-sky"
            onClick={onOpenIngest}
            title="Ingest a conversation or JSONL transcript"
          >
            <MessageSquarePlus size={14} />
            <span>Ingest Chat</span>
          </button>
        )}

        <button
          type="button"
          className="btn btn-primary"
          onClick={onOpenRemember}
          disabled={!editMode}
          title={editMode ? "Record a new fact" : "Enable Edit On to commit facts"}
        >
          <Plus size={14} />
          <span>Remember</span>
        </button>

        <button
          type="button"
          className="btn"
          onClick={onRefresh}
          aria-label="Refresh data"
        >
          <RefreshCw size={14} className={loading ? "spin" : undefined} />
        </button>
      </div>
    </header>
  );
}
