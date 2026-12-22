import {
  ArrowDown,
  ArrowRight,
  Check,
  ChevronDown,
  Copy,
  Network,
  X,
} from "lucide-react";
import { type FormEvent, useEffect, useState } from "react";
import type { OverviewResponse, ViewMode } from "../../types/memory";
import { useBlurRevealContainer, useTypewriter } from "../../hooks/useScrollEffects";
import { FeatureBentoGrid } from "./FeatureBentoGrid";
import { FooterWordmark } from "./FooterWordmark";
import { HeroGraphDebugger } from "./HeroGraphDebugger";
import { MorphingWireframe3D } from "./MorphingWireframe3D";
import { TrustSection } from "./TrustSection";

export interface LandingPageProps {
  overview: OverviewResponse | null;
  apiOnline: boolean;
  onEnterExplorer: (initialQuery?: string, initialMode?: ViewMode, openModal?: "connect" | "ingest") => void;
  onOpenDocs: () => void;
}

const INSTALL_CMDS = {
  pip: "pip install git+https://github.com/mujju-212/memorymesh.git",
  uv: "uv tool install git+https://github.com/mujju-212/memorymesh.git",
} as const;

const VERIFY_CMD = "memorymesh doctor && memorymesh scan .";

function InstallCmdDisplay({ pkgMgr }: { pkgMgr: "pip" | "uv" }) {
  const prefix = pkgMgr === "pip" ? "$ pip install git+https://github.com/" : "$ uv tool install git+https://github.com/";
  return (
    <>
      <span className="mm-nowrap">{prefix}</span>
      <br className="mm-mob-cli-br" />
      <span className="mm-nowrap">mujju-212/memorymesh.git</span>
    </>
  );
}

const SETUP_TABS = [
  { id: "claude", label: "Claude Code", cmd: "memorymesh setup claude-code --global" },
  { id: "cursor", label: "Cursor", cmd: "memorymesh setup cursor --global" },
  { id: "windsurf", label: "Windsurf", cmd: "memorymesh setup windsurf --global" },
  { id: "vscode", label: "VS Code", cmd: "memorymesh setup vscode --global" },
  { id: "antigravity", label: "Antigravity", cmd: "memorymesh setup antigravity --global" },
  { id: "codex", label: "Codex CLI", cmd: "memorymesh setup codex --global" },
  { id: "gemini", label: "Gemini CLI", cmd: "memorymesh setup gemini-cli --global" },
  { id: "zed", label: "Zed", cmd: "memorymesh setup zed --global" },
];

const HOW_IT_WORKS = [
  {
    id: "capture",
    num: "01",
    title: "Learn from conversations & repos",
    body: "Capture structured claims from MCP agents alongside deterministic local AST/manifest scanners and rule-based extractors—with zero hidden LLM calls. Proposals, pending decisions, and confirmed updates are separated automatically so tentative ideas never overwrite production truth.",
  },
  {
    id: "resolve",
    num: "02",
    title: "Resolve conflicts & track time",
    body: "Every claim carries valid time, recorded time, source authority, and a verbatim quote. When facts evolve, old beliefs transition to HISTORICAL instead of being deleted; when equal-trust sources disagree, MemoryMesh flags a DISPUTE instead of guessing.",
  },
  {
    id: "query",
    num: "03",
    title: "Query with proof across agents",
    body: "Ask what is true today, what was true last month (as_of), or what conflicts right now. Every answer includes exact evidence quotes, auto-generated Wiki pages, and token-budgeted context over 13 core / 26 full MCP tools.",
  },
];

