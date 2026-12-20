import { CheckCircle2, Database, FileCode2, GitCommit, MessageSquare, ShieldAlert, ShieldCheck, Terminal } from "lucide-react";

export interface MorphingWireframe3DProps {
  activeStep: number;
}

const STEP_LABELS = [
  { tag: "01 · DUAL-LAYER INGEST", sub: "Beliefs + Repo AST" },
  { tag: "02 · BI-TEMPORAL RESOLVER", sub: "Valid × Recorded" },
  { tag: "03 · VERIFIED MCP RECALL", sub: "13 Core · 26 Full MCP" },
];

const MCP_AGENTS = ["Claude Code", "Cursor", "Windsurf", "VS Code"];

function FlowArrow({ label, tone = "indigo" }: { label?: string; tone?: "indigo" | "amber" | "muted" }) {
  return (
    <div className={`mm-arch-arrow tone-${tone}`} aria-hidden="true">
      <svg width="16" height="22" viewBox="0 0 16 22" fill="none">
        <path d="M8 0V18" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        <path d="M4 14L8 19L12 14" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
      {label && <span className="mono mm-arch-arrow-lbl">{label}</span>}
    </div>
  );
}

export function MorphingWireframe3D({ activeStep }: MorphingWireframe3DProps) {
  const stepIdx = Math.max(0, Math.min(STEP_LABELS.length - 1, activeStep));
  const stepMeta = STEP_LABELS[stepIdx];

  return (
    <div className="mm-gframe" aria-label={`MemoryMesh architecture step: ${stepMeta.tag}`}>
      <svg className="mm-crosshair tl" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>
      <svg className="mm-crosshair tr" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>
      <svg className="mm-crosshair bl" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>
      <svg className="mm-crosshair br" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>

      <div className="mm-gbox mm-arch-box">
        {stepIdx === 0 && (
          <div className="mm-arch-flow">
            {/* Stage 1: Dual Inputs */}
            <div className="mm-arch-row-2">
              <div className="mm-arch-card">
                <div className="mm-arch-card-head">
                  <MessageSquare size={12} className="mm-arch-ic indigo" />
                  <span className="mono mm-arch-k">Chat / PR #418</span>
                </div>
                <div className="mm-arch-quote">“Migrated to PostgreSQL&#160;17”</div>
              </div>
              <div className="mm-arch-card">
                <div className="mm-arch-card-head">
                  <FileCode2 size={12} className="mm-arch-ic slate" />
                  <span className="mono mm-arch-k">Repo AST</span>
                </div>
                <div className="mono mm-arch-code">payments-api.py<br />schema.sql</div>
              </div>
            </div>

            <FlowArrow label="extract & scrub" tone="indigo" />

            {/* Stage 2: Policy & Trust Gate */}
            <div className="mm-arch-card mm-arch-gate">
              <div className="mm-arch-card-head">
                <ShieldCheck size={13} className="mm-arch-ic indigo" />
                <span className="mm-arch-title">Policy &amp; Trust Classifier</span>
              </div>
              <div className="mm-arch-split">
                <div className="mm-arch-pill-box isolated">
                  <span className="mono mm-arch-badge warn">PROPOSAL</span>
                  <span className="mm-arch-mini">isolated · no overwrite</span>
                </div>
                <div className="mm-arch-pill-box committed">
                  <span className="mono mm-arch-badge ok">ACTIVE</span>
                  <span className="mm-arch-mini">verified · committed</span>
                </div>
              </div>
            </div>

            <FlowArrow label="link provenance" tone="indigo" />

            {/* Stage 3: Output Node */}
            <div className="mm-arch-card mm-arch-output">
              <div className="mm-arch-card-head spread">
                <span className="mono mm-arch-k indigo">Linked Belief Node</span>
                <span className="mono mm-arch-badge ok">ACTIVE</span>
              </div>
              <div className="mm-arch-output-main">
                payments-api <span className="mm-arch-dim">→</span> <strong>PostgreSQL&#160;17</strong>
              </div>
              <div className="mono mm-arch-meta">
                <span><GitCommit size={10} /> PR #418</span>
                <span>sha256:7c3a9e04</span>
              </div>
            </div>
          </div>
        )}

        {stepIdx === 1 && (
          <div className="mm-arch-flow">
            {/* Bi-temporal Timeline */}
            <div className="mm-arch-card">
              <div className="mm-arch-card-head spread">
                <span className="mono mm-arch-k indigo">Bi-Temporal Timeline</span>
                <span className="mono mm-arch-sub-tag">valid_time</span>
              </div>
              <div className="mm-arch-timeline">
                <div className="mm-arch-tl-item hist">
                  <span className="mono mm-arch-tl-date">2026-01</span>
                  <div className="mm-arch-tl-body">
                    <strong>SQLite</strong>
                    <span className="mono mm-arch-badge hist">HISTORICAL</span>
                  </div>
                </div>
                <div className="mm-arch-tl-conn">
                  <span className="mono mm-arch-supersede">PR #418 · SUPERSEDES ↓</span>
                </div>
                <div className="mm-arch-tl-item active">
                  <span className="mono mm-arch-tl-date">2026-03</span>
                  <div className="mm-arch-tl-body">
                    <strong>PostgreSQL&#160;17</strong>
                    <span className="mono mm-arch-badge ok">ACTIVE</span>
                  </div>
                </div>
              </div>
            </div>

            <FlowArrow label="equal-trust clash?" tone="amber" />

            {/* Disputed Conflict Card */}
            <div className="mm-arch-card mm-arch-dispute">
              <div className="mm-arch-card-head spread">
                <span className="mm-arch-title warn">
                  <ShieldAlert size={13} /> Conflict Preserved
                </span>
                <span className="mono mm-arch-badge warn">DISPUTED</span>
              </div>
              <div className="mm-arch-conflict-pair">
                <div className="mono mm-arch-conflict-chip">ttl = 15m · #security</div>
                <div className="mono mm-arch-conflict-chip">ttl = 60m · cursor</div>
              </div>
              <div className="mono mm-arch-meta warn">
                <span>abstain=true</span>
                <span>both sources preserved</span>
              </div>
            </div>
          </div>
        )}

        {stepIdx === 2 && (
          <div className="mm-arch-flow">
            {/* Multi-harness MCP strip */}
            <div className="mm-arch-card">
              <div className="mm-arch-card-head">
                <Terminal size={12} className="mm-arch-ic indigo" />
                <span className="mono mm-arch-k">Connected MCP Harnesses</span>
              </div>
              <div className="mm-arch-agent-grid">
                {MCP_AGENTS.map((agent) => (
                  <span key={agent} className="mono mm-arch-agent-chip">
                    {agent}
                  </span>
                ))}
              </div>
            </div>

            <FlowArrow label="MCP stdio / HTTP" tone="indigo" />

            {/* Query Bar */}
            <div className="mm-arch-query mono">
              <span className="mm-arch-prompt">&gt;</span>
              <span>recall(&quot;payments-api&quot;, &quot;database&quot;)</span>
            </div>

            <FlowArrow label="SQLite WAL + FTS5" tone="indigo" />

            {/* Local DB Engine */}
            <div className="mm-arch-card mm-arch-db">
              <div className="mm-arch-card-head spread">
                <span className="mm-arch-title">
                  <Database size={13} className="mm-arch-ic indigo" /> memory.db
                </span>
                <span className="mono mm-arch-badge ok">0.8 ms</span>
              </div>
              <div className="mm-arch-proof-row">
                <CheckCircle2 size={13} className="mm-arch-ic green" />
                <span>Verbatim quote + <strong>0 stale leaks</strong></span>
              </div>
              <div className="mono mm-arch-meta">
                <span>PR #418 · VERIFIED</span>
                <span>sha256:7c3a9e04</span>
              </div>
            </div>
          </div>
        )}
      </div>

      <div className="mm-gframe-foot mono">
        <span className="mm-gframe-tag">{stepMeta.tag}</span>
        <span className="mm-gframe-sub">{stepMeta.sub}</span>
      </div>
    </div>
  );
}
