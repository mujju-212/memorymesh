import {
  ArrowRight,
  BookOpen,
  Check,
  ChevronDown,
  Cloud,
  Copy,
  FolderGit2,
  MessageSquarePlus,
  Network,
  Search,
  X,
} from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import type { OverviewResponse, ViewMode } from "../../types/memory";
import { useBlurRevealContainer, useTypewriter } from "../../hooks/useScrollEffects";
import { FeatureBentoGrid } from "./FeatureBentoGrid";
import { FooterWordmark } from "./FooterWordmark";
import { MorphingWireframe3D } from "./MorphingWireframe3D";
import { TrustSection } from "./TrustSection";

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
  { id: "local", label: "Local UI", cmd: "pip install -e . && memorymesh" },
  { id: "claude", label: "Claude Code", cmd: "memorymesh setup claude-code --global" },
  { id: "antigravity", label: "Antigravity", cmd: "memorymesh setup antigravity --global" },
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
    body: "Ask what is true today, what was true last month (as_of), or what conflicts right now. Every answer includes exact evidence quotes, auto-generated Wiki pages, and token-budgeted context over 24 MCP tools.",
  },
];

const COMPARISON_ROWS = [
  {
    cap: "Conflict resolution & dispute queue",
    mm: { icon: "✓", kind: "yes", text: "Deterministic replay · supersedes stale facts" },
    graphify: { icon: "◧", kind: "part", text: "Repo memory notes; no dispute ladder" },
    rag: { icon: "✕", kind: "no", text: "Returns conflicting chunks together" },
    append: { icon: "✕", kind: "no", text: "11.9% accuracy (92.8% stale)" },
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
    cap: "Static code symbols (QuickCart test)",
    mm: { icon: "◧", kind: "part", text: "2,193 nodes · 2,620 edges (zero-dep polyglot)" },
    graphify: { icon: "✓", kind: "yes", text: "2,610 nodes · 6,045 edges (40-lang tree-sitter)" },
    rag: { icon: "✕", kind: "no", text: "Flat text chunks only" },
    append: { icon: "✕", kind: "no", text: "Not supported" },
  },
  {
    cap: "Knowledge & Repo Wiki",
    mm: { icon: "✓", kind: "yes", text: "Living belief + subsystem Wiki (0 extra LLM cost)" },
    graphify: { icon: "✓", kind: "yes", text: "Deep cloud-LLM prose onboarding Wiki" },
    rag: { icon: "✕", kind: "no", text: "None" },
    append: { icon: "✕", kind: "no", text: "None" },
  },
  {
    cap: "User deletion & rollback (Forget/Undo)",
    mm: { icon: "✓", kind: "yes", text: "Hard GDPR tombstone + 1-click Undo ledger" },
    graphify: { icon: "◧", kind: "part", text: "Delete repo / note manually" },
    rag: { icon: "◧", kind: "part", text: "Manual vector deletion" },
    append: { icon: "✕", kind: "no", text: "Append-only" },
  },
  {
    cap: "Privacy & local execution",
    mm: { icon: "✓", kind: "yes", text: "Local SQLite WAL · sub-second recall · 0 telemetry" },
    graphify: { icon: "✓", kind: "yes", text: "Open-source CLI + optional cloud" },
    rag: { icon: "◧", kind: "part", text: "Often requires cloud vector DB" },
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
    a: "Yes. By default everything lives inside one central hidden SQLite database (~/.memorymesh/memory.db) shared by all your agents with sub-second local recall and zero telemetry. When you want multi-machine sync across laptops, you can optionally link your own Vercel + Supabase Cloud Sync hub with a revocable personal token.",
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

/** Subtle interactive pointer-reactive constellation lattice behind the Hero */
function HeroBackdropCanvas() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const pts = Array.from({ length: 38 }, (_, i) => ({
      x: ((i * 97) % 100) / 100,
      y: ((i * 53 + 17) % 100) / 100,
      vx: (((i % 5) - 2) * 0.00004) || 0.00003,
      vy: (((i % 3) - 1) * 0.00003) || -0.00002,
    }));

    let w = 960;
    let h = 520;
    let mx = -999;
    let my = -999;
    let visible = true;
    let rafId = 0;

    const resize = () => {
      const parent = canvas.parentElement;
      if (!parent) return;
      const r = parent.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = Math.max(300, r.width);
      h = Math.max(300, r.height);
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    const onMove = (e: PointerEvent) => {
      const r = canvas.getBoundingClientRect();
      mx = e.clientX - r.left;
      my = e.clientY - r.top;
    };

    const onLeave = () => {
      mx = -999;
      my = -999;
    };

    window.addEventListener("resize", resize);
    canvas.parentElement?.addEventListener("pointermove", onMove);
    canvas.parentElement?.addEventListener("pointerleave", onLeave);
    resize();

    const io = new IntersectionObserver(
      (entries) => { visible = entries[0]?.isIntersecting ?? true; },
      { threshold: 0.05 }
    );
    io.observe(canvas);

    const draw = () => {
      rafId = requestAnimationFrame(draw);
      if (!visible) return;
      ctx.clearRect(0, 0, w, h);

      for (const p of pts) {
        p.x += p.vx;
        p.y += p.vy;
        if (p.x < 0 || p.x > 1) p.vx *= -1;
        if (p.y < 0 || p.y > 1) p.vy *= -1;
      }

      ctx.setLineDash([3, 3]);
      for (let i = 0; i < pts.length; i++) {
        const ax = pts[i].x * w;
        const ay = pts[i].y * h;
        for (let j = i + 1; j < pts.length; j++) {
          const bx = pts[j].x * w;
          const by = pts[j].y * h;
          const d = Math.hypot(ax - bx, ay - by);
          if (d < 165) {
            const nearMouse = Math.hypot((ax + bx) * 0.5 - mx, (ay + by) * 0.5 - my) < 170;
            const alpha = (1 - d / 165) * (nearMouse ? 0.36 : 0.14);
            ctx.strokeStyle = `rgba(0, 168, 232, ${alpha.toFixed(3)})`;
            ctx.lineWidth = nearMouse ? 1.15 : 0.8;
            ctx.beginPath();
            ctx.moveTo(ax, ay);
            ctx.lineTo(bx, by);
            ctx.stroke();
          }
        }
      }
      ctx.setLineDash([]);
      for (const p of pts) {
        const px = p.x * w;
        const py = p.y * h;
        const near = Math.hypot(px - mx, py - my) < 150;
        ctx.fillStyle = near ? "rgba(125, 211, 252, 0.72)" : "rgba(0, 168, 232, 0.30)";
        ctx.beginPath();
        ctx.arc(px, py, near ? 2.6 : 1.7, 0, Math.PI * 2);
        ctx.fill();
      }
    };

    rafId = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(rafId);
      io.disconnect();
      window.removeEventListener("resize", resize);
      canvas.parentElement?.removeEventListener("pointermove", onMove);
      canvas.parentElement?.removeEventListener("pointerleave", onLeave);
    };
  }, []);

  return <canvas ref={canvasRef} className="mm-hero-canvas" aria-hidden="true" />;
}

