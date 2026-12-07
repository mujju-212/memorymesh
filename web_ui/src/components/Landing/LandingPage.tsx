import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronDown,
  Clock,
  Cloud,
  Copy,
  FolderGit2,
  MessageSquarePlus,
  Network,
  Search,
  ShieldAlert,
  Terminal,
  X,
} from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import type { OverviewResponse, ViewMode } from "../../types/memory";

export interface LandingPageProps {
  overview: OverviewResponse | null;
  apiOnline: boolean;
  onEnterExplorer: (initialQuery?: string, initialMode?: ViewMode, openModal?: "connect" | "ingest") => void;
  onOpenDocs: () => void;
}

const SETUP_TABS = [
  {
    id: "prompt",
    label: "Setup Prompt",
    cmd: "Install MemoryMesh (pip install -e .), run `memorymesh setup claude-code --global`, then call `init_project` on this repo and use `get_context` / `remember` for all decisions.",
  },
  { id: "local", label: "Local UI", cmd: "pip install -e . && memorymesh ui" },
  { id: "claude", label: "Claude Code", cmd: "memorymesh init && memorymesh setup claude-code --global" },
  { id: "antigravity", label: "Antigravity", cmd: "memorymesh init && memorymesh setup antigravity --global" },
  { id: "cloud", label: "Cloud Sync", cmd: "memorymesh cloud login https://your-app.vercel.app mm_tok_YOUR_TOKEN && memorymesh cloud sync" },
  { id: "mcp", label: "MCP Server", cmd: "python -m memorymesh.mcp_server.server" },
];

const WORKS_WITH = [
  "Claude Code",
  "Cursor",
  "Antigravity",
  "Codex CLI",
  "Gemini CLI",
  "Any MCP Client",
];

const HOW_IT_WORKS = [
  {
    id: "capture",
    num: "01",
    title: "Learn from conversations & repos",
    body: "Ingest agent chats, transcripts, documents, and local repositories into a unified knowledge graph. Proposals, pending decisions, and confirmed updates are separated automatically so tentative ideas never overwrite production truth.",
    stat: "Chat + Code + Docs → Unified Graph",
  },
  {
    id: "resolve",
    num: "02",
    title: "Resolve conflicts & track time",
    body: "Every claim carries valid time, recorded time, source authority, and a verbatim quote. When facts evolve, old beliefs transition to HISTORICAL instead of being deleted; when equal-trust sources disagree, MemoryMesh flags a DISPUTE instead of guessing.",
    stat: "100% accuracy · 0.0% stale leakage",
  },
  {
    id: "query",
    num: "03",
    title: "Query with proof across agents",
    body: "Ask what is true today, what was true last month (as_of), or what conflicts right now. Every answer includes exact evidence quotes, auto-generated Wiki pages, and token-budgeted context over 24 MCP tools.",
    stat: "4.1 ms p95 · 100% Local SQLite",
  },
];

const COMPARISON_ROWS = [
  {
    cap: "Conflict resolution & dispute queue",
    mm: "✓ 100.0% (320/320) · 0.0% stale",
    graphify: "◧ Repo memory notes; no deterministic dispute ladder",
    rag: "✕ Returns conflicting chunks together",
    append: "✕ 11.9% accuracy (92.8% stale)",
  },
  {
    cap: "Bi-temporal time travel (as_of / diff)",
    mm: "✓ Valid-time + recorded-time replay",
    graphify: "✕ Mutable snapshot rebuilt on push",
    rag: "✕ Not supported",
    append: "✕ Not supported",
  },
  {
    cap: "Proposal vs. confirmed state",
    mm: "✓ Isolates proposals & pending decisions",
    graphify: "✕ Not built-in",
    rag: "✕ Treats suggestions as active facts",
    append: "✕ Treats suggestions as active facts",
  },
  {
    cap: "Static code symbols (QuickCart test)",
    mm: "◧ 2,193 nodes · 2,620 edges (zero-dep polyglot)",
    graphify: "✓ 2,610 nodes · 6,045 edges (40-lang tree-sitter)",
    rag: "✕ Flat text chunks only",
    append: "✕ Not supported",
  },
  {
    cap: "Knowledge & Repo Wiki",
    mm: "✓ Living belief + subsystem Wiki (0 extra LLM cost)",
    graphify: "✓ Deep cloud-LLM prose onboarding Wiki",
    rag: "✕ None",
    append: "✕ None",
  },
  {
    cap: "User deletion & rollback (Forget/Undo)",
    mm: "✓ Hard GDPR tombstone + 1-click Undo ledger",
    graphify: "◧ Delete repo / note manually",
    rag: "◧ Manual vector deletion",
    append: "✕ Append-only",
  },
  {
    cap: "Privacy & local execution",
    mm: "✓ 100% local SQLite · 4.1 ms p95 · 0 telemetry",
    graphify: "✓ Open-source CLI + optional cloud",
    rag: "◧ Often requires cloud vector DB",
    append: "✓ Local log",
  },
];

