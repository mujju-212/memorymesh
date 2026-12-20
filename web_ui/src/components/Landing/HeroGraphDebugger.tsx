import { ArrowRight, CheckCircle2, Clock, FileCode2, GitCommit, Hash, Search, ShieldAlert } from "lucide-react";
import { type FormEvent, useState } from "react";

export type DebuggerScenarioId = "supersede" | "dispute" | "timetravel" | "codegraph";

interface GraphNodeDef {
  id: string;
  kind: "ENTITY" | "BELIEF" | "SOURCE" | "FILE";
  label: string;
  sublabel: string;
  status: "ACTIVE" | "HISTORICAL" | "DISPUTED" | "SOURCE" | "SERVICE" | "VERIFIED";
  x: number; // percentage 0..100
  y: number; // percentage 0..100
  quote: string;
  validFrom: string;
  validTo: string;
  trustTier: string;
  sourceRef: string;
  hash: string;
}

interface GraphEdgeDef {
  id: string;
  from: string;
  to: string;
  label: string;
  tone: "active" | "historical" | "disputed" | "source";
  dashed?: boolean;
}

interface ScenarioDef {
  id: DebuggerScenarioId;
  label: string;
  query: string;
  latency: string;
  verdictBadge: string;
  verdictTone: "active" | "disputed" | "hist" | "code";
  verdictText: string;
  defaultNodeId: string;
  nodes: GraphNodeDef[];
  edges: GraphEdgeDef[];
}

