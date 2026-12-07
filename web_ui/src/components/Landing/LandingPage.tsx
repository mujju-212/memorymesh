import {
  ArrowRight,
  Check,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Menu,
  Network,
  Search,
  X,
} from "lucide-react";
import { type FormEvent, type KeyboardEvent, type ReactNode, useEffect, useRef, useState } from "react";
import { PROOF_CARDS } from "../../data/benchmarks";
import type { OverviewResponse } from "../../types/memory";
import { BenchmarkComparison, RichText } from "./BenchmarkComparison";
import {
  CtaPerspectiveSvg,
  DriftSlideVisual,
  FooterDottedWordmark,
  IsometricTileGrid,
  LocalSqliteVisual,
  McpOrbitVisual,
  QuarantineFirewallVisual,
  QueryRoutingVisual,
  TrustGlyph,
} from "./FeatureBentoVisuals";
import { HeroLattice3D } from "./HeroLattice3D";
import { HeroShaderBackdrop } from "./HeroShaderBackdrop";

export interface LandingPageProps {
  overview: OverviewResponse | null;
  apiOnline: boolean;
  onEnterExplorer: (initialQuery?: string) => void;
}

interface SetupTarget {
  id: string;
  label: string;
  cmd: string;
  note: string;
}

const SETUP_TARGETS: SetupTarget[] = [
  {
    id: "antigravity",
    label: "Antigravity",
    cmd: "memorymesh init && memorymesh setup antigravity",
    note: "Wires 24 MCP tools + workspace hooks",
  },
  {
    id: "claude-code",
    label: "Claude Code",
    cmd: "memorymesh init && memorymesh setup claude-code",
    note: "Installs .mcp.json + session hooks",
  },
  {
    id: "codex",
    label: "Codex CLI",
    cmd: "memorymesh init && memorymesh setup codex",
    note: "Registers Codex MCP stdio server",
  },
  {
    id: "mcp-http",
    label: "MCP HTTP",
    cmd: "memorymesh hub --db .memorymesh/memory.db --port 8787",
    note: "Self-hosted Hub + Sync API (/v1/*)",
  },
  {
    id: "cli",
    label: "CLI Quickstart",
    cmd: "pip install -e ./memorymesh && memorymesh init && memorymesh ui",
    note: "Offline init + local visual explorer",
  },
];

const WORKS_WITH_TAGS = [
  "Antigravity",
  "Claude Code",
  "Codex CLI",
  "Cursor",
  "MCP 24-Tool",
  "SQLite WAL + FTS5",
];

interface WorkflowStep {
  num: string;
  tag: string;
  title: string;
  description: ReactNode;
  caption: string;
  statChip: string;
}

const WORKFLOW_STEPS: WorkflowStep[] = [
  {
    num: "01",
    tag: "ZERO LLM TOKENS",
    title: "Deterministic Repo & AST Capture",
    description: (
      <>
        Eight offline scanners parse <code>pyproject.toml</code>, <code>requirements*.txt</code>,{" "}
        <code>Dockerfile</code>, <code>docker-compose</code>, CI workflows, <code>Makefile</code>, and{" "}
        <code>.env.example</code> into 19 <code>VERIFIED_TOOL</code> predicates alongside a Python stdlib
        AST <code>CodeGraph</code>.
      </>
    ),
    caption: "NexLab backend: 4 config files -> 60 facts (5.06s) · 233 Py files -> 2,064 AST nodes (8.04s)",
    statChip: "13.10s COLD INIT + AST",
  },
  {
    num: "02",
    tag: "APPEND-ONLY LEDGER",
    title: "5-Gate Bi-Temporal & Trust Replay",
    description: (
      <>
        Every event carries <code>valid_from</code>, <code>valid_to</code>, <code>recorded_at</code>,
        verbatim source quotes, and authority tiers. Conflicting claims pass through contradiction,
        supersession, cascade, and quarantine gates for exact <code>as_of</code> and <code>diff</code> replay.
      </>
    ),
    caption: "Eval suites: 64/64 & 320/320 accuracy · 0.0% stale leakage · 228.8 ms 5k p95",
    statChip: "0.0% STALE LEAKAGE",
  },
  {
    num: "03",
    tag: "BLAST RADIUS + RRF",
    title: "Drift Audit & Impact Recall",
    description: (
      <>
        Run <code>memorymesh verify</code> to catch live file-vs-memory drift before commits, trace
        direct and transitive reverse importers with <code>impact</code>, and pack concise{" "}
        <code>get_context</code> answers via FTS5 + vector RRF.
      </>
    ),
    caption: "app/auth/utils.py: 41 direct · 69 transitive · 5 tests in 1.43s · 232 / 1,200 tok (0 cut)",
    statChip: "1.43s BLAST RADIUS",
  },
];

interface FaqEntry {
  id: string;
  question: string;
  answer: ReactNode;
}