const FAQS = [
  {
    q: "How is MemoryMesh different from vector RAG or chat-history memory?",
    a: "Vector RAG retrieves semantically similar chunks—so if January says Flask and March says FastAPI, it hands both to the LLM and hopes for the best. MemoryMesh maintains an event-sourced, bi-temporal belief graph that supersedes outdated facts, isolates tentative proposals, rejects low-trust rumors, and flags genuine disputes with verbatim quotes.",
  },
  {
    q: "Does it run completely locally without cloud uploads?",
    a: "Yes. By default everything lives inside one central hidden SQLite database (~/.memorymesh/memory.db) shared by all your agents with 4.1 ms p95 latency and zero telemetry. When you want multi-machine sync across laptops, you can optionally link your own Vercel + Supabase Cloud Sync hub with a revocable personal token.",
  },
  {
    q: "Can multiple AI agents share the same memory?",
    a: "Yes. MemoryMesh exposes a 24-tool MCP server and tracks per-agent identity and authority tiers. What Claude Code learns in one session is immediately queryable with full provenance by Cursor, Antigravity, Codex, or any other MCP client.",
  },
  {
    q: "What happens when two reliable sources disagree?",
    a: "Instead of silently picking one or hallucinating a merge, MemoryMesh marks both claims DISPUTED, sets abstain=true on ambiguous queries, and surfaces both quotes side-by-side in the Disputes & Wiki views until resolved.",
  },
  {
    q: "How does the Auto-Wiki work?",
    a: "MemoryMesh automatically synthesizes a readable Wiki page for every entity and connected repository—organizing active verified beliefs, open disputes, proposals, architectural decisions, historical changes, and linked README context in one place.",
  },
];

const SAMPLE_PROMPTS = [
  "Which framework and database does the backend currently use?",
  "What dependencies or architecture decisions changed recently?",
  "Show unresolved disputes and conflicting sources",
  "Ask about any file, symbol, or verified belief in your workspace…",
];