const SCENARIOS: Record<DebuggerScenarioId, ScenarioDef> = {
  supersede: {
    id: "supersede",
    label: "Supersede",
    query: 'recall("payments-api", "database")',
    latency: "0.8 ms · SQLite WAL",
    verdictBadge: "ACTIVE · 0 stale leaks",
    verdictTone: "active",
    verdictText: "PostgreSQL 17 is active. SQLite was superseded on 2026-03-14 and archived as HISTORICAL.",
    defaultNodeId: "pg17",
    nodes: [
      {
        id: "payments",
        kind: "ENTITY",
        label: "payments-api",
        sublabel: "Service · 14 beliefs",
        status: "SERVICE",
        x: 16,
        y: 46,
        quote: "Core billing & settlement service tracked across Claude Code and Cursor sessions.",
        validFrom: "2026-01-08",
        validTo: "present",
        trustTier: "SYSTEM_OF_RECORD",
        sourceRef: "repo://payments-api",
        hash: "sha256:8f2a9c4e",
      },
      {
        id: "pg17",
        kind: "BELIEF",
        label: "PostgreSQL 17",
        sublabel: "database · active",
        status: "ACTIVE",
        x: 50,
        y: 22,
        quote: "Migrated payments-api to managed PostgreSQL 17 cluster with read replicas.",
        validFrom: "2026-03-14",
        validTo: "present",
        trustTier: "AUTHORITATIVE_USER",
        sourceRef: "PR #418 · claude-code",
        hash: "sha256:4d19e7b1",
      },
      {
        id: "sqlite",
        kind: "BELIEF",
        label: "SQLite",
        sublabel: "superseded · Mar 14",
        status: "HISTORICAL",
        x: 50,
        y: 68,
        quote: "Initial prototype uses local SQLite for fast single-node iteration.",
        validFrom: "2026-01-08",
        validTo: "2026-03-14",
        trustTier: "AUTHORITATIVE_USER",
        sourceRef: "commit 91c4a0f",
        hash: "sha256:1b7c3a82",
      },
      {
        id: "pr418",
        kind: "SOURCE",
        label: "PR #418",
        sublabel: "Verified migration",
        status: "VERIFIED",
        x: 85,
        y: 22,
        quote: "infra/db.ts updated to pg@8.13; SQLite driver removed from production build.",
        validFrom: "2026-03-14",
        validTo: "present",
        trustTier: "VERIFIED_TOOL",
        sourceRef: "git:4a9c2e1",
        hash: "sha256:9c03f21a",
      },
    ],
    edges: [
      { id: "e1", from: "payments", to: "pg17", label: "database", tone: "active" },
      { id: "e2", from: "payments", to: "sqlite", label: "database", tone: "historical", dashed: true },
      { id: "e3", from: "pg17", to: "sqlite", label: "SUPERSEDES", tone: "active" },
      { id: "e4", from: "pr418", to: "pg17", label: "PROVES", tone: "source" },
    ],
  },
  dispute: {
    id: "dispute",
    label: "Dispute",
    query: 'recall("auth-service", "session_ttl")',
    latency: "1.1 ms · abstain=true",
    verdictBadge: "DISPUTED · abstain=true",
    verdictTone: "disputed",
    verdictText: "Abstaining instead of guessing: two equal-trust sources disagree on session_ttl.",
    defaultNodeId: "ttl15",
    nodes: [
      {
        id: "auth",
        kind: "ENTITY",
        label: "auth-service",
        sublabel: "Service · 2 disputes",
        status: "SERVICE",
        x: 16,
        y: 46,
        quote: "OAuth2 & token issuance boundary shared by web and mobile clients.",
        validFrom: "2026-02-11",
        validTo: "present",
        trustTier: "SYSTEM_OF_RECORD",
        sourceRef: "repo://auth-service",
        hash: "sha256:2e6b0f19",
      },
      {
        id: "ttl15",
        kind: "BELIEF",
        label: "session_ttl = 15m",
        sublabel: "Claim A · alice@eng",
        status: "DISPUTED",
        x: 50,
        y: 22,
        quote: "Shorten access token TTL to 15m before SOC2 audit review.",
        validFrom: "2026-04-02",
        validTo: "pending",
        trustTier: "AUTHORITATIVE_USER",
        sourceRef: "slack://#security",
        hash: "sha256:7a41d8c3",
      },
      {
        id: "ttl60",
        kind: "BELIEF",
        label: "session_ttl = 60m",
        sublabel: "Claim B · bob@eng",
        status: "DISPUTED",
        x: 50,
        y: 68,
        quote: "Keep session TTL at 60m until mobile background refresh lands.",
        validFrom: "2026-04-02",
        validTo: "pending",
        trustTier: "AUTHORITATIVE_USER",
        sourceRef: "cursor://session-82",
        hash: "sha256:5c80e2f6",
      },
      {
        id: "queue",
        kind: "SOURCE",
        label: "Dispute Queue",
        sublabel: "Awaiting resolution",
        status: "DISPUTED",
        x: 85,
        y: 46,
        quote: "Both claims surfaced side-by-side in Disputes & Wiki; neither overwrites the other.",
        validFrom: "2026-04-02",
        validTo: "open",
        trustTier: "VERIFIED_TOOL",
        sourceRef: "memorymesh://disputes",
        hash: "sha256:f19a3d04",
      },
    ],
    edges: [
      { id: "d1", from: "auth", to: "ttl15", label: "session_ttl", tone: "disputed" },
      { id: "d2", from: "auth", to: "ttl60", label: "session_ttl", tone: "disputed" },
      { id: "d3", from: "ttl15", to: "ttl60", label: "CONTRADICTS", tone: "disputed", dashed: true },
      { id: "d4", from: "ttl15", to: "queue", label: "ESCALATES", tone: "disputed" },
    ],
  },
  timetravel: {
    id: "timetravel",
    label: "Time Travel",
    query: 'recall("payments-api", "database", as_of="2026-02-01")',
    latency: "0.9 ms · bi-temporal",
    verdictBadge: "as_of 2026-02-01",
    verdictTone: "hist",
    verdictText: "Replayed event log at 2026-02-01: SQLite was active; March Postgres migration excluded.",
    defaultNodeId: "tt-sqlite",
    nodes: [
      {
        id: "tt-payments",
        kind: "ENTITY",
        label: "payments-api",
        sublabel: "Snapshot · Feb 1, 2026",
        status: "SERVICE",
        x: 16,
        y: 46,
        quote: "Deterministic replay filters events with valid_from <= 2026-02-01.",
        validFrom: "2026-01-08",
        validTo: "2026-02-01",
        trustTier: "SYSTEM_OF_RECORD",
        sourceRef: "replay://2026-02-01",
        hash: "sha256:3e91a70c",
      },
      {
        id: "tt-sqlite",
        kind: "BELIEF",
        label: "SQLite",
        sublabel: "ACTIVE on 2026-02-01",
        status: "ACTIVE",
        x: 50,
        y: 22,
        quote: "Initial prototype uses local SQLite for fast single-node iteration.",
        validFrom: "2026-01-08",
        validTo: "2026-03-14",
        trustTier: "AUTHORITATIVE_USER",
        sourceRef: "commit 91c4a0f",
        hash: "sha256:1b7c3a82",
      },
      {
        id: "tt-pg17",
        kind: "BELIEF",
        label: "PostgreSQL 17",
        sublabel: "Excluded (future event)",
        status: "HISTORICAL",
        x: 50,
        y: 68,
        quote: "Recorded on 2026-03-14 — invisible to as_of='2026-02-01' time-travel queries.",
        validFrom: "2026-03-14",
        validTo: "present",
        trustTier: "AUTHORITATIVE_USER",
        sourceRef: "PR #418 (excluded)",
        hash: "sha256:4d19e7b1",
      },
      {
        id: "tt-cursor",
        kind: "SOURCE",
        label: "Event #104",
        sublabel: "Append-only ledger",
        status: "VERIFIED",
        x: 85,
        y: 22,
        quote: "Zero destructive updates: every historical state remains auditable at any timestamp.",
        validFrom: "2026-01-08",
        validTo: "immutable",
        trustTier: "VERIFIED_TOOL",
        sourceRef: "sqlite://events/104",
        hash: "sha256:0a4f9d12",
      },
    ],
    edges: [
      { id: "t1", from: "tt-payments", to: "tt-sqlite", label: "as_of Feb 1", tone: "active" },
      { id: "t2", from: "tt-payments", to: "tt-pg17", label: "future · masked", tone: "historical", dashed: true },
      { id: "t3", from: "tt-cursor", to: "tt-sqlite", label: "RECORDED", tone: "source" },
    ],
  },
  codegraph: {
    id: "codegraph",
    label: "Code Graph",
    query: 'recall("Docu-Chain", "config_setting")',
    latency: "0.7 ms · 0 LLM calls",
    verdictBadge: "INDEXED · Repo + Manifests",
    verdictTone: "code",
    verdictText: "Zero-dependency indexer extracts symbols, package manifests, Dockerfiles, and config constants.",
    defaultNodeId: "cg-chain",
    nodes: [
      {
        id: "cg-repo",
        kind: "ENTITY",
        label: "Docu-Chain",
        sublabel: "Indexed local repo",
        status: "SERVICE",
        x: 16,
        y: 46,
        quote: "Local repository indexed into SQLite with manifest, config, and git-history extraction.",
        validFrom: "2026-12-19",
        validTo: "present",
        trustTier: "VERIFIED_TOOL",
        sourceRef: "init_codebase()",
        hash: "sha256:c41e8b90",
      },
      {
        id: "cg-chain",
        kind: "FILE",
        label: "chainId = 11155111",
        sublabel: "hardhat.config.js",
        status: "ACTIVE",
        x: 50,
        y: 22,
        quote: "Sepolia network chainId: 11155111 extracted directly from hardhat.config.js.",
        validFrom: "2026-12-19",
        validTo: "present",
        trustTier: "VERIFIED_TOOL",
        sourceRef: "hardhat.config.js",
        hash: "sha256:e72b1c40",
      },
      {
        id: "cg-flask",
        kind: "FILE",
        label: "flask == 2.3.3",
        sublabel: "requirements.txt",
        status: "ACTIVE",
        x: 50,
        y: 68,
        quote: "Pinned dependency flask==2.3.3 parsed from requirements.txt with secret scrubbing.",
        validFrom: "2026-12-19",
        validTo: "present",
        trustTier: "VERIFIED_TOOL",
        sourceRef: "backend/requirements.txt",
        hash: "sha256:a90d6e11",
      },
      {
        id: "cg-sol",
        kind: "FILE",
        label: "solidity 0.8.20",
        sublabel: "Compiler config",
        status: "VERIFIED",
        x: 85,
        y: 46,
        quote: "Solidity compiler version 0.8.20 linked to smart contract symbols and deployment scripts.",
        validFrom: "2026-12-19",
        validTo: "present",
        trustTier: "VERIFIED_TOOL",
        sourceRef: "hardhat.config.js",
        hash: "sha256:6b2e9f05",
      },
    ],
    edges: [
      { id: "c1", from: "cg-repo", to: "cg-chain", label: "config_setting", tone: "active" },
      { id: "c2", from: "cg-repo", to: "cg-flask", label: "dependency", tone: "active" },
      { id: "c3", from: "cg-chain", to: "cg-sol", label: "COMPILES_WITH", tone: "source" },
    ],
  },
};

