import {
  Activity,
  BookOpen,
  Check,
  Clock,
  Cloud,
  Copy,
  Database,
  GitBranch,
  Network,
  History,
  Scale,
  ShieldAlert,
} from "lucide-react";
import { useState } from "react";
import type { ViewMode } from "../../types/memory";

interface SideNavProps {
  mode: ViewMode;
  onSelectMode: (m: ViewMode) => void;
  clusters: { name: string; count: number }[];
  selectedCluster: string | null;
  onSelectCluster: (c: string | null) => void;
  disputesCount: number;
  workspaceRoot?: string | null;
  openMobile: boolean;
  onCloseMobile: () => void;
}

const MODES: { id: ViewMode; label: string; icon: typeof Network }[] = [
  { id: "graph", label: "Graph Explorer", icon: Network },
  { id: "wiki", label: "Knowledge Wiki", icon: BookOpen },
  { id: "vault", label: "Memory Vault", icon: Database },
  { id: "timeline", label: "Time Travel", icon: Clock },
  { id: "codegraph", label: "Code & Impact", icon: GitBranch },
  { id: "verify", label: "Health & Verify", icon: Activity },
  { id: "disputes", label: "Disputes & Queue", icon: ShieldAlert },
  { id: "playground", label: "Compare Live", icon: Scale },
  { id: "activity", label: "Agent Ledger", icon: History },
  { id: "sync", label: "Connect & Sync", icon: Cloud },
];

export function SideNav({
  mode,
  onSelectMode,
  clusters,
  selectedCluster,
  onSelectCluster,
  disputesCount,
  workspaceRoot,
  openMobile,
  onCloseMobile,
}: SideNavProps) {
  const [copied, setCopied] = useState(false);

  const copyMcpCmd = () => {
    navigator.clipboard?.writeText("memorymesh setup antigravity --global");
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };

  return (
    <aside className="siderail" data-open={openMobile} aria-label="Workspace navigation">
      <div>
        <p className="rail-label">[views]</p>
        <div className="mode-list" role="tablist" aria-orientation="vertical">
          {MODES.map((m) => {
            const Icon = m.icon;
            const active = mode === m.id;
            return (
              <button
                key={m.id}
                type="button"
                role="tab"
                aria-selected={active}
                className="mode-btn"
                onClick={() => {
                  onSelectMode(m.id);
                  onCloseMobile();
                }}
              >
                <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                  <Icon size={15} />
                  <span>{m.label}</span>
                </span>
                {m.id === "disputes" && disputesCount > 0 && (
                  <span className="pill-badge pill-DISPUTED">{disputesCount}</span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {clusters.length > 0 && (
        <div className="clusters-scroll">
          <p className="rail-label">[clusters ({clusters.length})]</p>
          <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
            <button
              type="button"
              className="cluster-btn"
              data-selected={selectedCluster === null}
              onClick={() => onSelectCluster(null)}
            >
              <span>All clusters</span>
              <span className="mono">{clusters.reduce((a, b) => a + b.count, 0)}</span>
            </button>
            {clusters.map((c) => (
              <button
                key={c.name}
                type="button"
                className="cluster-btn"
                data-selected={selectedCluster === c.name}
                onClick={() => {
                  onSelectCluster(selectedCluster === c.name ? null : c.name);
                  if (mode !== "graph") onSelectMode("graph");
                }}
              >
                <span className="mono" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                  {c.name}
                </span>
                <span className="mono">{c.count}</span>
              </button>
            ))}
          </div>
        </div>
      )}

      <div
        className="bracket-card corner-marks"
        style={{ padding: 8, borderRadius: "var(--radius-sm)", marginTop: "auto", flexShrink: 0 }}
      >
        <div className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", marginBottom: 4 }}>
          local mcp connect
        </div>
        {workspaceRoot && (
          <div
            className="mono"
            style={{
              fontSize: 10,
              color: "var(--text-muted)",
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
              marginBottom: 6,
            }}
            title={workspaceRoot}
          >
            {workspaceRoot}
          </div>
        )}
        <button
          type="button"
          className="btn"
          style={{ width: "100%", justifyContent: "space-between", gap: 6, padding: "6px 8px" }}
          onClick={copyMcpCmd}
          title="Copy: memorymesh setup antigravity --global"
        >
          <span className="mono" style={{ fontSize: 10, letterSpacing: "-0.02em", whiteSpace: "nowrap" }}>
            {copied ? "Copied!" : "memorymesh setup --global"}
          </span>
          {copied ? <Check size={12} style={{ flexShrink: 0 }} /> : <Copy size={12} style={{ flexShrink: 0 }} />}
        </button>
      </div>
    </aside>
  );
}