const COMPARISON_ROWS = [
  {
    cap: "Conflict resolution & dispute queue",
    mm: { icon: "✓", kind: "yes", text: "Deterministic · 0% stale-leak (synthetic suite¹)" },
    graphify: { icon: "◐", kind: "part", text: "Repo memory notes; no dispute ladder" },
    rag: { icon: "✕", kind: "no", text: "76.6% exact · 43.8% stale-leak (42-case¹)" },
    append: { icon: "✕", kind: "no", text: "11.9% exact · 92.8% stale-leak (320-case¹)" },
  },
  {
    cap: "Bi-temporal time travel (as_of / diff)",
    mm: { icon: "✓", kind: "yes", text: "Valid-time + recorded-time replay" },
    graphify: { icon: "✕", kind: "no", text: "Mutable snapshot rebuilt on push" },
    rag: { icon: "✕", kind: "no", text: "Not supported" },
    append: { icon: "✕", kind: "no", text: "Not supported" },
  },
  {
    cap: "Proposal vs. confirmed state",
    mm: { icon: "✓", kind: "yes", text: "Isolates proposals & pending decisions" },
    graphify: { icon: "✕", kind: "no", text: "Not built-in" },
    rag: { icon: "✕", kind: "no", text: "Treats suggestions as active facts" },
    append: { icon: "✕", kind: "no", text: "Treats suggestions as active facts" },
  },
  {
    cap: "Static code symbols (QuickCart test²)",
    mm: { icon: "◐", kind: "part", text: "2,193 nodes · 2,620 edges (zero-dep polyglot)" },
    graphify: { icon: "✓", kind: "yes", text: "2,610 nodes · 6,045 edges (40-lang tree-sitter)" },
    rag: { icon: "✕", kind: "no", text: "Flat text chunks only" },
    append: { icon: "✕", kind: "no", text: "Not supported" },
  },
  {
    cap: "Knowledge & Repo Wiki",
    mm: { icon: "✓", kind: "yes", text: "Living belief + subsystem Wiki (0\u00A0LLM\u00A0cost)" },
    graphify: { icon: "✓", kind: "yes", text: "Deep cloud-LLM prose onboarding Wiki" },
    rag: { icon: "✕", kind: "no", text: "None" },
    append: { icon: "✕", kind: "no", text: "None" },
  },
  {
    cap: "User deletion & rollback (Forget/Undo)",
    mm: { icon: "✓", kind: "yes", text: "Hard GDPR tombstone + 1-click Undo ledger" },
    graphify: { icon: "◐", kind: "part", text: "Delete repo / note manually" },
    rag: { icon: "◐", kind: "part", text: "Manual vector deletion" },
    append: { icon: "✕", kind: "no", text: "Append-only" },
  },
  {
    cap: "Privacy & local execution",
    mm: { icon: "✓", kind: "yes", text: "Local SQLite WAL · sub-ms recall · 0\u00A0telemetry" },
    graphify: { icon: "✓", kind: "yes", text: "Open-source CLI + optional cloud" },
    rag: { icon: "◐", kind: "part", text: "Often requires cloud vector DB" },
    append: { icon: "✓", kind: "yes", text: "Local log" },
  },
];

const FAQS = [
  {
    q: "How is MemoryMesh different from vector RAG or chat-history memory?",
    a: "Vector RAG retrieves semantically similar chunks—so if January says Flask and March says FastAPI, it hands both to the LLM and hopes for the best. MemoryMesh maintains an event-sourced, bi-temporal belief graph that supersedes outdated facts, isolates tentative proposals, rejects low-trust rumors, and flags genuine disputes with verbatim quotes.",
  },
  {
    q: "Does it run completely locally without cloud uploads?",
    a: "Yes. By default everything lives inside one single-file SQLite database (~/.memorymesh/memory.db) shared by all your agents with sub-millisecond local recall and zero telemetry. When you want multi-machine sync across laptops, you can optionally link your own Vercel + Supabase Cloud Sync hub with a revocable personal token.",
  },
  {
    q: "Can multiple AI agents share the same memory?",
    a: "Yes. MemoryMesh exposes a 13 core / 26 full MCP tool server (stdio & HTTP) and tracks per-agent identity and authority tiers. What Claude Code learns in one session is immediately queryable with full provenance by Cursor, Windsurf, VS Code, Antigravity, Codex, Zed, or any other MCP client.",
  },
  {
    q: "What happens when two reliable sources disagree?",
    a: "Instead of silently picking one or hallucinating a merge, MemoryMesh marks both claims DISPUTED, sets abstain=true on ambiguous queries, and surfaces both quotes side-by-side in the Disputes & Wiki views until resolved.",
  },
  {
    q: "How does the Knowledge Wiki work?",
    a: "MemoryMesh automatically synthesizes a readable Wiki page for every entity and connected repository—organizing active verified beliefs, open disputes, proposals, architectural decisions, historical changes, and linked README context in one place.",
  },
  {
    q: "What are the runtime requirements, scale limits, and how do I uninstall?",
    a: "MemoryMesh requires Python 3.11+ and runs with zero required LLM API keys. It is tested on repositories with 5,000+ files and thousands of beliefs using SQLite WAL + FTS5. To uninstall cleanly, run pip uninstall memorymesh and remove ~/.memorymesh.",
  },
];