export function LandingPage({ overview, apiOnline, onEnterExplorer, onOpenDocs }: LandingPageProps) {
  const rootRef = useBlurRevealContainer();
  const cmpTitle = useTypewriter("Belief engine vs. vector chunks.");
  const ctaTitle = useTypewriter("Try MemoryMesh now.");

  const [bannerOpen, setBannerOpen] = useState(true);
  const [setupIdx, setSetupIdx] = useState(0);
  const [copied, setCopied] = useState(false);
  const [installCopied, setInstallCopied] = useState(false);
  const [activeStep, setActiveStep] = useState(0);
  const [openFaq, setOpenFaq] = useState<number>(0);
  const [promptIdx, setPromptIdx] = useState(0);
  const [promptInput, setPromptInput] = useState("");

  useEffect(() => {
    const t = window.setInterval(() => setPromptIdx((i) => (i + 1) % SAMPLE_PROMPTS.length), 3800);
    return () => window.clearInterval(t);
  }, []);

  const currentSetup = SETUP_TABS[setupIdx];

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
      try { document.execCommand("copy"); } catch { /* noop */ }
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
      {/* Top Announcement Strip */}
      {bannerOpen && (
        <div className="mm-announcement">
          <span className="mono mm-announcement-badge">v0.1.0</span>
          <span>Conflict-aware, bi-temporal memory for AI agents & local repositories</span>
          <button type="button" className="mm-announcement-link" onClick={() => onEnterExplorer(undefined, "wiki")}>
            Explore Knowledge Wiki <ArrowRight size={12} />
          </button>
          <button type="button" className="mm-announcement-close" onClick={() => setBannerOpen(false)} aria-label="Dismiss announcement">
            <X size={14} />
          </button>
        </div>
      )}

      {/* Sticky Navigation */}
      <header className="mm-landing-header">
        <div className="mm-landing-header-inner">
          <div className="mm-brand-lockup">
            <span className="mm-brand-icon">
              <Network size={16} color="#fff" />
            </span>
            <span className="mono">MemoryMesh</span>
          </div>

          <nav className="mm-landing-nav" aria-label="Landing navigation">
            <a href="#how-it-works" className="mm-landing-anchor">How it works</a>
            <a href="#features" className="mm-landing-anchor">Features</a>
            <a href="#compare" className="mm-landing-anchor">Compare</a>
            <a href="#trust" className="mm-landing-anchor">Trust</a>
            <a href="#faq" className="mm-landing-anchor">FAQ</a>
            <button type="button" className="mm-nav-docs-btn" onClick={onOpenDocs}>
              <BookOpen size={13} /> Docs
            </button>
            <button type="button" className="mm-landing-sync-btn" onClick={() => onEnterExplorer(undefined, "sync")}>
              <Cloud size={13} /> Connect & Sync
            </button>
          </nav>

          <div className="mm-landing-actions">
            {apiOnline && (
              <span className="mono mm-landing-stats">
                <span className="mm-live-dot" />
                {factCount} facts · {disputeCount} disputes
              </span>
            )}
            <button type="button" className="mm-header-cta" onClick={() => onEnterExplorer(undefined, "graph")}>
              Open Workspace <ArrowRight size={14} />
            </button>
          </div>
        </div>
      </header>

      {/* 1. Deep-Space Blue Hero Section */}
      <section className="mm-hero">
        <div className="mm-hero-grid" aria-hidden="true" />
        <HeroBackdropCanvas />

        <div className="mm-hero-inner">
          <div className="mono mm-hero-pill">
            BI-TEMPORAL · CENTRAL ~/.memorymesh · OPTIONAL CLOUD SYNC
          </div>

          <h1 className="mono mm-hero-title">
            Shared, conflict-aware memory for AI agents.
          </h1>

          <p className="mm-hero-sub">
            Stop leaking outdated facts into agent prompts. MemoryMesh turns conversations, decisions, and local
            repositories into a verified knowledge graph with time travel, dispute resolution, and an auto-generated Wiki.
          </p>

          <div className="mm-hero-ctas">
            <button type="button" className="mm-btn-hero-primary" onClick={() => onEnterExplorer(undefined, "graph")}>
              Open Local Workspace <ArrowRight size={15} />
            </button>
            <button type="button" className="mm-btn-hero-sky" onClick={() => onEnterExplorer(undefined, "graph", "connect")}>
              <FolderGit2 size={15} /> Connect Local Repo
            </button>
            <button type="button" className="mm-btn-hero-glass" onClick={() => onEnterExplorer(undefined, "graph", "ingest")}>
              <MessageSquarePlus size={15} /> Ingest Conversation
            </button>
            <button type="button" className="mm-btn-hero-docs" onClick={onOpenDocs}>
              <BookOpen size={15} /> Read Docs
            </button>
          </div>

          <div className="mm-setup-box">
            <div className="mm-setup-tabs">
              {SETUP_TABS.map((t, i) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => setSetupIdx(i)}
                  className={`mono mm-setup-tab${setupIdx === i ? " active" : ""}`}
                >
                  {t.label}
                </button>
              ))}
            </div>
            <div className="mm-setup-cmd-row">
              <code className="mono mm-setup-cmd">$ {currentSetup.cmd}</code>
              <button
                type="button"
                className="mm-copy-btn"
                onClick={() =>
                  copyText(currentSetup.cmd, () => {
                    setCopied(true);
                    window.setTimeout(() => setCopied(false), 1600);
                  })
                }
              >
                {copied ? <Check size={12} /> : <Copy size={12} />} {copied ? "Copied" : "Copy"}
              </button>
            </div>
          </div>

          <div className="mm-works-with">
            <span className="mono mm-works-label">WORKS WITH</span>
            {WORKS_WITH.map((w) => (
              <span key={w} className="mono mm-works-chip">{w}</span>
            ))}
          </div>

          <div className="mm-metrics-strip">
            {[
              { val: "Event-Sourced", label: "Append-only SQLite WAL ledger with hash-verified deterministic replay" },
              { val: "Zero-Residue", label: "Content-addressed blob offloading with WAL checkpoint & VACUUM on forget" },
              { val: "< 500 ms", label: "Offline local codebase Q&A across 6,500+ indexed facts, zero telemetry" },
            ].map((m) => (
              <div key={m.val} className="mm-metric-item">
                <div className="mono mm-metric-val">{m.val}</div>
                <div className="mm-metric-label">{m.label}</div>
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* 2. HOW IT WORKS — 3-Step Accordion + Morphing 3D Wireframe */}
      <section id="how-it-works" className="mm-section">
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
                        <h2>{step.title}</h2>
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
              <h2 ref={cmpTitle.ref} className={`mm-sec-title mono${cmpTitle.typing ? " typing" : ""}`}>
                {cmpTitle.text}
              </h2>
              <p className="mm-sec-sub">
                Honest trade-offs across deterministic conflict resolution, bi-temporal replay, static code symbols, and local-first privacy.
              </p>
            </div>
            <button type="button" className="mm-btn-ghost" onClick={onOpenDocs}>
              Full benchmark report →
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
                      <span className="mm-st"><span className={`mm-st-ic ${row.mm.kind}`}>{row.mm.icon}</span>{row.mm.text}</span>
                    </td>
                    <td>
                      <span className="mm-st"><span className={`mm-st-ic ${row.graphify.kind}`}>{row.graphify.icon}</span>{row.graphify.text}</span>
                    </td>
                    <td>
                      <span className="mm-st"><span className={`mm-st-ic ${row.rag.kind}`}>{row.rag.icon}</span>{row.rag.text}</span>
                    </td>
                    <td>
                      <span className="mm-st"><span className={`mm-st-ic ${row.append.kind}`}>{row.append.icon}</span>{row.append.text}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="mm-install-bar mm-blur-reveal">
            <div className="mm-install-left">
              <div className="mm-install-label">Try it on your own repo</div>
              <button
                type="button"
                className="mm-cmd-btn mono"
                onClick={() =>
                  copyText("pip install -e . && memorymesh", () => {
                    setInstallCopied(true);
                    window.setTimeout(() => setInstallCopied(false), 1800);
                  })
                }
              >
                <span>$ pip install -e . && memorymesh</span>
                <span className="mm-cmd-copy-tag">{installCopied ? "Copied!" : "Copy"}</span>
              </button>
            </div>
            <div className="mm-install-actions">
              <button type="button" className="mm-pill-primary" onClick={() => onEnterExplorer(undefined, "graph")}>
                Open Workspace <ArrowRight size={14} className="mm-pill-arrow" />
              </button>
              <button type="button" className="mm-btn-ghost" onClick={onOpenDocs}>
                Read Docs
              </button>
            </div>
          </div>
        </div>
      </section>

      {/* 5. TRUST & PRIVACY SECTION */}
      <TrustSection onOpenDocs={onOpenDocs} />

      {/* 6. FAQ ACCORDION */}
      <section id="faq" className="mm-section" style={{ paddingTop: 16 }}>
        <div className="mm-container" style={{ maxWidth: 880 }}>
          <div className="mm-eyebrow">FAQ</div>
          <h2 className="mm-sec-title mono" style={{ marginBottom: 24 }}>Frequently asked questions</h2>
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
      </section>

      {/* 7. DIAGONAL-HATCHED CTA SECTION */}
      <section className="mm-cta-section">
        <div className="mm-cta-hatch-frame">
          <div className="mm-cta-inner">
            <div className="mm-cta-wrap">
              <h2 ref={ctaTitle.ref} className={`mm-cta-lead mono${ctaTitle.typing ? " typing" : ""}`}>
                {ctaTitle.text}
              </h2>
              <button type="button" className="mm-pill-primary lg" onClick={() => onEnterExplorer(undefined, "graph")}>
                Open Local Workspace <ArrowRight size={16} className="mm-pill-arrow" />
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
              <Network size={18} color="#00a8e8" />
              <span className="mono">MemoryMesh</span>
            </div>
            <p className="mm-ft-brand-sub">
              Conflict-aware, bi-temporal, event-sourced memory infrastructure for AI agents. Runs 100% locally in
              SQLite with 24 MCP tools and optional Vercel + Supabase cloud sync.
            </p>
          </div>
          <div className="mm-ft-actions">
            <button type="button" className="mm-ft-btn-sky" onClick={() => onEnterExplorer(undefined, "graph")}>
              Open Workspace →
            </button>
            <button type="button" className="mm-ft-btn-ghost" onClick={() => onEnterExplorer(undefined, "wiki")}>
              Knowledge Wiki
            </button>
          </div>
        </div>

        <FooterWordmark />
      </footer>

      {/* Pinned Floating Bottom Prompt Bar */}
      <form onSubmit={handlePromptSubmit} className="mm-floating-prompt">
        <Search size={16} color="#007ea7" style={{ flexShrink: 0 }} />
        <input
          value={promptInput}
          onChange={(e) => setPromptInput(e.target.value)}
          placeholder={SAMPLE_PROMPTS[promptIdx]}
        />
        <button type="submit">
          Ask <ArrowRight size={13} />
        </button>
      </form>
    </div>
  );
}