const FAQ_ITEMS: FaqEntry[] = [
  {
    id: "diff-graphify",
    question: "How does MemoryMesh differ from Graphify v0.9.127?",
    answer: (
      <>
        Graphify builds a broad polyglot static call and concept graph saved as a mutable{" "}
        <code>graph.json</code> snapshot. MemoryMesh is an event-sourced, bi-temporal memory database in
        local SQLite with 5-gate conflict resolution, deterministic zero-LLM config/env extraction,
        prompt-injection quarantine, and Python AST blast-radius linkage—delivering <code>8.0x</code>{" "}
        faster cold backend builds and <code>10.7x</code> faster incremental updates on NexLab.
      </>
    ),
  },
  {
    id: "zero-llm-config",
    question: "Why did Graphify report 0 pins/env on NexLab while MemoryMesh extracted 60 facts?",
    answer: (
      <>
        On NexLab (<code>953</code> files), Graphify skipped <code>.env.example</code>,{" "}
        <code>Dockerfile</code>, and returned zero nodes on <code>pyproject.toml</code>. MemoryMesh
        runs 8 deterministic repo scanners that parse 37 <code>requirements.txt</code> pins,{" "}
        <code>python:3.11-slim</code> and <code>node:20-alpine</code> Docker base images, ports{" "}
        <code>5000</code> and <code>3000</code>, and all 19 <code>.env.example</code> keys at{" "}
        <code>0</code> LLM tokens.
      </>
    ),
  },
  {
    id: "where-graphify-leads",
    question: "Where does Graphify still outperform MemoryMesh today?",
    answer: (
      <>
        Graphify leads on polyglot frontend AST extraction (yielding <code>2,633</code> TSX/TS nodes on
        NexLab and <code>6,269</code> total nodes across <code>718</code> files) as well as LLM-assisted
        PDF, diagram, and Whisper audio/video extraction. MemoryMesh focuses on Python AST{" "}
        <code>CodeGraph</code>, deterministic manifests, and verified bi-temporal project memory.
      </>
    ),
  },
  {
    id: "bi-temporal",
    question: "How does bi-temporal replay (as_of / diff) eliminate stale belief leakage?",
    answer: (
      <>
        Facts are never deleted or silently overwritten. When a dependency version, port, or design
        decision changes, higher-authority evidence transitions the prior claim to <code>HISTORICAL</code>{" "}
        with a closed <code>valid_to</code> timestamp and opens explicit <code>DISPUTED</code> queues for
        equal-trust conflicts—achieving <code>100.0%</code> accuracy and <code>0.0%</code> stale leakage
        across both 64-case held-out and 320-case conflict suites.
      </>
    ),
  },
  {
    id: "offline-sqlite",
    question: "Does MemoryMesh require an LLM API key or external cloud database?",
    answer: (
      <>
        No. Everything stores locally inside <code>.memorymesh/memory.db</code> using SQLite WAL mode,
        FTS5 lexical search, and <code>ws_claim_vec</code> embeddings. Deterministic repo scanning,
        AST building, drift verification, and all 24 MCP tools run offline with zero external API keys.
      </>
    ),
  },
  {
    id: "injection-quarantine",
    question: "How does the prompt-injection quarantine firewall protect agent recall?",
    answer: (
      <>
        Untrusted repository docs and pasted transcripts are scanned for override directives, zero-width
        Unicode characters, and suspicious HTML comments before ingestion. Flagged payloads are isolated
        as <code>QUARANTINED</code> under <code>EXTERNAL_UNTRUSTED</code> and excluded from default{" "}
        <code>get_context</code> recall.
      </>
    ),
  },
  {
    id: "deploy-and-mcp",
    question: "How do I deploy the Explorer UI or connect Antigravity, Claude Code, and Codex CLI?",
    answer: (
      <>
        Run <code>memorymesh init</code> followed by <code>memorymesh setup antigravity</code> (or{" "}
        <code>claude-code</code> / <code>codex</code>) to wire the 24-tool MCP server. Launch the local
        Explorer with <code>memorymesh ui</code>, or compile the React bundle into{" "}
        <code>memorymesh/web_static/</code> for single-binary FastAPI hosting via{" "}
        <code>memorymesh hub</code> or static CDN deployment.
      </>
    ),
  },
];

interface FabAnswer {
  title: string;
  body: ReactNode;
}

const FAB_PRESETS: Record<"speed" | "config" | "stale" | "install", FabAnswer> = {
  speed: {
    title: "NexLab Speed: 8.0x Cold · 10.7x Update",
    body: (
      <>
        Cold init + backend Python AST took <code>13.10 s</code> (vs <code>105.14 s</code> Graphify
        v0.9.127). Incremental no-op update took <code>2.25 s</code> (vs <code>24.01 s</code>), and{" "}
        <code>app/auth/utils.py</code> impact ran in <code>1.43 s</code> (vs <code>2.01 s</code>).
      </>
    ),
  },
  config: {
    title: "60 Verified Config & Env Facts at 0 LLM Tokens",
    body: (
      <>
        Captured 37 <code>requirements.txt</code> pins, <code>python:3.11-slim</code> +{" "}
        <code>node:20-alpine</code> Docker images, ports <code>5000</code>/<code>3000</code>, and 19{" "}
        <code>.env.example</code> keys—all skipped by Graphify on NexLab.
      </>
    ),
  },
  stale: {
    title: "100.0% Eval Accuracy & 0.0% Stale Leakage",
    body: (
      <>
        Passed <code>64/64</code> held-out and <code>320/320</code> conflict cases with <code>0.0%</code>{" "}
        stale leakage (vs Temporal <code>15.6%</code>, Semantic RAG <code>43.8%</code>, Static GraphRAG{" "}
        <code>68.8%</code> stale) and <code>228.8 ms</code> p95 at 5,000 files.
      </>
    ),
  },
  install: {
    title: "Local Init & Multi-Agent MCP Setup",
    body: (
      <>
        Run <code>pip install -e ./memorymesh &amp;&amp; memorymesh init &amp;&amp; memorymesh ui</code>,
        or wire Antigravity with <code>memorymesh setup antigravity</code>.
      </>
    ),
  },
};