const SCENARIO_ORDER: DebuggerScenarioId[] = ["supersede", "dispute", "timetravel", "codegraph"];

interface HeroGraphDebuggerProps {
  factCount: number;
  disputeCount: number;
  apiOnline: boolean;
  promptPlaceholder: string;
  promptInput: string;
  onPromptChange: (val: string) => void;
  onPromptSubmit: (e: FormEvent) => void;
  onOpenWorkspace: () => void;
}

export function HeroGraphDebugger({
  factCount,
  disputeCount,
  apiOnline,
  promptPlaceholder,
  promptInput,
  onPromptChange,
  onPromptSubmit,
  onOpenWorkspace,
}: HeroGraphDebuggerProps) {
  const [scenarioId, setScenarioId] = useState<DebuggerScenarioId>("supersede");
  const [selectedNodeId, setSelectedNodeId] = useState<string>(SCENARIOS.supersede.defaultNodeId);

  const scenario = SCENARIOS[scenarioId];
  const selectedNode =
    scenario.nodes.find((n) => n.id === selectedNodeId) ??
    scenario.nodes.find((n) => n.id === scenario.defaultNodeId) ??
    scenario.nodes[0];

  const handleSelectScenario = (next: DebuggerScenarioId) => {
    setScenarioId(next);
    setSelectedNodeId(SCENARIOS[next].defaultNodeId);
  };

  // Determine which nodes/edges connect to the currently selected node
  const connectedNodeIds = new Set<string>([selectedNode.id]);
  const connectedEdgeIds = new Set<string>();
  for (const edge of scenario.edges) {
    if (edge.from === selectedNode.id || edge.to === selectedNode.id) {
      connectedEdgeIds.add(edge.id);
      connectedNodeIds.add(edge.from);
      connectedNodeIds.add(edge.to);
    }
  }

  const nodeMap = new Map(scenario.nodes.map((n) => [n.id, n]));

  return (
    <div className="mm-dbg-frame">
      {/* Window Chrome Bar */}
      <div className="mm-dbg-chrome">
        <div className="mm-dbg-chrome-left">
          <div className="mm-dbg-dots" aria-hidden="true">
            <span />
            <span />
            <span />
          </div>
          <span className="mono mm-dbg-path">memorymesh://belief-debugger</span>
          <span className="mono mm-dbg-telemetry">
            <span className="mm-dbg-live-dot" />
            {apiOnline && factCount > 0
              ? `${factCount.toLocaleString()} ${factCount === 1 ? "fact" : "facts"} · ${disputeCount} ${disputeCount === 1 ? "dispute" : "disputes"}`
              : scenario.latency}
          </span>
        </div>

        <div className="mm-dbg-tabs" role="tablist" aria-label="Interactive belief engine scenarios">
          {SCENARIO_ORDER.map((id) => (
            <button
              key={id}
              type="button"
              role="tab"
              aria-selected={scenarioId === id}
              className={`mono mm-dbg-tab${scenarioId === id ? " active" : ""}`}
              onClick={() => handleSelectScenario(id)}
            >
              {SCENARIOS[id].label}
            </button>
          ))}
        </div>
      </div>

      {/* Main Split Stage: 62% Interactive Node Graph / 38% Provenance Inspector */}
      <div className="mm-dbg-body">
        {/* Left: Interactive Light-Mode Architectural Node-Graph Canvas */}
        <div className="mm-dbg-canvas" role="region" aria-label="Interactive belief graph canvas">
          <div className="mm-dbg-canvas-scroll">
            <div className="mm-dbg-stage">
          {/* SVG Orthogonal / Elbow Connectors */}
          <svg
            className="mm-dbg-svg"
            viewBox="0 0 1000 360"
            preserveAspectRatio="none"
            aria-hidden="true"
          >
            <defs>
              <marker id="mm-arrow-active" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="#4338ca" />
              </marker>
              <marker id="mm-arrow-disputed" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="#d97706" />
              </marker>
              <marker id="mm-arrow-source" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
                <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="#1e293b" />
              </marker>
              <marker id="mm-arrow-muted" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                <path d="M 0 1.5 L 8 5 L 0 8.5 z" fill="#64748b" />
              </marker>
            </defs>

            {scenario.edges.map((edge) => {
              const a = nodeMap.get(edge.from);
              const b = nodeMap.get(edge.to);
              if (!a || !b) return null;

              const x1 = a.x * 10;
              const y1 = a.y * 3.6;
              const x2 = b.x * 10;
              const y2 = b.y * 3.6;

              // Orthogonal elbow path trimmed to node borders so directional arrowheads stay visible
              const sameCol = Math.abs(x1 - x2) < 12;
              const midX = (x1 + x2) / 2;
              const padX = 96;
              const padY = 38;
              const tx2 = sameCol ? x2 : x2 > x1 ? x2 - padX : x2 + padX;
              const ty2 = sameCol ? (y2 > y1 ? y2 - padY : y2 + padY) : y2;
              const d = sameCol
                ? `M ${x1} ${y1} L ${tx2} ${ty2}`
                : `M ${x1} ${y1} L ${midX} ${y1} L ${midX} ${ty2} L ${tx2} ${ty2}`;

              const isConnected = connectedEdgeIds.has(edge.id);
              const stroke =
                edge.tone === "disputed"
                  ? isConnected ? "#d97706" : "rgba(217, 119, 6, 0.35)"
                  : edge.tone === "active"
                  ? isConnected ? "#4338ca" : "rgba(67, 56, 202, 0.3)"
                  : edge.tone === "source"
                  ? isConnected ? "#0f172a" : "rgba(15, 23, 42, 0.22)"
                  : "rgba(100, 116, 139, 0.32)";

              const marker =
                edge.tone === "disputed"
                  ? "url(#mm-arrow-disputed)"
                  : edge.tone === "active"
                  ? "url(#mm-arrow-active)"
                  : edge.tone === "source"
                  ? "url(#mm-arrow-source)"
                  : "url(#mm-arrow-muted)";

              return (
                <g key={edge.id}>
                  <path
                    d={d}
                    fill="none"
                    stroke={stroke}
                    strokeWidth={isConnected ? 1.8 : 1.2}
                    strokeDasharray={edge.dashed ? "5 5" : undefined}
                    markerEnd={marker}
                    className="mm-dbg-edge-path"
                  />
                  {isConnected && !edge.dashed && (
                    <path
                      d={d}
                      fill="none"
                      stroke={edge.tone === "disputed" ? "#f59e0b" : "#6366f1"}
                      strokeWidth={2}
                      strokeDasharray="6 22"
                      className="mm-dbg-edge-pulse"
                    />
                  )}
                </g>
              );
            })}
          </svg>

          {/* Edge Mono Labels (HTML layer for razor-sharp typography) */}
          {scenario.edges.map((edge) => {
            const a = nodeMap.get(edge.from);
            const b = nodeMap.get(edge.to);
            if (!a || !b) return null;
            const lx = (a.x + b.x) / 2;
            const ly = (a.y + b.y) / 2;
            const isConnected = connectedEdgeIds.has(edge.id);
            return (
              <span
                key={`lbl-${edge.id}`}
                className={`mono mm-dbg-edge-label tone-${edge.tone}${isConnected ? " active" : ""}`}
                style={{ left: `${lx}%`, top: `${ly}%` }}
              >
                {edge.label}
              </span>
            );
          })}

          {/* Clickable Architectural Node Cards */}
          {scenario.nodes.map((node) => {
            const isSelected = node.id === selectedNode.id;
            const isConnected = connectedNodeIds.has(node.id);
            return (
              <button
                key={node.id}
                type="button"
                className={`mm-dbg-node st-${node.status.toLowerCase()}${isSelected ? " selected" : ""}${!isConnected ? " dimmed" : ""}`}
                style={{ left: `${node.x}%`, top: `${node.y}%` }}
                onClick={() => setSelectedNodeId(node.id)}
                aria-pressed={isSelected}
              >
                <div className="mm-dbg-node-top">
                  <span className="mono mm-dbg-node-kind">{node.kind}</span>
                  <span className={`mono mm-dbg-chip st-${node.status.toLowerCase()}`}>
                    {node.status}
                  </span>
                </div>
                <div className="mm-dbg-node-title">{node.label}</div>
                <div className="mono mm-dbg-node-sub">{node.sublabel}</div>
              </button>
            );
          })}

            </div>
          </div>

          {/* Mobile-Only Vertical Belief-Flow Stack (<= 640px) */}
          <div className="mm-dbg-mobile-flow" aria-label="Interactive belief flow stack">
            {(() => {
              const sourceNode = scenario.id === "supersede" ? scenario.nodes[3] : null;
              const mainNodes =
                scenario.id === "supersede"
                  ? [scenario.nodes[0], scenario.nodes[1], scenario.nodes[2]]
                  : scenario.nodes;
              return mainNodes.map((node, idx) => {
                const isSelected = node.id === selectedNode.id;
                const isConnected = connectedNodeIds.has(node.id);
                const nextNode = mainNodes[idx + 1];
                const directEdge = nextNode
                  ? scenario.edges.find(
                      (e) =>
                        (e.from === node.id && e.to === nextNode.id) ||
                        (e.to === node.id && e.from === nextNode.id)
                    )
                  : undefined;
                const attachProof = scenario.id === "supersede" && node.id === "pg17" && sourceNode;

                return (
                  <div key={`mob-${node.id}`} className="mm-dbg-mob-step">
                    <button
                      type="button"
                      className={`mm-dbg-mob-node st-${node.status.toLowerCase()}${isSelected ? " selected" : ""}${!isConnected ? " dimmed" : ""}`}
                      onClick={() => setSelectedNodeId(node.id)}
                      aria-pressed={isSelected}
                    >
                      <div className="mm-dbg-node-top">
                        <span className="mono mm-dbg-node-kind">{node.kind}</span>
                        <span className={`mono mm-dbg-chip st-${node.status.toLowerCase()}`}>
                          {node.status}
                        </span>
                      </div>
                      <div className="mm-dbg-mob-title">{node.label}</div>
                      <div className="mono mm-dbg-mob-sub">{node.sublabel}</div>
                    </button>

                    {attachProof && (
                      <button
                        type="button"
                        className={`mm-dbg-mob-proof-branch${selectedNode.id === sourceNode.id ? " selected" : ""}`}
                        onClick={() => setSelectedNodeId(sourceNode.id)}
                        aria-pressed={selectedNode.id === sourceNode.id}
                      >
                        <span className="mono mm-dbg-mob-branch-edge">↳ PROVEN BY</span>
                        <span className="mm-dbg-mob-branch-title">{sourceNode.label}</span>
                        <span className="mono mm-dbg-chip st-verified">{sourceNode.status}</span>
                      </button>
                    )}

                    {nextNode && (
                      <div className={`mm-dbg-mob-conn tone-${directEdge?.tone ?? "source"}`} aria-hidden="true">
                        <span className="mm-dbg-mob-stem" />
                        {directEdge && (
                          <span className={`mono mm-dbg-mob-edge tone-${directEdge.tone}`}>
                            {directEdge.label}
                          </span>
                        )}
                        <span className="mm-dbg-mob-stem arrow" />
                      </div>
                    )}
                  </div>
                );
              });
            })()}
          </div>

          {/* Canvas Bottom Hint Bar */}
          <div className="mm-dbg-canvas-foot">
            <span className="mono mm-dbg-canvas-hint">
              Inspect any node for provenance
            </span>
            <span className="mono mm-dbg-swipe-hint">Swipe graph →</span>
            <button type="button" className="mono mm-dbg-open-link" onClick={onOpenWorkspace}>
              Open full graph <ArrowRight size={12} />
            </button>
          </div>
        </div>

        {/* Right: Recessed #fafafa Provenance & Live Query Inspector */}
        <div className="mm-dbg-inspector">
          {/* Dark Code Query Strip (Mintlify contrast anchor) */}
          <div className="mm-dbg-query-bar mono">
            <span className="mm-dbg-prompt">&gt;</span>
            <span className="mm-dbg-query-text">{scenario.query}</span>
          </div>

          {/* Engine Verdict Banner */}
          <div className={`mm-dbg-verdict tone-${scenario.verdictTone}`}>
            <div className="mm-dbg-verdict-head">
              {scenario.verdictTone === "disputed" ? (
                <ShieldAlert size={14} />
              ) : scenario.verdictTone === "hist" ? (
                <Clock size={14} />
              ) : scenario.verdictTone === "code" ? (
                <FileCode2 size={14} />
              ) : (
                <CheckCircle2 size={14} />
              )}
              <span className="mono mm-dbg-verdict-badge">{scenario.verdictBadge}</span>
            </div>
            <p className="mm-dbg-verdict-text">{scenario.verdictText}</p>
          </div>

          {/* Selected Node Provenance Proof Card */}
          <div className="mm-dbg-proof">
            <div className="mm-dbg-proof-head">
              <span className="mono mm-dbg-proof-label">SELECTED NODE PROOF</span>
              <span className={`mono mm-dbg-chip st-${selectedNode.status.toLowerCase()}`}>
                {selectedNode.status}
              </span>
            </div>
            <div className="mm-dbg-proof-title">{selectedNode.label}</div>
            <blockquote className="mm-dbg-proof-quote">“{selectedNode.quote}”</blockquote>

            <div className="mm-dbg-meta-grid mono">
              <div>
                <span className="mm-dbg-meta-k">valid_time</span>
                <span className="mm-dbg-meta-v">
                  {selectedNode.validFrom} → {selectedNode.validTo}
                </span>
              </div>
              <div>
                <span className="mm-dbg-meta-k">trust_tier</span>
                <span className="mm-dbg-meta-v">{selectedNode.trustTier}</span>
              </div>
              <div>
                <span className="mm-dbg-meta-k">source</span>
                <span className="mm-dbg-meta-v">
                  <GitCommit size={11} style={{ verticalAlign: "-1px", marginRight: 4 }} />
                  {selectedNode.sourceRef}
                </span>
              </div>
              <div>
                <span className="mm-dbg-meta-k">checksum</span>
                <span className="mm-dbg-meta-v">
                  <Hash size={11} style={{ verticalAlign: "-1px", marginRight: 4 }} />
                  {selectedNode.hash}
                </span>
              </div>
            </div>
          </div>

          {/* Inline Live Workspace Query Bar */}
          <form onSubmit={onPromptSubmit} className="mm-dbg-ask-form">
            <Search size={14} className="mm-dbg-ask-icon" />
            <input
              value={promptInput}
              onChange={(e) => onPromptChange(e.target.value)}
              placeholder={promptPlaceholder}
              aria-label="Ask your MemoryMesh workspace"
            />
            <button type="submit">
              Ask <ArrowRight size={12} />
            </button>
          </form>
        </div>
      </div>
    </div>
  );
}