const SAMPLE_PROMPTS = [
  "Ask about decisions, files, or disputes...",
  "Which database is active right now?",
  "Show unresolved disputes & conflicts",
  "Search files, symbols, or beliefs...",
];

function StatusGlyph({ kind, icon }: { kind: string; icon: string }) {
  if (kind === "part") {
    return (
      <span className="mm-st-ic part" aria-label="Partial support">
        <svg width="13" height="13" viewBox="0 0 14 14" fill="none" aria-hidden="true">
          <circle cx="7" cy="7" r="5.5" stroke="currentColor" strokeWidth="1.5" />
          <path d="M7 1.5A5.5 5.5 0 0 0 7 12.5V1.5Z" fill="currentColor" />
        </svg>
      </span>
    );
  }
  return <span className={`mm-st-ic ${kind}`}>{icon}</span>;
}

export function LandingPage({ overview, apiOnline, onEnterExplorer, onOpenDocs }: LandingPageProps) {
  const rootRef = useBlurRevealContainer();
  const cmpTitle = useTypewriter("Belief engine vs. vector chunks.");
  const ctaTitle = useTypewriter("Give every coding agent one verified memory.");

  const [bannerOpen, setBannerOpen] = useState(true);
  const [pkgMgr, setPkgMgr] = useState<"pip" | "uv">("pip");
  const [setupIdx, setSetupIdx] = useState(0);
  const [copied, setCopied] = useState(false);
  const [heroCliCopied, setHeroCliCopied] = useState(false);
  const [verifyCopied, setVerifyCopied] = useState(false);
  const [installCopied, setInstallCopied] = useState(false);
  const [activeStep, setActiveStep] = useState(0);
  const [openFaq, setOpenFaq] = useState<number>(0);
  const [showAllMobileCmp, setShowAllMobileCmp] = useState(false);
  const [promptIdx, setPromptIdx] = useState(0);
  const [promptInput, setPromptInput] = useState("");

  useEffect(() => {
    const t = window.setInterval(() => setPromptIdx((i) => (i + 1) % SAMPLE_PROMPTS.length), 3800);
    return () => window.clearInterval(t);
  }, []);

  const currentSetup = SETUP_TABS[setupIdx];
  const activeInstall = INSTALL_CMDS[pkgMgr];

  const copyText = (text: string, onDone: () => void) => {
    if (navigator.clipboard?.writeText) {
      navigator.clipboard.writeText(text).then(onDone).catch(onDone);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } catch {
        /* noop */
      }
      document.body.removeChild(ta);
      onDone();
    }
  };

  const handlePromptSubmit = (e: FormEvent) => {
    e.preventDefault();
    const q = promptInput.trim() || SAMPLE_PROMPTS[promptIdx];
    onEnterExplorer(q, "graph");
  };

  const factCount = overview?.counts.facts ?? 0;
  const disputeCount = overview?.counts.disputes ?? 0;

  return (
    <div ref={rootRef} className="mm-landing-root">
      {/* Slim Light Announcement Strip */}
      {bannerOpen && (
        <div className="mm-announcement">
          <span className="mono mm-announcement-badge">v0.1.0</span>
          <span className="mm-ann-desktop">Bi-temporal memory for AI coding agents &amp; repos</span>
          <span className="mm-ann-mobile">Bi-temporal agent memory</span>
          <button type="button" className="mm-announcement-link" onClick={() => onEnterExplorer(undefined, "wiki")}>
            <span className="mm-ann-desktop">Knowledge Wiki</span>
            <span className="mm-ann-mobile">Wiki</span>
            <ArrowRight size={12} />
          </button>
          <button
            type="button"
            className="mm-announcement-close"
            onClick={() => setBannerOpen(false)}
            aria-label="Dismiss announcement"
          >
            <X size={13} />
          </button>
        </div>
      )}

      {/* Sticky Frosted Light Header */}
      <header className="mm-landing-header">
        <div className="mm-landing-header-inner">
          <div className="mm-brand-lockup">
            <span className="mm-brand-icon">
              <Network size={15} color="#ffffff" />
            </span>
            <span className="mono">MemoryMesh</span>
          </div>

          <nav className="mm-landing-nav" aria-label="Landing navigation">
            <a href="#how-it-works" className="mm-landing-anchor">How it works</a>
            <a href="#features" className="mm-landing-anchor">Features</a>
            <a href="#compare" className="mm-landing-anchor">Compare</a>
            <a href="#trust" className="mm-landing-anchor">Trust</a>
            <button type="button" className="mm-nav-docs-btn" onClick={onOpenDocs}>
              Docs
            </button>
            <button type="button" className="mm-landing-sync-btn" onClick={() => onEnterExplorer(undefined, "sync")}>
              Cloud Sync
            </button>
            <a
              href="https://github.com/mujju-212/memorymesh"
              target="_blank"
              rel="noreferrer"
              className="mm-landing-anchor"
            >
              GitHub ↗
            </a>
          </nav>

          <div className="mm-landing-actions">
            <div className="mm-mobile-nav-links" aria-label="Quick links">
              <button type="button" className="mm-mobile-nav-link" onClick={onOpenDocs}>
                Docs
              </button>
              <a
                href="https://github.com/mujju-212/memorymesh"
                target="_blank"
                rel="noreferrer"
                className="mm-mobile-nav-link"
              >
                GitHub
              </a>
            </div>
            {apiOnline && (
              <span className="mono mm-landing-stats">
                <span className="mm-live-dot" />
                {factCount.toLocaleString()} {factCount === 1 ? "fact" : "facts"} · {disputeCount} {disputeCount === 1 ? "dispute" : "disputes"}
              </span>
            )}
            <button type="button" className="mm-header-cta" onClick={() => onEnterExplorer(undefined, "graph")}>
              Live Explorer <ArrowRight size={14} />
            </button>
          </div>
        </div>
      </header>

      {/* 1. Light Architectural Hero — Swiss Drafting Table × Live Belief Debugger */}
      <section className="mm-hero">
        <div className="mm-hero-grid" aria-hidden="true" />
        <div className="mm-hero-wash" aria-hidden="true" />

        <div className="mm-rail-column">
          {/* Centered Authoritative Copy Stack */}
          <div className="mm-hero-header">
            <div className="mono mm-hero-eyebrow" aria-label="Event-sourced belief graph, Local SQLite, Apache 2.0">
              <span className="mm-eyebrow-chip"><span className="mm-eyebrow-dot" />Event-sourced belief graph</span>
              <span className="mm-eyebrow-chip">Local SQLite</span>
              <span className="mm-eyebrow-chip">Apache 2.0</span>
            </div>

            <h1 className="mm-hero-title">
              Shared, conflict-aware memory for AI agents.
            </h1>

            <p className="mm-hero-sub">
              Turn conversations, decisions, and local codebases into a bi-temporal belief graph with time travel, dispute detection, and verbatim proof.
            </p>

            <div className="mm-hero-actions">
              <button type="button" className="mm-btn-hero-primary" onClick={() => onEnterExplorer(undefined, "graph")}>
                Try Live Explorer <ArrowRight size={14} />
              </button>

              <a href="#quick-setup" className="mm-btn-hero-secondary" style={{ textDecoration: "none" }}>
                Install &amp; Agent Setup <ArrowDown size={14} />
              </a>
            </div>
          </div>

          {/* Interactive Light-Mode Graph & Provenance Debugger Centerpiece */}
          <div className="mm-hero-stage-wrap">
            <HeroGraphDebugger
              factCount={factCount}
              disputeCount={disputeCount}
              apiOnline={apiOnline}
              promptPlaceholder={SAMPLE_PROMPTS[promptIdx]}
              promptInput={promptInput}
              onPromptChange={setPromptInput}
              onPromptSubmit={handlePromptSubmit}
              onOpenWorkspace={() => onEnterExplorer(undefined, "graph")}
            />
          </div>

          {/* Unified 2-Step Quickstart Strip (Step 1: Install + Step 2: Wire Agent) */}
          <div id="quick-setup" className="mm-hero-strip">
            <div className="mm-setup-box">
              {/* Step 1: Install CLI */}
              <div className="mm-setup-step1">
                <div className="mm-setup-head">
                  <span className="mono mm-works-label">
                    Step 1 · Install locally <span className="mm-py-badge">Python 3.11+<span className="mm-ann-desktop"> · v0.1.0</span></span>
                  </span>
                  <div className="mm-pkg-toggle mono" role="tablist" aria-label="Install package manager">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={pkgMgr === "pip"}
                      className={`mm-pkg-btn${pkgMgr === "pip" ? " active" : ""}`}
                      onClick={() => setPkgMgr("pip")}
                    >
                      pip
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={pkgMgr === "uv"}
                      className={`mm-pkg-btn${pkgMgr === "uv" ? " active" : ""}`}
                      onClick={() => setPkgMgr("uv")}
                    >
                      uv
                    </button>
                  </div>
                </div>
                <div className="mm-setup-cmd-row">
                  <code className="mono mm-setup-cmd"><InstallCmdDisplay pkgMgr={pkgMgr} /></code>
                  <button
                    type="button"
                    className="mm-copy-btn mono"
                    onClick={() =>
                      copyText(activeInstall, () => {
                        setHeroCliCopied(true);
                        window.setTimeout(() => setHeroCliCopied(false), 1800);
                      })
                    }
                  >
                    {heroCliCopied ? <Check size={12} /> : <Copy size={12} />}
                    <span>{heroCliCopied ? "Copied" : "Copy"}</span>
                  </button>
                </div>
              </div>

              <div className="mm-setup-divider" />

              {/* Step 2: Wire Agent */}
              <div className="mm-setup-step2">
                <div className="mm-setup-head">
                  <span className="mono mm-works-label">Step 2 · Wire your agent globally</span>
                  <div className="mm-setup-tabs" role="tablist" aria-label="Agent setup commands">
                    {SETUP_TABS.map((t, i) => (
                      <button
                        key={t.id}
                        type="button"
                        role="tab"
                        aria-selected={setupIdx === i}
                        onClick={() => setSetupIdx(i)}
                        className={`mono mm-setup-tab${setupIdx === i ? " active" : ""}`}
                      >
                        {t.label}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="mm-setup-cmd-row">
                  <code className="mono mm-setup-cmd">$ {currentSetup.cmd}</code>
                  <button
                    type="button"
                    className="mm-copy-btn mono"
                    onClick={() =>
                      copyText(currentSetup.cmd, () => {
                        setCopied(true);
                        window.setTimeout(() => setCopied(false), 1600);
                      })
                    }
                  >
                    {copied ? <Check size={12} /> : <Copy size={12} />}
                    <span>{copied ? "Copied" : "Copy"}</span>
                  </button>
                </div>
                <div className="mono mm-setup-hint">
                  Writes a local stdio MCP entry to your agent&apos;s config · macOS, Linux &amp; Windows
                </div>
              </div>

              <div className="mm-setup-divider" />

              {/* Step 3: Verify & Index Repo */}
              <div className="mm-setup-step3">
                <div className="mm-setup-head">
                  <span className="mono mm-works-label">Step 3 · Verify &amp; index your repo</span>
                </div>
                <div className="mm-setup-cmd-row">
                  <code className="mono mm-setup-cmd">$ {VERIFY_CMD}</code>
                  <button
                    type="button"
                    className="mm-copy-btn mono"
                    onClick={() =>
                      copyText(VERIFY_CMD, () => {
                        setVerifyCopied(true);
                        window.setTimeout(() => setVerifyCopied(false), 1600);
                      })
                    }
                  >
                    {verifyCopied ? <Check size={12} /> : <Copy size={12} />}
                    <span>{verifyCopied ? "Copied" : "Copy"}</span>
                  </button>
                </div>
                <div className="mono mm-setup-hint">
                  Confirms MCP wiring, scans manifests, AST &amp; git history · restart your agent to load MCP
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>

      {/* 2. HOW IT WORKS — 3-Step Accordion + Morphing 3D Wireframe */}
      <section id="how-it-works" className="mm-section" style={{ paddingTop: "clamp(36px, 4.5vw, 56px)" }}>
        <div className="mm-container">
          <div className="mm-eyebrow">How it works</div>
          <div className="mm-how-row">
            <div className="mm-steps">
              <div className="mm-steplist">
                {HOW_IT_WORKS.map((step, idx) => {
                  const active = activeStep === idx;
                  return (
                    <div key={step.id}>
                      {idx > 0 && <hr className="mm-rule" />}
                      <div
                        className={`mm-step${active ? " on" : ""}`}
                        tabIndex={0}
                        role="button"
                        aria-expanded={active}
                        onClick={() => setActiveStep(idx)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" || e.key === " ") {
                            e.preventDefault();
                            setActiveStep(idx);
                          } else if (e.key === "ArrowDown") {
                            e.preventDefault();
                            setActiveStep((idx + 1) % HOW_IT_WORKS.length);
                          } else if (e.key === "ArrowUp") {
                            e.preventDefault();
                            setActiveStep((idx - 1 + HOW_IT_WORKS.length) % HOW_IT_WORKS.length);
                          }
                        }}
                      >
                        <h2><span className="mono mm-step-num">{step.num}</span>{step.title}</h2>
                        <div className="mm-stepbody">
                          <p>{step.body}</p>
                        </div>
                      </div>
                    </div>
                  );
                })}
              </div>

              <button type="button" className="mm-learn" onClick={onOpenDocs}>
                Read the docs <ArrowRight size={15} className="mm-arrow" />
              </button>
            </div>

            <div className="mm-slot">
              <MorphingWireframe3D activeStep={activeStep} />
            </div>
          </div>
        </div>
      </section>

      {/* 3. FEATURES BENTO GRID */}
      <FeatureBentoGrid onEnterExplorer={onEnterExplorer} />

      {/* 4. SIDE BY SIDE COMPARISON TABLE */}
      <section id="compare" className="mm-section">
        <div className="mm-container">
          <div className="mm-eyebrow">Side by side</div>
          <div className="mm-sec-head">
            <div>
              <h2 ref={cmpTitle.ref} className="mm-sec-title">
                {cmpTitle.text}
              </h2>
              <p className="mm-sec-sub">
                Honest trade-offs across deterministic conflict resolution, bi-temporal replay, static code symbols, and local-first privacy.
              </p>
            </div>
            <button type="button" className="mm-btn-ghost" onClick={onOpenDocs}>
              Architecture &amp; eval docs <ArrowRight size={13} />
            </button>
          </div>

          <div className="mm-compare-wrap mm-blur-reveal">
            <table className="mm-cmp-table">
              <thead>
                <tr>
                  <th>Capability</th>
                  <th className="hl"><span className="mm-vendor-head"><span className="mm-v-icon mm">M</span>MemoryMesh</span></th>
                  <th><span className="mm-vendor-head"><span className="mm-v-icon gr">G</span>Graphify</span></th>
                  <th><span className="mm-vendor-head"><span className="mm-v-icon rag">V</span>Vector RAG</span></th>
                  <th><span className="mm-vendor-head"><span className="mm-v-icon ap">A</span>Append-Only</span></th>
                </tr>
              </thead>
              <tbody>
                {COMPARISON_ROWS.map((row) => (
                  <tr key={row.cap}>
                    <td className="mm-cap-name">{row.cap}</td>
                    <td className="hl">
                      <span className="mm-st"><StatusGlyph kind={row.mm.kind} icon={row.mm.icon} />{row.mm.text}</span>
                    </td>
                    <td>
                      <span className="mm-st"><StatusGlyph kind={row.graphify.kind === "yes" ? "yes-muted" : row.graphify.kind} icon={row.graphify.icon} />{row.graphify.text}</span>
                    </td>
                    <td>
                      <span className="mm-st"><StatusGlyph kind={row.rag.kind === "yes" ? "yes-muted" : row.rag.kind} icon={row.rag.icon} />{row.rag.text}</span>
                    </td>
                    <td>
                      <span className="mm-st"><StatusGlyph kind={row.append.kind === "yes" ? "yes-muted" : row.append.kind} icon={row.append.icon} />{row.append.text}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          {/* Mobile-Only Stacked Comparison Cards (<= 640px, zero horizontal clipping) */}
          <div className="mm-cmp-mobile-cards" aria-label="Capability comparison cards">
            {(showAllMobileCmp ? COMPARISON_ROWS : COMPARISON_ROWS.slice(0, 3)).map((row) => (
              <div key={`mob-cmp-${row.cap}`} className="mm-cmp-mob-card">
                <div className="mm-cmp-mob-title">{row.cap}</div>
                <div className="mm-cmp-mob-row hl">
                  <span className="mono mm-cmp-mob-vendor">MemoryMesh</span>
                  <span className="mm-st"><StatusGlyph kind={row.mm.kind} icon={row.mm.icon} />{row.mm.text}</span>
                </div>
                <div className="mm-cmp-mob-row">
                  <span className="mono mm-cmp-mob-vendor">Graphify</span>
                  <span className="mm-st"><StatusGlyph kind={row.graphify.kind === "yes" ? "yes-muted" : row.graphify.kind} icon={row.graphify.icon} />{row.graphify.text}</span>
                </div>
                <div className="mm-cmp-mob-row">
                  <span className="mono mm-cmp-mob-vendor">Vector RAG</span>
                  <span className="mm-st"><StatusGlyph kind={row.rag.kind === "yes" ? "yes-muted" : row.rag.kind} icon={row.rag.icon} />{row.rag.text}</span>
                </div>
                <div className="mm-cmp-mob-row">
                  <span className="mono mm-cmp-mob-vendor">Append-Only</span>
                  <span className="mm-st"><StatusGlyph kind={row.append.kind === "yes" ? "yes-muted" : row.append.kind} icon={row.append.icon} />{row.append.text}</span>
                </div>
              </div>
            ))}
            <button
              type="button"
              className="mm-cmp-mob-toggle mono"
              onClick={() => setShowAllMobileCmp((v) => !v)}
            >
              {showAllMobileCmp ? "Show fewer comparisons ↑" : `Show all ${COMPARISON_ROWS.length} comparisons (+${COMPARISON_ROWS.length - 3} more) ↓`}
            </button>
          </div>

          <p className="mm-cmp-footnote">
            <span className="mono">¹</span> Internal synthetic suites (<a href="https://github.com/mujju-212/memorymesh/tree/main/eval" target="_blank" rel="noreferrer" className="mm-fn-link">eval/ on GitHub ↗</a>): 320 generated + 64 held-out deterministic policy cases (and 42-case temporal superseding comparison vs. top-k dense Vector RAG baseline). Real-world accuracy depends on extractor precision and source quality.
            <span className={showAllMobileCmp ? "mm-fn2-block" : "mm-fn2-desktop mm-fn2-block"}>
              <span className="mono">²</span> QuickCart polyglot benchmark repo (<button type="button" className="mm-fn-link mm-fn-btn" onClick={onOpenDocs}>Architecture &amp; eval docs ↗</button>).
            </span>
          </p>

          <div className="mm-install-bar mm-blur-reveal">
            <div className="mm-install-left">
              <div className="mm-install-label">Try it on your own repo</div>
              <button
                type="button"
                className="mm-cmd-btn mono"
                title={activeInstall}
                onClick={() =>
                  copyText(activeInstall, () => {
                    setInstallCopied(true);
                    window.setTimeout(() => setInstallCopied(false), 1800);
                  })
                }
              >
                <span className="mm-hero-cli-text"><InstallCmdDisplay pkgMgr={pkgMgr} /></span>
                <span className="mm-cli-copy">
                  {installCopied ? <Check size={12} /> : <Copy size={12} />}
                  <span>{installCopied ? "Copied" : "Copy"}</span>
                </span>
              </button>
            </div>
            <div className="mm-install-actions">
              <button type="button" className="mm-pill-primary" onClick={() => onEnterExplorer(undefined, "graph")}>
                Try Live Explorer <ArrowRight size={14} className="mm-pill-arrow" />
              </button>
              <a
                href="https://github.com/mujju-212/memorymesh/tree/main/eval"
                target="_blank"
                rel="noreferrer"
                className="mm-btn-ghost"
                style={{ textDecoration: "none" }}
              >
                Inspect eval/ ↗
              </a>
            </div>
          </div>
        </div>
      </section>

      {/* 5. TRUST & PRIVACY SECTION */}
      <TrustSection onOpenDocs={onOpenDocs} />

      {/* 6. FAQ ACCORDION */}
      <section id="faq" className="mm-section" style={{ paddingTop: 16 }}>
        <div className="mm-container">
          <div className="mm-faq-grid">
            <div className="mm-faq-header">
              <div className="mm-eyebrow">FAQ</div>
              <h2 className="mm-sec-title" style={{ marginBottom: 12 }}>Frequently asked questions.</h2>
              <p className="mm-sec-sub" style={{ marginTop: 0 }}>
                Clear answers on local storage, MCP tools, and how beliefs stay accurate.
              </p>
            </div>
            <div className="mm-faq-list">
              {FAQS.map((item, i) => {
                const isOpen = openFaq === i;
                return (
                  <div key={item.q} className={`mm-faq-item${isOpen ? " open" : ""}`}>
                    <button type="button" className="mm-faq-trigger" onClick={() => setOpenFaq(isOpen ? -1 : i)}>
                      <span>{item.q}</span>
                      <ChevronDown size={16} className="mm-faq-chev" />
                    </button>
                    {isOpen && <div className="mm-faq-body">{item.a}</div>}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </section>

      {/* 7. DIAGONAL-HATCHED CTA SECTION */}
      <section className="mm-cta-section">
        <div className="mm-cta-hatch-frame">
          <div className="mm-cta-inner">
            <div className="mm-cta-wrap">
              <h2 ref={ctaTitle.ref} className="mm-cta-lead">
                {ctaTitle.text}
              </h2>
              <div className="mm-cta-sub mono" aria-label="Local SQLite, No account required, Apache 2.0">
                <span className="mm-cta-chip">Local SQLite</span>
                <span className="mm-cta-chip">No account required</span>
                <span className="mm-cta-chip">Apache 2.0</span>
              </div>
              <div className="mm-cta-actions">
                <button type="button" className="mm-pill-primary lg" onClick={() => onEnterExplorer(undefined, "graph")}>
                  Try Live Explorer <ArrowRight size={16} className="mm-pill-arrow" />
                </button>
                <a
                  href="https://github.com/mujju-212/memorymesh"
                  target="_blank"
                  rel="noreferrer"
                  className="mm-btn-cta-secondary"
                >
                  Star on GitHub
                </a>
              </div>
              <button
                type="button"
                className="mono mm-hero-cli-pill mm-cta-cli"
                onClick={() =>
                  copyText(activeInstall, () => {
                    setInstallCopied(true);
                    window.setTimeout(() => setInstallCopied(false), 1800);
                  })
                }
                title={activeInstall}
              >
                <span className="mm-hero-cli-text"><InstallCmdDisplay pkgMgr={pkgMgr} /></span>
                <span className="mm-cli-copy">
                  {installCopied ? <Check size={12} /> : <Copy size={12} />}
                  <span>{installCopied ? "Copied" : "Copy"}</span>
                </span>
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* 8. DEEP-SPACE FOOTER + 5-LAYER DOTTED WORDMARK */}
      <footer className="mm-site-footer">
        <div className="mm-ft-top">
          <div className="mm-ft-brand">
            <div className="mm-ft-brand-title">
              <Network size={18} color="#818cf8" />
              <span className="mono">MemoryMesh</span>
            </div>
            <p className="mm-ft-brand-sub">
              Conflict-aware, bi-temporal, event-sourced memory infrastructure for AI agents. Runs 100% locally in
              SQLite with 13 core / 26 full MCP tools and optional Vercel + Supabase cloud sync.
            </p>
          </div>
          <div className="mm-ft-actions">
            <button type="button" className="mm-ft-btn-sky" onClick={() => onEnterExplorer(undefined, "graph")}>
              Try Live Explorer <ArrowRight size={14} />
            </button>
            <button type="button" className="mm-ft-btn-ghost" onClick={() => onEnterExplorer(undefined, "wiki")}>
              Knowledge Wiki
            </button>
          </div>
        </div>

        <div className="mm-ft-links">
          <div className="mm-ft-links-left">
            <a href="#how-it-works">How it works</a>
            <a href="#features">Features</a>
            <a href="#compare">Compare</a>
            <a href="#trust">Trust</a>
            <a href="#faq">FAQ</a>
            <button type="button" onClick={() => onEnterExplorer(undefined, "sync")}>
              Cloud Sync
            </button>
            <button type="button" onClick={() => onEnterExplorer(undefined, "wiki")}>
              Wiki
            </button>
            <button type="button" onClick={onOpenDocs}>
              Docs
            </button>
            <a href="https://github.com/mujju-212/memorymesh" target="_blank" rel="noreferrer">
              GitHub ↗
            </a>
          </div>
          <span className="mm-ft-copy mono">
            <a href="https://github.com/mujju-212/memorymesh/blob/main/LICENSE" target="_blank" rel="noreferrer">
              Apache 2.0
            </a>
            {" · "}© 2026 MemoryMesh
          </span>
        </div>

        <FooterWordmark />
      </footer>
    </div>
  );
}