export function LandingPage({ overview, apiOnline, onEnterExplorer, onOpenDocs }: LandingPageProps) {
  const [bannerOpen, setBannerOpen] = useState(true);
  const [setupIdx, setSetupIdx] = useState(0);
  const [copied, setCopied] = useState(false);
  const [activeStep, setActiveStep] = useState(0);
  const [openFaq, setOpenFaq] = useState<number>(0);
  const [promptIdx, setPromptIdx] = useState(0);
  const [promptInput, setPromptInput] = useState("");

  useEffect(() => {
    const t = setInterval(() => setPromptIdx((i) => (i + 1) % SAMPLE_PROMPTS.length), 3800);
    return () => clearInterval(t);
  }, []);

  const currentSetup = SETUP_TABS[setupIdx];
  const copyCmd = () => {
    navigator.clipboard?.writeText(currentSetup.cmd);
    setCopied(true);
    setTimeout(() => setCopied(false), 1600);
  };

  const handlePromptSubmit = (e: FormEvent) => {
    e.preventDefault();
    const q = promptInput.trim() || SAMPLE_PROMPTS[promptIdx];
    onEnterExplorer(q, "graph");
  };

  const factCount = overview?.counts.facts ?? 0;
  const disputeCount = overview?.counts.disputes ?? 0;

  return (
    <div style={{ minHeight: "100vh", background: "var(--white)", color: "var(--ink-black)", paddingBottom: 88 }}>
      {/* Top Announcement Strip */}
      {bannerOpen && (
        <div
          style={{
            position: "relative",
            background: "#00171f",
            color: "rgba(255,255,255,0.88)",
            borderBottom: "1px solid rgba(0,168,232,0.22)",
            padding: "8px 40px 8px 16px",
            display: "flex",
            flexWrap: "wrap",
            alignItems: "center",
            justifyContent: "center",
            gap: "6px 12px",
            fontSize: 12,
          }}
        >
          <span
            className="mono"
            style={{
              background: "rgba(0,168,232,0.18)",
              color: "#7dd3fc",
              border: "1px solid rgba(0,168,232,0.35)",
              padding: "1px 7px",
              borderRadius: 4,
              fontSize: 11,
            }}
          >
            v0.1.0
          </span>
          <span>Conflict-aware, bi-temporal memory for AI agents &amp; local repositories</span>
          <button
            type="button"
            onClick={() => onEnterExplorer(undefined, "wiki")}
            style={{
              background: "none",
              border: "none",
              color: "#38bdf8",
              cursor: "pointer",
              fontWeight: 600,
              display: "inline-flex",
              alignItems: "center",
              gap: 4,
              padding: 0,
            }}
          >
            Explore Knowledge Wiki <ArrowRight size={12} />
          </button>
          <button
            type="button"
            onClick={() => setBannerOpen(false)}
            aria-label="Dismiss announcement"
            style={{
              position: "absolute",
              right: 14,
              background: "none",
              border: "none",
              color: "rgba(255,255,255,0.55)",
              cursor: "pointer",
            }}
          >
            <X size={14} />
          </button>
        </div>
      )}

      {/* Sticky Navigation */}
      <header
        style={{
          position: "sticky",
          top: 0,
          zIndex: 50,
          background: "rgba(0, 23, 31, 0.92)",
          backdropFilter: "blur(12px)",
          borderBottom: "1px solid rgba(0, 168, 232, 0.2)",
        }}
      >
        <div className="mm-landing-header-inner">
          <div style={{ display: "flex", alignItems: "center", gap: 10, color: "#fff", fontWeight: 700, fontSize: 16, flexShrink: 0 }}>
            <span
              style={{
                width: 30,
                height: 30,
                borderRadius: 6,
                background: "linear-gradient(135deg, #007ea7, #00a8e8)",
                display: "inline-flex",
                alignItems: "center",
                justifyContent: "center",
              }}
            >
              <Network size={16} color="#fff" />
            </span>
            <span className="mono" style={{ letterSpacing: "-0.02em" }}>
              MemoryMesh
            </span>
          </div>

          <nav className="mm-landing-nav" aria-label="Landing navigation">
            {[
              { href: "#how-it-works", label: "How it works" },
              { href: "#features", label: "Features" },
              { href: "#compare", label: "Compare" },
              { href: "#faq", label: "FAQ" },
            ].map((item) => (
              <a
                key={item.href}
                href={item.href}
                className="mm-landing-anchor"
                style={{
                  color: "rgba(255,255,255,0.8)",
                  textDecoration: "none",
                  fontSize: 13,
                  padding: "5px 12px",
                  borderRadius: 6,
                  border: "1px solid rgba(255,255,255,0.1)",
                  whiteSpace: "nowrap",
                }}
              >
                {item.label}
              </a>
            ))}
            <button
              type="button"
              onClick={onOpenDocs}
              style={{
                background: "transparent",
                color: "#7dd3fc",
                fontSize: 13,
                fontWeight: 600,
                padding: "5px 12px",
                borderRadius: 6,
                border: "1px solid rgba(0,168,232,0.35)",
                cursor: "pointer",
                display: "inline-flex",
                alignItems: "center",
                gap: 5,
                whiteSpace: "nowrap",
              }}
            >
              <BookOpen size={13} /> Docs
            </button>
            <button
              type="button"
              onClick={() => onEnterExplorer(undefined, "sync")}
              className="mm-landing-sync-btn"
              style={{
                background: "transparent",
                color: "rgba(255,255,255,0.88)",
                fontSize: 13,
                fontWeight: 600,
                padding: "5px 12px",
                borderRadius: 6,
                border: "1px solid rgba(255,255,255,0.14)",
                cursor: "pointer",
                display: "inline-flex",
                alignItems: "center",
                gap: 5,
                whiteSpace: "nowrap",
              }}
            >
              <Cloud size={13} /> Connect &amp; Sync
            </button>
          </nav>

          <div className="mm-landing-actions">
            {apiOnline && (
              <span
                className="mono mm-landing-stats"
                style={{
                  fontSize: 11,
                  color: "#7dd3fc",
                  background: "rgba(0,168,232,0.12)",
                  border: "1px solid rgba(0,168,232,0.3)",
                  padding: "4px 10px",
                  borderRadius: 999,
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  whiteSpace: "nowrap",
                }}
              >
                <span style={{ width: 6, height: 6, borderRadius: "50%", background: "#00a8e8" }} />
                {factCount} facts · {disputeCount} disputes
              </span>
            )}
            <button
              type="button"
              onClick={() => onEnterExplorer(undefined, "graph")}
              style={{
                background: "#ffffff",
                color: "#00171f",
                border: "none",
                borderRadius: 6,
                padding: "7px 14px",
                fontWeight: 700,
                fontSize: 13,
                cursor: "pointer",
                display: "inline-flex",
                alignItems: "center",
                gap: 6,
                whiteSpace: "nowrap",
                flexShrink: 0,
              }}
            >
              Open Workspace <ArrowRight size={14} />
            </button>
          </div>
        </div>
      </header>

      {/* Dramatic Deep-Space Blue Hero Section */}
      <section
        style={{
          position: "relative",
          overflow: "hidden",
          background:
            "radial-gradient(ellipse 80% 60% at 50% 0%, rgba(0, 168, 232, 0.28), transparent 65%), linear-gradient(180deg, #00171f 0%, #002b47 58%, #003459 100%)",
          color: "#ffffff",
          padding: "76px 24px 64px",
          borderBottom: "1px solid rgba(0, 168, 232, 0.3)",
        }}
      >
        {/* Subtle blueprint grid overlay */}
        <div
          aria-hidden="true"
          style={{
            position: "absolute",
            inset: 0,
            backgroundImage:
              "radial-gradient(circle, rgba(255,255,255,0.12) 1px, transparent 1px), linear-gradient(to right, rgba(0,168,232,0.07) 1px, transparent 1px), linear-gradient(to bottom, rgba(0,168,232,0.07) 1px, transparent 1px)",
            backgroundSize: "28px 28px, 112px 112px, 112px 112px",
            pointerEvents: "none",
          }}
        />

        <div style={{ position: "relative", maxWidth: 960, margin: "0 auto", textAlign: "center" }}>
          <div
            className="mono"
            style={{
              display: "inline-flex",
              alignItems: "center",
              gap: 8,
              padding: "5px 14px",
              borderRadius: 999,
              border: "1px dashed rgba(0, 168, 232, 0.55)",
              background: "rgba(0, 23, 31, 0.55)",
              color: "#7dd3fc",
              fontSize: 12,
              marginBottom: 22,
            }}
          >
            <span>BI-TEMPORAL · CENTRAL ~/.memorymesh · OPTIONAL CLOUD SYNC</span>
          </div>

          <h1
            className="mono"
            style={{
              margin: "0 auto 18px",
              fontSize: "clamp(34px, 5vw, 56px)",
              lineHeight: 1.08,
              letterSpacing: "-0.03em",
              fontWeight: 800,
              maxWidth: 820,
              textShadow: "0 6px 32px rgba(0, 168, 232, 0.25)",
            }}
          >
            Shared, conflict-aware memory for AI agents.
          </h1>

          <p
            style={{
              margin: "0 auto 30px",
              maxWidth: 640,
              fontSize: 17,
              lineHeight: 1.6,
              color: "rgba(255, 255, 255, 0.8)",
            }}
          >
            Stop leaking outdated facts into agent prompts. MemoryMesh turns conversations, decisions, and local
            repositories into a verified knowledge graph with time travel, dispute resolution, and an auto-generated
            Wiki.
          </p>

          {/* Primary & Secondary CTAs */}
          <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "center", gap: 12, marginBottom: 28 }}>
            <button
              type="button"
              onClick={() => onEnterExplorer(undefined, "graph")}
              style={{
                background: "#ffffff",
                color: "#00171f",
                border: "none",
                borderRadius: 8,
                padding: "12px 22px",
                fontWeight: 700,
                fontSize: 14,
                cursor: "pointer",
                display: "inline-flex",
                alignItems: "center",
                gap: 8,
                boxShadow: "0 12px 30px rgba(0, 0, 0, 0.28)",
              }}
            >
              Open Local Workspace <ArrowRight size={15} />
            </button>

            <button
              type="button"
              onClick={() => onEnterExplorer(undefined, "graph", "connect")}
              style={{
                background: "rgba(0, 168, 232, 0.16)",
                color: "#ffffff",
                border: "1px solid rgba(0, 168, 232, 0.55)",
                borderRadius: 8,
                padding: "12px 20px",
                fontWeight: 600,
                fontSize: 14,
                cursor: "pointer",
                display: "inline-flex",
                alignItems: "center",
                gap: 8,
              }}
            >
              <FolderGit2 size={15} /> Connect Local Repo
            </button>

            <button
              type="button"
              onClick={() => onEnterExplorer(undefined, "graph", "ingest")}
              style={{
                background: "rgba(255, 255, 255, 0.08)",
                color: "#ffffff",
                border: "1px solid rgba(255, 255, 255, 0.24)",
                borderRadius: 8,
                padding: "12px 20px",
                fontWeight: 600,
                fontSize: 14,
                cursor: "pointer",
                display: "inline-flex",
                alignItems: "center",
                gap: 8,
              }}
            >
              <MessageSquarePlus size={15} /> Ingest Conversation
            </button>

            <button
              type="button"
              onClick={onOpenDocs}
              style={{
                background: "rgba(255, 255, 255, 0.06)",
                color: "#7dd3fc",
                border: "1px solid rgba(0, 168, 232, 0.35)",
                borderRadius: 8,
                padding: "12px 18px",
                fontWeight: 600,
                fontSize: 14,
                cursor: "pointer",
                display: "inline-flex",
                alignItems: "center",
                gap: 8,
              }}
            >
              <BookOpen size={15} /> Read Docs
            </button>
          </div>

          {/* Copyable CLI Setup Box */}
          <div
            style={{
              maxWidth: 740,
              margin: "0 auto 24px",
              background: "rgba(0, 23, 31, 0.82)",
              border: "1px solid rgba(0, 168, 232, 0.45)",
              boxShadow: "0 16px 40px rgba(0, 0, 0, 0.28)",
              borderRadius: 10,
              padding: "10px 14px",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 12,
              flexWrap: "wrap",
            }}
          >
            <div style={{ display: "flex", gap: 6 }}>
              {SETUP_TABS.map((t, i) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setSetupIdx(i)}
                  className="mono"
                  style={{
                    fontSize: 11,
                    padding: "4px 9px",
                    borderRadius: 4,
                    border: "none",
                    cursor: "pointer",
                    background: setupIdx === i ? "#00a8e8" : "rgba(255,255,255,0.08)",
                    color: setupIdx === i ? "#00171f" : "rgba(255,255,255,0.75)",
                    fontWeight: setupIdx === i ? 700 : 500,
                  }}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <div style={{ display: "flex", alignItems: "center", gap: 10, flex: 1, justifyContent: "space-between", minWidth: 260 }}>
              <code className="mono" style={{ fontSize: 12, color: "#e0f2fe" }}>
                $ {currentSetup.cmd}
              </code>
              <button
                type="button"
                onClick={copyCmd}
                style={{
                  background: "rgba(255,255,255,0.1)",
                  color: "#fff",
                  border: "1px solid rgba(255,255,255,0.2)",
                  borderRadius: 5,
                  padding: "4px 9px",
                  cursor: "pointer",
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 5,
                  fontSize: 11,
                }}
              >
                {copied ? <Check size={12} /> : <Copy size={12} />} {copied ? "Copied" : "Copy"}
              </button>
            </div>
          </div>

          {/* Works With Strip */}
          <div style={{ display: "flex", alignItems: "center", justifyContent: "center", gap: 8, flexWrap: "wrap", marginBottom: 40 }}>
            <span className="mono" style={{ fontSize: 11, color: "rgba(255,255,255,0.5)", letterSpacing: "0.08em" }}>
              WORKS WITH
            </span>
            {WORKS_WITH.map((w) => (
              <span
                key={w}
                className="mono"
                style={{
                  fontSize: 11,
                  padding: "3px 10px",
                  borderRadius: 4,
                  border: "1px dashed rgba(255,255,255,0.22)",
                  color: "rgba(255,255,255,0.84)",
                }}
              >
                {w}
              </span>
            ))}
          </div>

          {/* 3-Column Metrics Strip */}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))",
              gap: 16,
              borderTop: "1px dashed rgba(0,168,232,0.35)",
              paddingTop: 28,
              textAlign: "left",
            }}
          >
            {[
              { val: "100%", label: "Conflict resolution accuracy across 320 generated & 64 held-out cases" },
              { val: "0.0%", label: "Stale belief leakage across supersessions, scopes, and dependency cascades" },
              { val: "4.1 ms", label: "p95 deterministic recall latency inside local SQLite WAL + FTS5" },
            ].map((m) => (
              <div key={m.val} style={{ padding: "0 8px" }}>
                <div className="mono" style={{ fontSize: 30, fontWeight: 800, color: "#38bdf8", lineHeight: 1.1 }}>
                  {m.val}
                </div>
                <div style={{ fontSize: 13, color: "rgba(255,255,255,0.72)", marginTop: 6 }}>{m.label}</div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* Interactive 3-Tab "How it works" Viewfinder */}
      <section id="how-it-works" style={{ maxWidth: 1140, margin: "0 auto", padding: "72px 24px" }}>
        <div className="mono" style={{ fontSize: 12, color: "var(--cerulean)", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 8 }}>
          [How it works]
        </div>
        <h2 className="mono" style={{ margin: "0 0 32px", fontSize: 30, color: "var(--ink-black)", letterSpacing: "-0.02em" }}>
          From raw conversations to verified, time-aware knowledge.
        </h2>

        <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(340px, 1fr))", gap: 28, alignItems: "stretch" }}>
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {HOW_IT_WORKS.map((step, idx) => {
              const active = activeStep === idx;
              return (
                <button
                  key={step.id}
                  type="button"
                  onClick={() => setActiveStep(idx)}
                  className="bracket-card"
                  data-active={active}
                  style={{
                    textAlign: "left",
                    padding: 20,
                    borderRadius: 8,
                    cursor: "pointer",
                    borderColor: active ? "#00a8e8" : "var(--border-solid)",
                    boxShadow: active ? "var(--shadow-sky-glow)" : "none",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 6 }}>
                    <span className="mono" style={{ fontSize: 12, fontWeight: 700, color: active ? "#007ea7" : "var(--text-muted)" }}>
                      {step.num}
                    </span>
                    <span
                      className="mono"
                      style={{
                        fontSize: 11,
                        padding: "2px 8px",
                        borderRadius: 4,
                        background: active ? "var(--bg-tint-sky)" : "var(--bg-subtle)",
                        color: "var(--deep-space-blue)",
                      }}
                    >
                      {step.stat}
                    </span>
                  </div>
                  <div style={{ fontWeight: 700, fontSize: 16, color: "var(--ink-black)", marginBottom: 6 }}>{step.title}</div>
                  <div style={{ fontSize: 13.5, color: "var(--text-secondary)", lineHeight: 1.55 }}>{step.body}</div>
                </button>
              );
            })}
          </div>

          {/* Interactive Blueprint Graph Viewfinder */}
          <div
            className="blueprint-grid"
            style={{
              border: "1px dashed rgba(0, 126, 167, 0.45)",
              borderRadius: 10,
              padding: 24,
              display: "flex",
              flexDirection: "column",
              justifyContent: "space-between",
              minHeight: 360,
              position: "relative",
            }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <span className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", fontWeight: 700 }}>
                VIEWFINDER · STAGE {HOW_IT_WORKS[activeStep].num}
              </span>
              <span className="mono" style={{ fontSize: 11, color: "var(--cerulean)" }}>
                {activeStep === 0 ? "INGESTION PIPELINE" : activeStep === 1 ? "CONFLICT & TIME ENGINE" : "PROVENANCE RECALL"}
              </span>
            </div>

            <svg viewBox="0 0 520 250" style={{ width: "100%", height: 230 }}>
              {activeStep === 0 && (
                <g>
                  <line x1="120" y1="65" x2="255" y2="125" stroke="#007ea7" strokeWidth="2" strokeDasharray="5 4" />
                  <line x1="120" y1="185" x2="255" y2="125" stroke="#007ea7" strokeWidth="2" strokeDasharray="5 4" />
                  <line x1="255" y1="125" x2="405" y2="65" stroke="#00a8e8" strokeWidth="2.5" />
                  <line x1="255" y1="125" x2="405" y2="185" stroke="#00a8e8" strokeWidth="2.5" />
                  <rect x="24" y="42" width="110" height="44" rx="6" fill="#fff" stroke="#003459" strokeWidth="1.5" />
                  <text x="79" y="69" textAnchor="middle" fontSize="12" fontFamily="monospace" fill="#00171f">Chat Turn</text>
                  <rect x="24" y="162" width="110" height="44" rx="6" fill="#fff" stroke="#003459" strokeWidth="1.5" />
                  <text x="79" y="189" textAnchor="middle" fontSize="12" fontFamily="monospace" fill="#00171f">Local Repo</text>
                  <circle cx="255" cy="125" r="34" fill="#003459" stroke="#00a8e8" strokeWidth="3" />
                  <text x="255" y="129" textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#fff" fontWeight="700">CampusConnect</text>
                  <rect x="360" y="42" width="136" height="44" rx="6" fill="#eaf4fa" stroke="#00a8e8" strokeWidth="1.5" />
                  <text x="428" y="69" textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#003459">framework: Flask</text>
                  <rect x="360" y="162" width="136" height="44" rx="6" fill="#eaf4fa" stroke="#00a8e8" strokeWidth="1.5" />
                  <text x="428" y="189" textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#003459">database: Postgres</text>
                </g>
              )}

              {activeStep === 1 && (
                <g>
                  <line x1="150" y1="125" x2="330" y2="55" stroke="#64748b" strokeWidth="2" strokeDasharray="4 4" />
                  <line x1="150" y1="125" x2="330" y2="125" stroke="#00a8e8" strokeWidth="2.5" />
                  <line x1="150" y1="125" x2="330" y2="195" stroke="#d97706" strokeWidth="2.5" strokeDasharray="6 3" />
                  <circle cx="120" cy="125" r="38" fill="#00171f" stroke="#00a8e8" strokeWidth="2.5" />
                  <text x="120" y="129" textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#fff" fontWeight="700">CampusConnect</text>
                  <rect x="330" y="34" width="170" height="42" rx="6" fill="#f1f5f9" stroke="#94a3b8" strokeWidth="1.5" />
                  <text x="415" y="59" textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#475569">Flask [HISTORICAL]</text>
                  <rect x="330" y="104" width="170" height="42" rx="6" fill="#eaf4fa" stroke="#00a8e8" strokeWidth="2" />
                  <text x="415" y="129" textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#003459" fontWeight="700">FastAPI [UPDATE]</text>
                  <rect x="330" y="174" width="170" height="42" rx="6" fill="#fffbeb" stroke="#d97706" strokeWidth="2" />
                  <text x="415" y="199" textAnchor="middle" fontSize="11" fontFamily="monospace" fill="#92400e" fontWeight="700">Old Doc [DISPUTED]</text>
                </g>
              )}

              {activeStep === 2 && (
                <g>
                  <rect x="26" y="24" width="468" height="48" rx="8" fill="#00171f" />
                  <text x="44" y="53" fontSize="12" fontFamily="monospace" fill="#7dd3fc">
                    Q: "What framework did CampusConnect use on 2026-03-02?"
                  </text>
                  <rect x="26" y="92" width="468" height="132" rx="8" fill="#fff" stroke="#00a8e8" strokeWidth="1.5" />
                  <text x="44" y="120" fontSize="13" fontFamily="monospace" fill="#003459" fontWeight="700">
                    → Flask (HISTORICAL · valid 2026-03-01 → 2026-03-05)
                  </text>
                  <text x="44" y="148" fontSize="11.5" fontFamily="monospace" fill="#475569">
                    quote_verified: true · source: eng-alice (AUTHORITATIVE_USER)
                  </text>
                  <text x="44" y="174" fontSize="11.5" fontFamily="monospace" fill="#007ea7">
                    superseded_by: FastAPI (ci-deploy-bot · 2026-03-05)
                  </text>
                  <text x="44" y="202" fontSize="11.5" fontFamily="monospace" fill="#92400e">
                    active_disputes: 1 (old-arch-doc vs ci-deploy-bot · abstain=true)
                  </text>
                </g>
              )}
            </svg>

            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", borderTop: "1px dashed var(--border-dotted)", paddingTop: 12 }}>
              <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                Live engine backed by local SQLite WAL
              </span>
              <button
                type="button"
                onClick={() => onEnterExplorer(undefined, activeStep === 2 ? "wiki" : "graph")}
                style={{
                  background: "none",
                  border: "none",
                  color: "var(--cerulean)",
                  fontWeight: 700,
                  fontSize: 12,
                  cursor: "pointer",
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 4,
                }}
              >
                Try it live <ArrowRight size={13} />
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* Feature Bento Grid */}
      <section id="features" className="blueprint-grid" style={{ borderTop: "1px solid var(--border-solid)", borderBottom: "1px solid var(--border-solid)", padding: "72px 24px" }}>
        <div style={{ maxWidth: 1140, margin: "0 auto" }}>
          <div className="mono" style={{ fontSize: 12, color: "var(--cerulean)", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 8 }}>
            [Capabilities]
          </div>
          <h2 className="mono" style={{ margin: "0 0 32px", fontSize: 30, color: "var(--ink-black)", letterSpacing: "-0.02em" }}>
            Everything an agent needs to remember reliably.
          </h2>

          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(300px, 1fr))", gap: 18 }}>
            {[
              {
                icon: Network,
                title: "Interactive Memory & Code Graph",
                desc: "Explore connected entities, predicates, disputes, and Python AST dependencies in one unified canvas—with click-to-inspect provenance.",
                action: () => onEnterExplorer(undefined, "graph"),
                cta: "Open Graph",
              },
              {
                icon: BookOpen,
                title: "Auto-Generated Knowledge Wiki",
                desc: "Every entity and connected repo gets a live, readable Wiki page grouping active beliefs, proposals, decisions, open disputes, and history.",
                action: () => onEnterExplorer(undefined, "wiki"),
                cta: "Open Wiki",
              },
              {
                icon: MessageSquarePlus,
                title: "Live Conversation Ingestion",
                desc: "Paste multi-turn chats or JSONL transcripts directly in the UI. Separates proposals and pending decisions from confirmed production updates.",
                action: () => onEnterExplorer(undefined, "graph", "ingest"),
                cta: "Ingest Chat",
              },
              {
                icon: Clock,
                title: "Bi-Temporal Time Travel",
                desc: "Query what was true in the world (valid_from / valid_to) separately from when the system learned it (recorded_at), with exact diffs.",
                action: () => onEnterExplorer(undefined, "timeline"),
                cta: "Open Timeline",
              },
              {
                icon: ShieldAlert,
                title: "Dispute Queue & Injection Firewall",
                desc: "Quarantines prompt injections automatically and routes equal-trust contradictions to a review queue with verbatim quotes.",
                action: () => onEnterExplorer(undefined, "disputes"),
                cta: "View Disputes",
              },
              {
                icon: Terminal,
                title: "24-Tool MCP Server & Local SQLite",
                desc: "Zero cloud lock-in, zero telemetry. Connect Claude Code, Cursor, Antigravity, or Codex directly to your local memory.db over MCP.",
                action: () => onEnterExplorer(undefined, "graph", "connect"),
                cta: "Connect Repo",
              },
            ].map((card) => {
              const Icon = card.icon;
              return (
                <div
                  key={card.title}
                  className="bracket-card"
                  style={{
                    padding: 22,
                    borderRadius: 10,
                    display: "flex",
                    flexDirection: "column",
                    justifyContent: "space-between",
                    gap: 14,
                  }}
                >
                  <div>
                    <div
                      style={{
                        width: 36,
                        height: 36,
                        borderRadius: 8,
                        background: "var(--bg-tint-sky)",
                        color: "var(--deep-space-blue)",
                        display: "inline-flex",
                        alignItems: "center",
                        justifyContent: "center",
                        marginBottom: 14,
                      }}
                    >
                      <Icon size={18} />
                    </div>
                    <h3 style={{ margin: "0 0 8px", fontSize: 16, color: "var(--ink-black)" }}>{card.title}</h3>
                    <p style={{ margin: 0, fontSize: 13.5, color: "var(--text-secondary)", lineHeight: 1.55 }}>{card.desc}</p>
                  </div>
                  <button
                    type="button"
                    onClick={card.action}
                    className="mono"
                    style={{
                      alignSelf: "flex-start",
                      background: "none",
                      border: "none",
                      padding: 0,
                      color: "var(--cerulean)",
                      fontWeight: 700,
                      fontSize: 12,
                      cursor: "pointer",
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 5,
                    }}
                  >
                    {card.cta} <ArrowRight size={12} />
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      </section>

      {/* Clean 4-Column Comparison Table */}
      <section id="compare" style={{ maxWidth: 1140, margin: "0 auto", padding: "72px 24px" }}>
        <div className="mono" style={{ fontSize: 12, color: "var(--cerulean)", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 8 }}>
          [Side by side]
        </div>
        <h2 className="mono" style={{ margin: "0 0 28px", fontSize: 30, color: "var(--ink-black)", letterSpacing: "-0.02em" }}>
          Belief engine vs. vector chunks.
        </h2>

        <div style={{ overflowX: "auto", border: "1px solid var(--border-solid)", borderRadius: 10 }}>
          <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13.5 }}>
            <thead>
              <tr style={{ background: "var(--bg-subtle)", textAlign: "left" }}>
                <th style={{ padding: "14px 16px", color: "var(--text-muted)" }}>Capability</th>
                <th
                  style={{
                    padding: "14px 16px",
                    background: "rgba(0, 168, 232, 0.14)",
                    color: "var(--deep-space-blue)",
                    borderLeft: "2px solid #00a8e8",
                    borderRight: "2px solid #00a8e8",
                  }}
                >
                  MemoryMesh
                </th>
                <th style={{ padding: "14px 16px", color: "var(--text-secondary)" }}>Graphify</th>
                <th style={{ padding: "14px 16px", color: "var(--text-secondary)" }}>Vector RAG</th>
                <th style={{ padding: "14px 16px", color: "var(--text-secondary)" }}>Append-Only</th>
              </tr>
            </thead>
            <tbody>
              {COMPARISON_ROWS.map((row) => (
                <tr key={row.cap} style={{ borderTop: "1px solid var(--border-solid)" }}>
                  <td style={{ padding: "13px 16px", fontWeight: 600, color: "var(--ink-black)" }}>{row.cap}</td>
                  <td
                    style={{
                      padding: "13px 16px",
                      background: "rgba(0, 168, 232, 0.06)",
                      color: "var(--deep-space-blue)",
                      fontWeight: 600,
                      borderLeft: "2px solid #00a8e8",
                      borderRight: "2px solid #00a8e8",
                    }}
                  >
                    {row.mm}
                  </td>
                  <td style={{ padding: "13px 16px", color: "var(--text-secondary)" }}>{row.graphify}</td>
                  <td style={{ padding: "13px 16px", color: "var(--text-secondary)" }}>{row.rag}</td>
                  <td style={{ padding: "13px 16px", color: "var(--text-secondary)" }}>{row.append}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {/* Clean FAQ Accordion */}
      <section id="faq" style={{ maxWidth: 880, margin: "0 auto", padding: "24px 24px 72px" }}>
        <div className="mono" style={{ fontSize: 12, color: "var(--cerulean)", textTransform: "uppercase", letterSpacing: "0.08em", marginBottom: 8 }}>
          [FAQ]
        </div>
        <h2 className="mono" style={{ margin: "0 0 24px", fontSize: 28, color: "var(--ink-black)" }}>
          Frequently asked questions
        </h2>

        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {FAQS.map((item, i) => {
            const isOpen = openFaq === i;
            return (
              <div
                key={item.q}
                style={{
                  border: isOpen ? "1px solid #00a8e8" : "1px solid var(--border-solid)",
                  borderRadius: 8,
                  background: isOpen ? "var(--bg-canvas)" : "var(--white)",
                  overflow: "hidden",
                }}
              >
                <button
                  type="button"
                  onClick={() => setOpenFaq(isOpen ? -1 : i)}
                  style={{
                    width: "100%",
                    padding: "16px 18px",
                    background: "none",
                    border: "none",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    cursor: "pointer",
                    textAlign: "left",
                    fontWeight: 700,
                    fontSize: 14.5,
                    color: "var(--ink-black)",
                  }}
                >
                  <span>{item.q}</span>
                  <ChevronDown size={16} style={{ transform: isOpen ? "rotate(180deg)" : "none", transition: "transform 0.15s" }} />
                </button>
                {isOpen && (
                  <div style={{ padding: "0 18px 16px", fontSize: 13.5, color: "var(--text-secondary)", lineHeight: 1.6 }}>
                    {item.a}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </section>

      {/* Deep-Space Blue Footer + Oversized Dotted Wordmark */}
      <footer style={{ background: "#00171f", color: "rgba(255,255,255,0.78)", padding: "56px 24px 28px" }}>
        <div
          style={{
            maxWidth: 1140,
            margin: "0 auto",
            display: "flex",
            justifyContent: "space-between",
            flexWrap: "wrap",
            gap: 24,
            paddingBottom: 36,
            borderBottom: "1px dashed rgba(0,168,232,0.3)",
          }}
        >
          <div style={{ maxWidth: 360 }}>
            <div style={{ display: "flex", alignItems: "center", gap: 8, color: "#fff", fontWeight: 700, fontSize: 16, marginBottom: 10 }}>
              <Network size={18} color="#00a8e8" />
              <span className="mono">MemoryMesh</span>
            </div>
            <p style={{ margin: 0, fontSize: 13, lineHeight: 1.6, color: "rgba(255,255,255,0.65)" }}>
              Conflict-aware, bi-temporal, event-sourced memory infrastructure for AI agents. Runs 100% locally in
              SQLite with MCP integration.
            </p>
          </div>

          <div style={{ display: "flex", gap: 12, alignItems: "flex-start" }}>
            <button
              type="button"
              onClick={() => onEnterExplorer(undefined, "graph")}
              style={{
                background: "#00a8e8",
                color: "#00171f",
                border: "none",
                borderRadius: 6,
                padding: "9px 16px",
                fontWeight: 700,
                cursor: "pointer",
              }}
            >
              Open Workspace →
            </button>
            <button
              type="button"
              onClick={() => onEnterExplorer(undefined, "wiki")}
              style={{
                background: "rgba(255,255,255,0.08)",
                color: "#fff",
                border: "1px solid rgba(255,255,255,0.2)",
                borderRadius: 6,
                padding: "9px 16px",
                fontWeight: 600,
                cursor: "pointer",
              }}
            >
              Knowledge Wiki
            </button>
          </div>
        </div>

        <div
          className="mono"
          style={{
            maxWidth: 1140,
            margin: "24px auto 0",
            textAlign: "center",
            fontSize: "clamp(42px, 9vw, 118px)",
            fontWeight: 900,
            letterSpacing: "0.04em",
            color: "transparent",
            WebkitTextStroke: "1.5px rgba(0, 168, 232, 0.32)",
            userSelect: "none",
            lineHeight: 1,
          }}
        >
          MEMORYMESH
        </div>
      </footer>

      {/* Pinned Floating Bottom Prompt Bar */}
      <form
        onSubmit={handlePromptSubmit}
        style={{
          position: "fixed",
          bottom: 16,
          left: "50%",
          transform: "translateX(-50%)",
          width: "min(620px, calc(100vw - 28px))",
          background: "rgba(255, 255, 255, 0.96)",
          backdropFilter: "blur(10px)",
          border: "1.5px dashed #007ea7",
          borderRadius: 12,
          padding: "8px 10px 8px 14px",
          display: "flex",
          alignItems: "center",
          gap: 10,
          boxShadow: "0 16px 40px rgba(0, 23, 31, 0.22)",
          zIndex: 60,
        }}
      >
        <Search size={16} color="#007ea7" style={{ flexShrink: 0 }} />
        <input
          value={promptInput}
          onChange={(e) => setPromptInput(e.target.value)}
          placeholder={SAMPLE_PROMPTS[promptIdx]}
          style={{
            flex: 1,
            border: "none",
            outline: "none",
            background: "transparent",
            fontSize: 13.5,
            color: "#00171f",
          }}
        />
        <button
          type="submit"
          style={{
            background: "#003459",
            color: "#fff",
            border: "none",
            borderRadius: 8,
            padding: "7px 12px",
            fontWeight: 700,
            fontSize: 12,
            cursor: "pointer",
            display: "inline-flex",
            alignItems: "center",
            gap: 5,
          }}
        >
          Ask <ArrowRight size={13} />
        </button>
      </form>
    </div>
  );
}