export function LandingPage({ overview, apiOnline, onEnterExplorer }: LandingPageProps) {
  const [announceOpen, setAnnounceOpen] = useState(true);
  const [megaOpen, setMegaOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);

  const [selectedAgentId, setSelectedAgentId] = useState<string>("antigravity");
  const [agentPopoverOpen, setAgentPopoverOpen] = useState(false);
  const [copiedPrompt, setCopiedPrompt] = useState(false);

  const [activeStep, setActiveStep] = useState<0 | 1 | 2>(0);
  const [openFaq, setOpenFaq] = useState<number | null>(0);

  const [fabVisible, setFabVisible] = useState(false);
  const [fabQuery, setFabQuery] = useState("");
  const [fabAnswer, setFabAnswer] = useState<FabAnswer | null>(null);
  const [fabExpanded, setFabExpanded] = useState(false);

  const headerRef = useRef<HTMLElement | null>(null);
  const openedByHoverRef = useRef(false);
  const promptWrapRef = useRef<HTMLDivElement | null>(null);
  const proofRailRef = useRef<HTMLDivElement | null>(null);
  const fabWrapRef = useRef<HTMLDivElement | null>(null);

  const selectedAgent = SETUP_TARGETS.find((t) => t.id === selectedAgentId) ?? SETUP_TARGETS[0];
  const counts = overview?.counts;

  useEffect(() => {
    const onScroll = () => {
      setFabVisible(window.scrollY > 360);
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    const onPointerDown = (e: PointerEvent) => {
      const target = e.target as Node | null;
      if (megaOpen && headerRef.current && target && !headerRef.current.contains(target)) {
        setMegaOpen(false);
      }
      if (agentPopoverOpen && promptWrapRef.current && target && !promptWrapRef.current.contains(target)) {
        setAgentPopoverOpen(false);
      }
      if ((fabExpanded || fabAnswer) && fabWrapRef.current && target && !fabWrapRef.current.contains(target)) {
        setFabExpanded(false);
        setFabAnswer(null);
      }
    };

    const onKeyDown = (e: globalThis.KeyboardEvent) => {
      if (e.key === "Escape") {
        setMegaOpen(false);
        setAgentPopoverOpen(false);
        setMobileOpen(false);
        setFabExpanded(false);
        setFabAnswer(null);
      }
    };

    document.addEventListener("pointerdown", onPointerDown);
    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown);
      document.removeEventListener("keydown", onKeyDown);
    };
  }, [megaOpen, agentPopoverOpen, fabExpanded, fabAnswer]);

  const copyPromptCmd = () => {
    navigator.clipboard?.writeText(selectedAgent.cmd).catch(() => {});
    setCopiedPrompt(true);
    window.setTimeout(() => setCopiedPrompt(false), 1800);
  };

  const handleStepKeyDown = (e: KeyboardEvent<HTMLButtonElement>, idx: 0 | 1 | 2) => {
    if (e.key === "ArrowDown" || e.key === "ArrowRight") {
      e.preventDefault();
      setActiveStep(((idx + 1) % 3) as 0 | 1 | 2);
    } else if (e.key === "ArrowUp" || e.key === "ArrowLeft") {
      e.preventDefault();
      setActiveStep(((idx + 2) % 3) as 0 | 1 | 2);
    }
  };

  const scrollProofRail = (dir: -1 | 1) => {
    const el = proofRailRef.current;
    if (!el) return;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
    el.scrollBy({
      left: dir * 376,
      behavior: reduced ? "auto" : "smooth",
    });
  };

  const handleFabSubmit = (e: FormEvent) => {
    e.preventDefault();
    const q = fabQuery.trim();
    if (!q) {
      setFabExpanded((v) => !v);
      return;
    }
    if (apiOnline) {
      onEnterExplorer(q);
      return;
    }
    const low = q.toLowerCase();
    if (low.includes("config") || low.includes("env") || low.includes("docker") || low.includes("60")) {
      setFabAnswer(FAB_PRESETS.config);
    } else if (low.includes("stale") || low.includes("leak") || low.includes("eval") || low.includes("accuracy")) {
      setFabAnswer(FAB_PRESETS.stale);
    } else if (low.includes("install") || low.includes("setup") || low.includes("cli") || low.includes("mcp")) {
      setFabAnswer(FAB_PRESETS.install);
    } else {
      setFabAnswer(FAB_PRESETS.speed);
    }
    setFabExpanded(true);
  };

  const scrollToTop = () => {
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches ?? false;
    window.scrollTo({ top: 0, behavior: reduced ? "auto" : "smooth" });
  };

  const selectAgentFromFooter = (agentId: string) => {
    setSelectedAgentId(agentId);
    scrollToTop();
  };

  return (
    <div className="mm-page">
      {announceOpen && (
        <div className="mm-announce" role="region" aria-label="Release announcement">
          <span className="mm-announce-badge">Phases 0–5</span>
          <span className="mm-announce-text">
            Event-sourced bi-temporal memory &amp; 24-tool MCP
          </span>
          <a className="mm-announce-link" href="#benchmarks">
            953-file NexLab benchmarks →
          </a>
          <button
            type="button"
            className="mm-announce-close"
            aria-label="Dismiss announcement"
            onClick={() => setAnnounceOpen(false)}
          >
            <X size={14} />
          </button>
        </div>
      )}

      <header
        ref={headerRef}
        className="mm-header"
        onMouseLeave={() => {
          if (openedByHoverRef.current) {
            openedByHoverRef.current = false;
            setMegaOpen(false);
          }
        }}
      >
        <div className="mm-header-inner">
          <a
            href="#top"
            className="mm-brand"
            onClick={(e) => {
              e.preventDefault();
              scrollToTop();
            }}
          >
            <span className="mm-brand-mark" aria-hidden="true">
              <Network size={15} />
            </span>
            <span>MemoryMesh</span>
          </a>

          <nav className="mm-nav" aria-label="Primary navigation">
            <div className="mm-nav-item">
              <button
                type="button"
                className="mm-nav-trigger"
                aria-expanded={megaOpen}
                aria-controls="mm-arch-megamenu"
                onMouseEnter={() => {
                  if (!megaOpen) {
                    openedByHoverRef.current = true;
                    setMegaOpen(true);
                  }
                }}
                onClick={() => {
                  if (openedByHoverRef.current) {
                    openedByHoverRef.current = false;
                    setMegaOpen(true);
                  } else {
                    setMegaOpen((v) => !v);
                  }
                }}
              >
                Architecture <ChevronDown size={13} />
              </button>
            </div>
            <div className="mm-nav-item">
              <a className="mm-nav-link" href="#how-it-works">
                How it works
              </a>
            </div>
            <div className="mm-nav-item">
              <a className="mm-nav-link" href="#benchmarks">
                Benchmarks
              </a>
            </div>
            <div className="mm-nav-item">
              <a className="mm-nav-link" href="#faq">
                FAQ
              </a>
            </div>
          </nav>

          <div className="mm-header-actions">
            <span
              className="mm-status-pill"
              data-online={apiOnline && overview ? "true" : undefined}
              title={apiOnline ? "Connected to local MemoryMesh hub API" : "Static deploy preview"}
            >
              <span className="mm-status-dot" aria-hidden="true" />
              {apiOnline && overview
                ? `${overview.workspace_id || "local"} · ${counts?.facts ?? 0} facts · ${counts?.code_nodes ?? 0} AST`
                : "static deploy"}
            </span>
            <button
              type="button"
              className="mm-btn mm-btn-sm mm-btn-primary"
              onClick={() => onEnterExplorer()}
            >
              Open Explorer <ArrowRight size={13} />
            </button>
            <button
              type="button"
              className="mm-mobile-toggle"
              aria-expanded={mobileOpen}
              aria-controls="mm-mobile-drawer"
              aria-label="Toggle navigation menu"
              onClick={() => setMobileOpen((v) => !v)}
            >
              {mobileOpen ? <X size={16} /> : <Menu size={16} />}
            </button>
          </div>

          {megaOpen && (
            <div
              id="mm-arch-megamenu"
              className="mm-megamenu l-frame"
              role="region"
              aria-label="Architecture subsystems"
            >
              <div className="mm-megamenu-grid">
                <a
                  href="#how-it-works"
                  className="mm-megamenu-item"
                  onClick={() => {
                    setActiveStep(0);
                    setMegaOpen(false);
                  }}
                >
                  <span className="mm-megamenu-tag">[01 · SCANNERS]</span>
                  <span className="mm-megamenu-title">Deterministic Repo Capture</span>
                  <span className="mm-megamenu-desc">
                    8 zero-LLM scanners extracting 19 verified config, Docker, CI, and env predicates.
                  </span>
                </a>
                <a
                  href="#how-it-works"
                  className="mm-megamenu-item"
                  onClick={() => {
                    setActiveStep(1);
                    setMegaOpen(false);
                  }}
                >
                  <span className="mm-megamenu-tag">[02 · TEMPORAL]</span>
                  <span className="mm-megamenu-title">5-Gate Bi-Temporal Ledger</span>
                  <span className="mm-megamenu-desc">
                    Append-only <code>as_of</code> and <code>diff</code> replay with 0.0% stale leakage.
                  </span>
                </a>
                <a
                  href="#how-it-works"
                  className="mm-megamenu-item"
                  onClick={() => {
                    setActiveStep(2);
                    setMegaOpen(false);
                  }}
                >
                  <span className="mm-megamenu-tag">[03 · CODEGRAPH]</span>
                  <span className="mm-megamenu-title">Python AST &amp; Impact</span>
                  <span className="mm-megamenu-desc">
                    Trace direct/transitive importers and affected test files linked to active beliefs.
                  </span>
                </a>
                <a href="#bento" className="mm-megamenu-item" onClick={() => setMegaOpen(false)}>
                  <span className="mm-megamenu-tag">[04 · FIREWALL]</span>
                  <span className="mm-megamenu-title">Injection Quarantine</span>
                  <span className="mm-megamenu-desc">
                    Deflects hidden Unicode and override comments to <code>QUARANTINED</code> before recall.
                  </span>
                </a>
                <a href="#benchmarks" className="mm-megamenu-item" onClick={() => setMegaOpen(false)}>
                  <span className="mm-megamenu-tag">[05 · NEXLAB]</span>
                  <span className="mm-megamenu-title">Graphify v0.9.127 Comparison</span>
                  <span className="mm-megamenu-desc">
                    8.0x faster cold AST init and 10.7x faster updates measured on 953 files.
                  </span>
                </a>
                <button
                  type="button"
                  className="mm-megamenu-item"
                  onClick={() => {
                    setMegaOpen(false);
                    onEnterExplorer();
                  }}
                >
                  <span className="mm-megamenu-tag">[06 · WORKSPACE]</span>
                  <span className="mm-megamenu-title">Launch Interactive Explorer →</span>
                  <span className="mm-megamenu-desc">
                    Inspect unified GraphCanvas, Vault claims, Timeline replay, and Disputes.
                  </span>
                </button>
              </div>
            </div>
          )}
        </div>

        <div id="mm-mobile-drawer" className="mm-mobile-drawer" data-open={mobileOpen ? "true" : undefined}>
          <a className="mm-nav-link" href="#how-it-works" onClick={() => setMobileOpen(false)}>
            How it works
          </a>
          <a className="mm-nav-link" href="#bento" onClick={() => setMobileOpen(false)}>
            Architecture Bento
          </a>
          <a className="mm-nav-link" href="#benchmarks" onClick={() => setMobileOpen(false)}>
            Benchmarks vs Graphify
          </a>
          <a className="mm-nav-link" href="#trust" onClick={() => setMobileOpen(false)}>
            Security &amp; Trust
          </a>
          <a className="mm-nav-link" href="#faq" onClick={() => setMobileOpen(false)}>
            FAQ
          </a>
          <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", paddingTop: 8, borderTop: "1px dashed var(--border-dotted)" }}>
            <span className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
              {apiOnline && overview
                ? `${overview.workspace_id || "local"} · ${counts?.facts ?? 0} facts`
                : "static deploy"}
            </span>
            <button
              type="button"
              className="mm-btn mm-btn-sm mm-btn-primary"
              onClick={() => {
                setMobileOpen(false);
                onEnterExplorer();
              }}
            >
              Open Explorer <ArrowRight size={13} />
            </button>
          </div>
        </div>
      </header>

      <main id="top">
        {/* Section 1: Hero Fold */}
        <section className="mm-hero" aria-label="MemoryMesh overview">
          <HeroShaderBackdrop className="mm-hero-backdrop" />

          <div className="mm-hero-inner">
            <span className="mm-hero-eyebrow">[event-sourced agent memory]</span>

            <h1 className="mm-hero-title">
              <span className="mm-hero-line">Memory That Never</span>
              <span className="mm-hero-line">Leaks Stale Facts</span>
            </h1>

            <p className="mm-hero-sub">
              Deterministic config and Python AST capture, 5-gate bi-temporal replay (
              <code>as_of</code> and <code>diff</code>), and prompt-injection quarantine inside local
              SQLite—built so coding agents verify reality before they recall.
            </p>

            <div className="mm-hero-ctas">
              <button
                type="button"
                className="mm-btn mm-btn-lg mm-btn-primary"
                onClick={() => onEnterExplorer()}
              >
                Open Live Explorer <ArrowRight size={15} />
              </button>
              <a href="#benchmarks" className="mm-btn mm-btn-lg mm-btn-secondary">
                Major Project Benchmarks
              </a>
            </div>

            <div ref={promptWrapRef} className="mm-prompt-wrap">
              <div className="mm-prompt-split l-frame">
                <button
                  type="button"
                  className="mm-prompt-copy"
                  onClick={copyPromptCmd}
                  aria-label={`Copy setup command for ${selectedAgent.label}: ${selectedAgent.cmd}`}
                >
                  <span className="mm-prompt-badge">
                    {copiedPrompt ? "COPIED" : "COPY SETUP PROMPT"}
                  </span>
                  <span className="mm-prompt-cmd">{selectedAgent.cmd}</span>
                </button>
                <button
                  type="button"
                  className="mm-prompt-toggle"
                  aria-expanded={agentPopoverOpen}
                  aria-haspopup="listbox"
                  onClick={() => setAgentPopoverOpen((v) => !v)}
                >
                  <span>{selectedAgent.label}</span>
                  <ChevronDown size={13} />
                </button>
              </div>

              {agentPopoverOpen && (
                <div
                  className="mm-prompt-popover l-frame"
                  role="listbox"
                  aria-label="Choose agent setup target"
                >
                  {SETUP_TARGETS.map((target) => (
                    <button
                      key={target.id}
                      type="button"
                      role="option"
                      aria-selected={target.id === selectedAgent.id}
                      data-selected={target.id === selectedAgent.id ? "true" : undefined}
                      className="mm-prompt-option"
                      onClick={() => {
                        setSelectedAgentId(target.id);
                        setAgentPopoverOpen(false);
                        setCopiedPrompt(false);
                      }}
                    >
                      <div style={{ minWidth: 0, display: "flex", flexDirection: "column", gap: 2 }}>
                        <span className="mm-prompt-option-name">{target.label}</span>
                        <span className="mm-prompt-option-cmd">{target.cmd}</span>
                      </div>
                      {target.id === selectedAgent.id && (
                        <Check size={14} style={{ color: "var(--fresh-sky)", flexShrink: 0 }} />
                      )}
                    </button>
                  ))}
                </div>
              )}
            </div>

            <div className="mm-works-with">
              <span className="mm-works-label">WORKS WITH</span>
              <div className="mm-tool-tags">
                {WORKS_WITH_TAGS.map((tag) => (
                  <span key={tag} className="mm-tool-tag">
                    {tag}
                  </span>
                ))}
              </div>
            </div>
          </div>

          <div className="mm-hero-stats" aria-label="Core empirical metrics">
            <div className="mm-hero-stat">
              <span className="mm-stat-val">100%</span>
              <span className="mm-stat-label">
                64/64 held-out &amp; 320/320 conflict eval accuracy
              </span>
            </div>
            <div className="mm-hero-stat">
              <span className="mm-stat-val">0.0%</span>
              <span className="mm-stat-label">
                stale belief leakage across supersession &amp; cascades
              </span>
            </div>
            <div className="mm-hero-stat">
              <span className="mm-stat-val">10.7x</span>
              <span className="mm-stat-label">
                faster incremental updates on NexLab (2.25s vs 24.01s)
              </span>
            </div>
          </div>
        </section>

        {/* Section 2: Sticky 2-Col How It Works + 3D Wireframe Lattice */}
        <section id="how-it-works" className="mm-steps-section" aria-labelledby="how-it-works-heading">
          <div className="mm-container">
            <div className="mm-section-head">
              <div>
                <span className="mm-eyebrow">[how it works · 3 deterministic stages]</span>
                <h2 id="how-it-works-heading" className="mm-section-title">
                  From Raw Repo Files to Replayable Truth
                </h2>
                <p className="mm-section-sub">
                  Select a stage below to inspect how MemoryMesh captures verified project ground
                  truth, resolves contradictions across time, and traces Python AST blast radius.
                </p>
              </div>
            </div>

            <div className="mm-steps-grid">
              <div className="mm-steps-list" role="region" aria-label="MemoryMesh workflow stages">
                {WORKFLOW_STEPS.map((step, idx) => {
                  const stepIdx = idx as 0 | 1 | 2;
                  const isActive = activeStep === stepIdx;
                  return (
                    <button
                      key={step.num}
                      type="button"
                      className="mm-step-row l-frame l-frame-hover"
                      data-active={isActive ? "true" : undefined}
                      aria-pressed={isActive}
                      onClick={() => setActiveStep(stepIdx)}
                      onKeyDown={(e) => handleStepKeyDown(e, stepIdx)}
                    >
                      <div className="mm-step-head">
                        <span className="mm-step-num">{step.num}</span>
                        <span className="mm-step-tag">{step.tag}</span>
                      </div>
                      <h3 className="mm-step-title">
                        {step.num}. {step.title}
                      </h3>
                      <p className="mm-step-desc">{step.description}</p>
                    </button>
                  );
                })}
              </div>

              <div className="mm-steps-stage">
                <div id="gbox" className="l-frame">
                  <div className="mm-gbox-hud">
                    <span>
                      STAGE {WORKFLOW_STEPS[activeStep].num} / 03 ·{" "}
                      {WORKFLOW_STEPS[activeStep].statChip}
                    </span>
                    <div style={{ display: "inline-flex", gap: 4 }}>
                      {([0, 1, 2] as const).map((idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setActiveStep(idx)}
                          aria-pressed={activeStep === idx}
                          aria-label={`Show stage ${idx + 1} lattice`}
                          style={{
                            padding: "2px 7px",
                            border:
                              activeStep === idx
                                ? "1px solid var(--fresh-sky)"
                                : "1px solid var(--border-solid)",
                            background:
                              activeStep === idx ? "var(--deep-space-blue)" : "var(--white)",
                            color: activeStep === idx ? "var(--white)" : "var(--text-secondary)",
                            fontSize: 10.5,
                            fontWeight: 600,
                            cursor: "pointer",
                            borderRadius: 2,
                          }}
                        >
                          0{idx + 1}
                        </button>
                      ))}
                    </div>
                  </div>

                  <div className="mm-gbox-canvas-slot">
                    <HeroLattice3D step={activeStep} />
                  </div>

                  <div className="mm-gbox-caption">
                    <span>{WORKFLOW_STEPS[activeStep].caption}</span>
                    <span style={{ color: "var(--cerulean)" }}>drag / hover to tilt</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* Section 3: Asymmetric 6-Item Bento Showcase */}
        <section id="bento" className="mm-bento-section" aria-labelledby="bento-heading">
          <div className="mm-container">
            <div className="mm-section-head">
              <div>
                <span className="mm-eyebrow">[architecture bento · zero uniform filler]</span>
                <h2 id="bento-heading" className="mm-section-title">
                  Engineered Like a Ledger, Queried Like a Code Graph
                </h2>
                <p className="mm-section-sub">
                  Six purpose-built subsystems keep coding agents grounded in verified repository
                  state—with zero cloud lock-in and full point-in-time auditability.
                </p>
              </div>
            </div>

            <div className="mm-bento-grid">
              {/* 1. Tall Left Card */}
              <article className="mm-bento-card bento-tall march-hover l-frame l-frame-hover">
                <div>
                  <div className="mm-bento-meta">
                    <span>[01 · CORE LEDGER]</span>
                    <span>BI-TEMPORAL</span>
                  </div>
                  <h3 className="mm-bento-title">Event-Sourced Belief Matrix</h3>
                  <p className="mm-bento-desc">
                    Every claim tracks <code>valid_from</code>, <code>valid_to</code>, and{" "}
                    <code>recorded_at</code> across code and manifest tiles. Inspect{" "}
                    <code>ACTIVE</code>, <code>HISTORICAL</code>, and <code>DISPUTED</code> states at any
                    commit without silent overwrites.
                  </p>
                </div>
                <div className="mm-bento-visual">
                  <IsometricTileGrid />
                </div>
              </article>

              {/* 2. Top Middle */}
              <article className="mm-bento-card march-hover l-frame l-frame-hover">
                <div>
                  <div className="mm-bento-meta">
                    <span>[02 · LOCAL STORAGE]</span>
                    <span>WAL + FTS5</span>
                  </div>
                  <h3 className="mm-bento-title">On-Device SQLite Store</h3>
                  <p className="mm-bento-desc">
                    Single <code>.memorymesh/memory.db</code> file pairing append-only{" "}
                    <code>events_log</code>, BM25 FTS5 lexical indexing, and <code>ws_claim_vec</code>{" "}
                    hybrid embeddings.
                  </p>
                </div>
                <div className="mm-bento-visual">
                  <LocalSqliteVisual />
                </div>
              </article>

              {/* 3. Top Right */}
              <article className="mm-bento-card march-hover l-frame l-frame-hover">
                <div>
                  <div className="mm-bento-meta">
                    <span>[03 · BUDGETED RECALL]</span>
                    <span>ZERO CUT</span>
                  </div>
                  <h3 className="mm-bento-title">Token-Exact Context Routing</h3>
                  <p className="mm-bento-desc">
                    Packs verified dependencies, ports, and AST callers inside strict token limits—{" "}
                    <code>232 / 1,200</code> tokens with <code>0</code> truncated hits on NexLab.
                  </p>
                </div>
                <div className="mm-bento-visual">
                  <QueryRoutingVisual />
                </div>
              </article>

              {/* 4. Wide Right Middle */}
              <article className="mm-bento-card bento-wide march-hover l-frame l-frame-hover">
                <div>
                  <div className="mm-bento-meta">
                    <span>[04 · AGENT ECOSYSTEM]</span>
                    <span>24 MCP TOOLS</span>
                  </div>
                  <h3 className="mm-bento-title">Multi-Repo Workspace &amp; IDE Orbit</h3>
                  <p className="mm-bento-desc">
                    A unified <code>memorymesh mcp</code> bridge exposes 24 verified recall, temporal{" "}
                    <code>as_of</code>, drift <code>verify</code>, and AST <code>impact</code> tools across
                    Antigravity, Claude Code, Cursor, and CLI.
                  </p>
                </div>
                <div className="mm-bento-visual">
                  <McpOrbitVisual />
                </div>
              </article>

              {/* 5. Bottom Left Half */}
              <article className="mm-bento-card bento-half march-hover l-frame l-frame-hover">
                <div>
                  <div className="mm-bento-meta">
                    <span>[05 · DRIFT GATE]</span>
                    <span>CI READY</span>
                  </div>
                  <h3 className="mm-bento-title">Live File-vs-Memory Drift Audit</h3>
                  <p className="mm-bento-desc">
                    Detects mismatched Python bounds, Docker base images, and <code>.env.example</code>{" "}
                    keys via <code>memorymesh verify</code> before stale assumptions ship.
                  </p>
                </div>
                <div className="mm-bento-visual">
                  <DriftSlideVisual />
                </div>
              </article>

              {/* 6. Bottom Right Half */}
              <article className="mm-bento-card bento-half march-hover l-frame l-frame-hover">
                <div>
                  <div className="mm-bento-meta">
                    <span>[06 · SECURITY]</span>
                    <span>FIREWALL</span>
                  </div>
                  <h3 className="mm-bento-title">Prompt-Injection Quarantine</h3>
                  <p className="mm-bento-desc">
                    Isolates override directives, zero-width Unicode, and directive HTML comments into{" "}
                    <code>QUARANTINED</code> under <code>EXTERNAL_UNTRUSTED</code> before recall.
                  </p>
                </div>
                <div className="mm-bento-visual">
                  <QuarantineFirewallVisual />
                </div>
              </article>
            </div>
          </div>
        </section>

        {/* Section 4: Side-by-Side Comparison & Real Benchmarks */}
        <BenchmarkComparison />

        {/* Section 5: 4-Column Borderless Trust Section */}
        <section id="trust" className="mm-trust-section" aria-labelledby="trust-heading">
          <div className="mm-container">
            <div className="mm-section-head">
              <div>
                <span className="mm-eyebrow">[trust &amp; provenance]</span>
                <h2 id="trust-heading" className="mm-section-title">
                  Verifiable Truth Without Cloud Dependencies
                </h2>
                <p className="mm-section-sub">
                  Designed for high-trust engineering repos where stale facts, silent overwrites, and
                  injected markdown comments are unacceptable.
                </p>
              </div>
            </div>

            <div className="mm-trust-grid">
              <div className="mm-trust-col">
                <div className="mm-trust-glyph">
                  <TrustGlyph kind="sqlite" />
                </div>
                <h3 className="mm-trust-title">On-device SQLite</h3>
                <p className="mm-trust-desc">
                  All claims, FTS5 indexes, AST edges, and vectors live locally in{" "}
                  <code>.memorymesh/memory.db</code> using WAL mode—no hosted SaaS database required.
                </p>
              </div>

              <div className="mm-trust-col">
                <div className="mm-trust-glyph">
                  <TrustGlyph kind="temporal" />
                </div>
                <h3 className="mm-trust-title">Append-only History</h3>
                <p className="mm-trust-desc">
                  Every belief mutation appends an immutable event with verbatim quotes, letting you
                  replay state <code>as_of</code> any commit or timestamp.
                </p>
              </div>

              <div className="mm-trust-col">
                <div className="mm-trust-glyph">
                  <TrustGlyph kind="zero_llm" />
                </div>
                <h3 className="mm-trust-title">Zero LLM Config Scan</h3>
                <p className="mm-trust-desc">
                  Eight deterministic extractors read <code>requirements*.txt</code>,{" "}
                  <code>pyproject.toml</code>, <code>Dockerfile</code>, CI, and <code>.env.example</code>{" "}
                  at <code>0</code> LLM tokens.
                </p>
              </div>

              <div className="mm-trust-col">
                <div className="mm-trust-glyph">
                  <TrustGlyph kind="quarantine" />
                </div>
                <h3 className="mm-trust-title">Injection Firewall</h3>
                <p className="mm-trust-desc">
                  Untrusted docs and pasted transcripts undergo deterministic directive and Unicode
                  checks, quarantining poisoned claims before they reach your agent.
                </p>
              </div>
            </div>
          </div>
        </section>

        {/* Section 6a: Proof Evidence Carousel */}
        <section id="proof" className="mm-proof-section" aria-labelledby="proof-heading">
          <div className="mm-container">
            <div className="mm-proof-head">
              <div>
                <span className="mm-eyebrow">[empirical evidence · reproducible runs]</span>
                <h2 id="proof-heading" className="mm-section-title">
                  Telemetry Logged Against NexLab &amp; Eval Suites
                </h2>
              </div>
              <div className="mm-proof-arrows">
                <button
                  type="button"
                  className="mm-proof-arrow"
                  aria-label="Scroll proof evidence left"
                  onClick={() => scrollProofRail(-1)}
                >
                  <ChevronLeft size={16} />
                </button>
                <button
                  type="button"
                  className="mm-proof-arrow"
                  aria-label="Scroll proof evidence right"
                  onClick={() => scrollProofRail(1)}
                >
                  <ChevronRight size={16} />
                </button>
              </div>
            </div>

            <div className="mm-proof-viewport">
              <div
                ref={proofRailRef}
                className="mm-proof-rail"
                role="region"
                aria-label="Empirical telemetry proof cards"
                tabIndex={0}
              >
                {PROOF_CARDS.map((card) => (
                  <article
                    key={card.id}
                    className="mm-proof-card march-hover l-frame l-frame-hover"
                  >
                    <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                      <span className="mm-proof-chip">{card.chip}</span>
                      <p className="mm-proof-quote">
                        <RichText segments={card.quote} />
                      </p>
                    </div>
                    <div className="mm-proof-meta">{card.meta}</div>
                  </article>
                ))}
              </div>
            </div>
          </div>
        </section>

        {/* Section 6b: FAQ Accordion */}
        <section id="faq" className="mm-faq-section" aria-labelledby="faq-heading">
          <div className="mm-container">
            <div className="mm-section-head" style={{ justifyContent: "center", textAlign: "center" }}>
              <div>
                <span className="mm-eyebrow">[developer faq]</span>
                <h2 id="faq-heading" className="mm-section-title">
                  Frequently Asked Questions
                </h2>
                <p className="mm-section-sub" style={{ marginInline: "auto" }}>
                  Straight answers on Graphify tradeoffs, zero-LLM deterministic scanning, bi-temporal
                  replay, and local deployment.
                </p>
              </div>
            </div>

            <div className="mm-faq-list">
              {FAQ_ITEMS.map((item, idx) => {
                const isOpen = openFaq === idx;
                const panelId = `faq-panel-${item.id}`;
                const triggerId = `faq-trigger-${item.id}`;
                return (
                  <div
                    key={item.id}
                    className="faq-item"
                    data-open={isOpen ? "true" : undefined}
                  >
                    <button
                      id={triggerId}
                      type="button"
                      className="faq-trigger"
                      aria-expanded={isOpen}
                      aria-controls={panelId}
                      onClick={() => setOpenFaq(isOpen ? null : idx)}
                    >
                      <span>{item.question}</span>
                      <span className="faq-icon" aria-hidden="true">
                        +
                      </span>
                    </button>
                    {isOpen && (
                      <div id={panelId} className="faq-panel" role="region" aria-labelledby={triggerId}>
                        {item.answer}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </section>

        {/* Section 7a: Final CTA Perspective Band */}
        <section className="mm-cta-band" aria-labelledby="cta-heading">
          <CtaPerspectiveSvg className="mm-cta-svg-wrap" />
          <div className="mm-cta-inner">
            <span className="mm-eyebrow">[local explorer · static or live api]</span>
            <h2 id="cta-heading" className="mm-section-title">
              Inspect Your Graph, Timeline, and Drift Status
            </h2>
            <p className="mm-section-sub">
              Jump straight into the interactive Workspace Explorer to browse unified CodeGraph +
              Memory nodes, replay historical facts, or resolve open disputes.
            </p>
            <div className="mm-hero-ctas">
              <button
                type="button"
                className="mm-btn mm-btn-lg mm-btn-primary"
                onClick={() => onEnterExplorer()}
              >
                Open Live Explorer <ArrowRight size={15} />
              </button>
              <a href="#benchmarks" className="mm-btn mm-btn-lg mm-btn-secondary">
                Review NexLab Benchmarks
              </a>
            </div>
          </div>
        </section>
      </main>

      {/* Section 7b: Deep #00171f Footer */}
      <footer className="mm-footer">
        <div className="mm-footer-grid">
          <div className="mm-footer-brand">
            <div className="mm-brand" style={{ color: "var(--white)" }}>
              <span className="mm-brand-mark" aria-hidden="true">
                <Network size={15} />
              </span>
              <span>MemoryMesh</span>
            </div>
            <p style={{ margin: 0, fontSize: 13, lineHeight: 1.6, color: "rgba(255, 255, 255, 0.72)", maxWidth: 290 }}>
              Event-sourced bi-temporal project memory, zero-LLM deterministic repo scanners, and
              Python AST blast-radius analysis in local SQLite.
            </p>
            <span className="mono" style={{ fontSize: 11.5, color: "var(--fresh-sky)" }}>
              {apiOnline && overview
                ? `Connected: ${overview.workspace_id || "local"} (${counts?.facts ?? 0} facts)`
                : "Static deploy ready · memorymesh/web_static/"}
            </span>
          </div>

          <div className="mm-footer-col">
            <h3 className="mm-footer-col-title">Architecture</h3>
            <ul className="mm-footer-links">
              <li>
                <a href="#how-it-works">How It Works</a>
              </li>
              <li>
                <a href="#bento">6-Subsystem Bento</a>
              </li>
              <li>
                <a href="#trust">Trust &amp; Quarantine</a>
              </li>
              <li>
                <button type="button" onClick={() => onEnterExplorer()}>
                  Workspace Explorer
                </button>
              </li>
            </ul>
          </div>

          <div className="mm-footer-col">
            <h3 className="mm-footer-col-title">Benchmarks</h3>
            <ul className="mm-footer-links">
              <li>
                <a href="#benchmarks">vs Graphify v0.9.127</a>
              </li>
              <li>
                <a href="#benchmarks">RAG &amp; GraphRAG Evals</a>
              </li>
              <li>
                <a href="#proof">NexLab 953-File Proof</a>
              </li>
              <li>
                <a href="#faq">Developer FAQ</a>
              </li>
            </ul>
          </div>

          <div className="mm-footer-col">
            <h3 className="mm-footer-col-title">Agents &amp; MCP</h3>
            <ul className="mm-footer-links">
              <li>
                <button type="button" onClick={() => selectAgentFromFooter("antigravity")}>
                  Antigravity Setup
                </button>
              </li>
              <li>
                <button type="button" onClick={() => selectAgentFromFooter("claude-code")}>
                  Claude Code Setup
                </button>
              </li>
              <li>
                <button type="button" onClick={() => selectAgentFromFooter("codex")}>
                  Codex CLI Setup
                </button>
              </li>
              <li>
                <button type="button" onClick={() => selectAgentFromFooter("mcp-http")}>
                  24-Tool MCP Server
                </button>
              </li>
            </ul>
          </div>

          <div className="mm-footer-col">
            <h3 className="mm-footer-col-title">Runtime</h3>
            <ul className="mm-footer-links">
              <li>
                <button type="button" onClick={() => selectAgentFromFooter("cli")}>
                  Local SQLite WAL
                </button>
              </li>
              <li>
                <button type="button" onClick={() => onEnterExplorer("verify")}>
                  Drift Verify Gate
                </button>
              </li>
              <li>
                <button type="button" onClick={() => onEnterExplorer("impact")}>
                  AST Impact Graph
                </button>
              </li>
              <li>
                <button type="button" onClick={() => selectAgentFromFooter("mcp-http")}>
                  Self-Hosted Hub API
                </button>
              </li>
            </ul>
          </div>
        </div>

        <div className="mm-footer-bottom">
          <span>MemoryMesh · Event-Sourced Bi-Temporal Project Memory &amp; AST Code Graph</span>
          <span>Phases 0–5 · 100% Eval Accuracy · 0.0% Stale Leakage</span>
        </div>

        <FooterDottedWordmark className="mm-footer-wordmark" />
      </footer>

      {/* Section 7c: Floating Scroll Ask Pill (.op-ask) */}
      <div ref={fabWrapRef}>
        <form
          className="mm-fab-ask op-ask"
          data-visible={fabVisible ? "true" : undefined}
          aria-hidden={!fabVisible}
          onSubmit={handleFabSubmit}
          role="search"
          aria-label="Quick query or benchmark ask bar"
        >
          {fabExpanded && (
            <div className="mm-fab-popover l-frame" role="region" aria-label="Quick benchmark answers">
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                <span className="mono" style={{ fontSize: 11, fontWeight: 600, color: "var(--cerulean)" }}>
                  {apiOnline ? "[LIVE WORKSPACE OR PRESETS]" : "[STATIC DEPLOY · EMPIRICAL PRESETS]"}
                </span>
                <button
                  type="button"
                  className="mm-btn mm-btn-sm mm-btn-ghost"
                  style={{ height: 24, padding: "0 6px" }}
                  aria-label="Close quick ask popover"
                  onClick={() => {
                    setFabExpanded(false);
                    setFabAnswer(null);
                  }}
                >
                  <X size={13} />
                </button>
              </div>

              <div className="mm-fab-presets">
                <button
                  type="button"
                  className="mm-btn mm-btn-sm"
                  onClick={() => setFabAnswer(FAB_PRESETS.speed)}
                >
                  vs Graphify speed
                </button>
                <button
                  type="button"
                  className="mm-btn mm-btn-sm"
                  onClick={() => setFabAnswer(FAB_PRESETS.config)}
                >
                  60 config facts?
                </button>
                <button
                  type="button"
                  className="mm-btn mm-btn-sm"
                  onClick={() => setFabAnswer(FAB_PRESETS.stale)}
                >
                  0.0% stale leakage
                </button>
                <button
                  type="button"
                  className="mm-btn mm-btn-sm"
                  onClick={() => setFabAnswer(FAB_PRESETS.install)}
                >
                  Install CLI
                </button>
              </div>

              {fabAnswer && (
                <div style={{ borderTop: "1px dashed var(--border-dotted)", paddingTop: 10 }}>
                  <strong style={{ display: "block", fontSize: 13, color: "var(--deep-space-blue)" }}>
                    {fabAnswer.title}
                  </strong>
                  <p style={{ margin: "4px 0 0", fontSize: 12.5, lineHeight: 1.55, color: "var(--text-secondary)" }}>
                    {fabAnswer.body}
                  </p>
                </div>
              )}

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
                <button
                  type="button"
                  className="mm-btn mm-btn-sm mm-btn-primary"
                  onClick={() => onEnterExplorer(fabQuery.trim() || undefined)}
                >
                  Open Explorer <ArrowRight size={12} />
                </button>
              </div>
            </div>
          )}

          <Search size={14} style={{ color: "var(--cerulean)", flexShrink: 0, marginLeft: 4 }} />
          <input
            type="text"
            className="mm-fab-input"
            value={fabQuery}
            onFocus={() => setFabExpanded(true)}
            onChange={(e) => setFabQuery(e.target.value)}
            placeholder={apiOnline ? "Search live workspace..." : "Ask vs Graphify or benchmarks..."}
            aria-label="Ask MemoryMesh or search workspace"
          />
          <button type="submit" className="mm-fab-submit">
            {apiOnline && fabQuery.trim() ? "Search" : "Ask"} <ArrowRight size={11} />
          </button>
        </form>
      </div>
    </div>
  );
}
