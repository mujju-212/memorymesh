import { ArrowRight } from "lucide-react";
import { type PointerEvent as ReactPointerEvent, useEffect, useRef } from "react";
import type { ViewMode } from "../../types/memory";
import { useTypewriter } from "../../hooks/useScrollEffects";

export interface FeatureBentoGridProps {
  onEnterExplorer: (initialQuery?: string, initialMode?: ViewMode, openModal?: "connect" | "ingest") => void;
}

const NODE_LABELS = [
  "CampusConnect.framework",
  "auth.verifyToken()",
  "billing.charge()",
  "core/policy.py",
  "core/replay.py",
  "mcp.get_context()",
  "codegraph.impact()",
  "vault.tombstone()",
];

export function FeatureBentoGrid({ onEnterExplorer }: FeatureBentoGridProps) {
  const title = useTypewriter("Everything an agent needs to remember reliably.");
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const nodes: Array<[number, number, number, boolean]> = [];
    const edges: Array<[number, number]> = [];
    for (let i = 0; i < 34; i++) {
      const phi = Math.acos(1 - (2 * (i + 0.5)) / 34);
      const theta = Math.PI * (1 + Math.sqrt(5)) * i;
      const r = 0.62 + (i % 4) * 0.14;
      nodes.push([
        r * Math.sin(phi) * Math.cos(theta),
        r * Math.cos(phi),
        r * Math.sin(phi) * Math.sin(theta),
        i % 6 === 0,
      ]);
    }
    for (let i = 0; i < nodes.length; i++) {
      for (let j = i + 1; j < nodes.length; j++) {
        const d = Math.hypot(nodes[i][0] - nodes[j][0], nodes[i][1] - nodes[j][1], nodes[i][2] - nodes[j][2]);
        if (d < 0.72) edges.push([i, j]);
      }
    }

    let fw = 420;
    let fh = 360;
    let visible = true;
    let hoverActive = false;
    let mx = -999;
    let my = -999;
    let tiltX = 0;
    let tiltY = 0;
    let targetX = 0;
    let targetY = 0;
    let lastTime = performance.now();
    let rafId = 0;

    const renderFrame = (now: number) => {
      const dt = Math.min(0.05, Math.max(0, (now - lastTime) / 1000));
      lastTime = now;

      tiltX += (targetX - tiltX) * Math.min(1, dt * 7);
      tiltY += (targetY - tiltY) * Math.min(1, dt * 7);

      ctx.clearRect(0, 0, fw, fh);
      const rotY = now * 0.00032 + tiltY;
      const rotX = 0.36 + Math.sin(now * 0.0004) * 0.12 + tiltX;
      const scale = Math.min(fw, fh) * 0.36;
      const cx = fw * 0.5;
      const cy = fh * 0.5;

      // Subtle architectural halo so the graph anchors the dotted grid
      const halo = ctx.createRadialGradient(cx, cy, 8, cx, cy, Math.min(fw, fh) * 0.48);
      halo.addColorStop(0, "rgba(67, 56, 202, 0.09)");
      halo.addColorStop(1, "rgba(255, 255, 255, 0)");
      ctx.fillStyle = halo;
      ctx.fillRect(0, 0, fw, fh);

      const cosY = Math.cos(rotY);
      const sinY = Math.sin(rotY);
      const cosX = Math.cos(rotX);
      const sinX = Math.sin(rotX);

      const fp = nodes.map((n) => {
        const x1 = n[0] * cosY + n[2] * sinY;
        const z1 = -n[0] * sinY + n[2] * cosY;
        const y2 = n[1] * cosX - z1 * sinX;
        const z2 = n[1] * sinX + z1 * cosX;
        const f = (4.8 / Math.max(0.5, 4.8 - z2)) * scale;
        return [cx + x1 * f, cy - y2 * f, z2] as [number, number, number];
      });

      let hovered = -1;
      if (hoverActive) {
        let best = 36;
        for (let i = 0; i < fp.length; i++) {
          const d = Math.hypot(fp[i][0] - mx, fp[i][1] - my);
          if (d < best) {
            best = d;
            hovered = i;
          }
        }
      }

      const nbrs = new Set<number>();
      ctx.setLineDash([3, 3]);
      for (const [i, j] of edges) {
        const lit = hovered !== -1 && (i === hovered || j === hovered);
        if (lit) {
          nbrs.add(i);
          nbrs.add(j);
        }
        const z = (fp[i][2] + fp[j][2]) * 0.5;
        const a = lit ? 0.96 : 0.28 + Math.max(0, Math.min(1, (z + 1.2) / 2.4)) * 0.42;
        ctx.lineWidth = lit ? 1.8 : 1.1;
        ctx.strokeStyle = lit ? `rgba(67, 56, 202, ${a})` : `rgba(49, 46, 129, ${a.toFixed(3)})`;
        ctx.beginPath();
        ctx.moveTo(fp[i][0], fp[i][1]);
        ctx.lineTo(fp[j][0], fp[j][1]);
        ctx.stroke();
      }

      ctx.setLineDash([]);
      for (let i = 0; i < fp.length; i++) {
        const depth = Math.max(0, Math.min(1, (fp[i][2] + 1.2) / 2.4));
        const isMain = i === hovered;
        const isNbr = nbrs.has(i);
        const rad = isMain ? 5.6 : isNbr ? 4.2 : (nodes[i][3] ? 4.0 : 2.6) + depth * 0.9;
        ctx.fillStyle =
          isMain || isNbr || nodes[i][3]
            ? `rgba(67, 56, 202, ${(isMain ? 1 : 0.78 + depth * 0.22).toFixed(2)})`
            : `rgba(49, 46, 129, ${(0.52 + depth * 0.46).toFixed(2)})`;
        ctx.beginPath();
        ctx.arc(fp[i][0], fp[i][1], rad, 0, Math.PI * 2);
        ctx.fill();
        if (isMain || nodes[i][3]) {
          ctx.strokeStyle = isMain ? "rgba(67, 56, 202, 0.42)" : "rgba(67, 56, 202, 0.2)";
          ctx.lineWidth = isMain ? 2 : 1.2;
          ctx.beginPath();
          ctx.arc(fp[i][0], fp[i][1], isMain ? 9.5 : 6.5, 0, Math.PI * 2);
          ctx.stroke();
        }
      }

      if (hovered !== -1) {
        const label = NODE_LABELS[hovered % NODE_LABELS.length];
        ctx.font = "500 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        const tw = ctx.measureText(label).width + 14;
        const lx = Math.max(8, Math.min(fw - tw - 8, fp[hovered][0] + 12));
        const ly = Math.max(24, fp[hovered][1] - 12);
        ctx.fillStyle = "#171717";
        ctx.fillRect(lx, ly - 16, tw, 22);
        ctx.fillStyle = "#a5b4fc";
        ctx.fillText(label, lx + 7, ly - 2);
      }
    };

    const resize = () => {
      const parent = canvas.parentElement;
      const rect = parent ? parent.getBoundingClientRect() : canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      fw = rect.width >= 20 ? rect.width : 420;
      fh = rect.height >= 20 ? rect.height : 360;
      canvas.width = Math.round(fw * dpr);
      canvas.height = Math.round(fh * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      renderFrame(performance.now());
    };

    const onMove = (e: PointerEvent) => {
      const r = canvas.getBoundingClientRect();
      hoverActive = true;
      mx = e.clientX - r.left;
      my = e.clientY - r.top;
      targetY = ((mx / Math.max(1, r.width)) * 2 - 1) * 0.35;
      targetX = -((my / Math.max(1, r.height)) * 2 - 1) * 0.28;
    };

    const onLeave = () => {
      hoverActive = false;
      targetX = 0;
      targetY = 0;
    };

    canvas.addEventListener("pointermove", onMove);
    canvas.addEventListener("pointerleave", onLeave);
    window.addEventListener("resize", resize);
    const ro = typeof ResizeObserver !== "undefined" && canvas.parentElement
      ? new ResizeObserver(() => resize())
      : null;
    if (ro && canvas.parentElement) ro.observe(canvas.parentElement);

    resize();
    // Draw synchronously on mount so canvas is never blank before rAF or IO
    renderFrame(performance.now());

    const io = new IntersectionObserver(
      (entries) => {
        visible = entries[0]?.isIntersecting ?? true;
        if (visible) {
          lastTime = performance.now();
          renderFrame(lastTime);
        }
      },
      { threshold: 0.05 }
    );
    io.observe(canvas);

    const render = (now: number) => {
      rafId = requestAnimationFrame(render);
      if (!visible) return;
      renderFrame(now);
    };

    rafId = requestAnimationFrame(render);
    return () => {
      cancelAnimationFrame(rafId);
      io.disconnect();
      ro?.disconnect();
      canvas.removeEventListener("pointermove", onMove);
      canvas.removeEventListener("pointerleave", onLeave);
      window.removeEventListener("resize", resize);
    };
  }, []);

  const handleCardMove = (e: ReactPointerEvent<HTMLElement>) => {
    const r = e.currentTarget.getBoundingClientRect();
    e.currentTarget.style.setProperty("--mx", `${e.clientX - r.left}px`);
    e.currentTarget.style.setProperty("--my", `${e.clientY - r.top}px`);
  };

  return (
    <section id="features" className="mm-features-section">
      <div className="mm-container">
        <div className="mm-eyebrow">Capabilities</div>
        <div className="mm-sec-head">
          <div>
            <h2 ref={title.ref} className={`mm-sec-title${title.typing ? " typing" : ""}`}>
              {title.text}
            </h2>
            <p className="mm-sec-sub">
              Unify conversational memory, polyglot code dependencies, bi-temporal snapshots, and dispute resolution inside one local SQLite brain.
            </p>
          </div>
        </div>

        <div className="mm-bento-grid">
          {/* 1. Interactive Memory & Code Graph (Tall Left Card) */}
          <article className="mm-bento-card tall mm-blur-reveal" onPointerMove={handleCardMove}>
            <div className="mm-bento-visual" style={{ minHeight: 340, position: "relative" }}>
              <canvas
                ref={canvasRef}
                width={420}
                height={360}
                aria-hidden="true"
                style={{ position: "absolute", inset: 0, width: "100%", height: "100%", display: "block", cursor: "crosshair" }}
              />
              <span className="mono mm-graph-overlay-pill n1" aria-hidden="true">auth/jwt.py</span>
              <span className="mono mm-graph-overlay-pill n2" aria-hidden="true">schema.sql</span>
              <span className="mono mm-graph-overlay-pill n3 tone-accent" aria-hidden="true">payments-api</span>
              <span className="mono mm-graph-overlay-pill n4 tone-edge" aria-hidden="true">depends_on</span>
              <span className="mono mm-graph-overlay-pill n5 tone-verified" aria-hidden="true">PROVES</span>
            </div>
            <div className="mm-bento-copy">
              <h3>Interactive Memory & Code Graph</h3>
              <p>Hover any node to trace connected beliefs, callers, and files across Python, TS, Go, Rust, and SQL—with click-to-inspect provenance.</p>
              <button type="button" className="mm-card-cta mono" onClick={() => onEnterExplorer(undefined, "graph")}>
                Open Graph <ArrowRight size={12} />
              </button>
            </div>
          </article>

          {/* 2. 100% Local SQLite Brain */}
          <article className="mm-bento-card mm-blur-reveal" onPointerMove={handleCardMove}>
            <div className="mm-bento-visual">
              <svg viewBox="0 0 200 130" width="180" height="118" aria-hidden="true">
                <polygon points="100,14 146,36 146,98 100,120 54,98 54,36" fill="#ffffff" stroke="#312e81" strokeWidth="1.2" strokeDasharray="3 2.5" />
                <polyline points="54,36 100,58 146,36" fill="none" stroke="#312e81" strokeWidth="1.1" strokeDasharray="3 2.5" />
                <line x1="100" y1="58" x2="100" y2="120" stroke="#312e81" strokeWidth="1.1" strokeDasharray="3 2.5" />
                <polygon points="106,62 140,46 140,86 106,102" fill="rgba(67,56,202,0.14)" stroke="#4338ca" strokeWidth="1.2" />
                <circle cx="116" cy="80" r="2.6" fill="#4338ca" />
                <circle cx="129" cy="66" r="2.6" fill="#4338ca" />
                <circle cx="131" cy="83" r="2.4" fill="#4f46e5" />
                <line x1="116" y1="80" x2="129" y2="66" stroke="#4f46e5" strokeWidth="1" />
                <line x1="116" y1="80" x2="131" y2="83" stroke="#4f46e5" strokeWidth="1" />
                <line x1="129" y1="66" x2="131" y2="83" stroke="#4f46e5" strokeWidth="1" />
              </svg>
            </div>
            <div className="mm-bento-copy">
              <h3>Central Local SQLite Brain</h3>
              <p>One hidden database (<code>~/.memorymesh/memory.db</code>) with sub-second local recall, zero cloud lock-in, and zero telemetry.</p>
              <button type="button" className="mm-card-cta mono" onClick={() => onEnterExplorer(undefined, "graph", "connect")}>
                Explore Local DB <ArrowRight size={12} />
              </button>
            </div>
          </article>

          {/* 3. Context-Aware Query Rewrite */}
          <article className="mm-bento-card mm-blur-reveal" onPointerMove={handleCardMove}>
            <div className="mm-bento-visual">
              <div className="mm-query-stack">
                <div className="mm-query-bubble">Q: What is its database?</div>
                <div className="mm-team-tags">
                  <span className="mm-team-tag">SQLite · HISTORICAL</span>
                  <span className="mm-team-tag hit">[ Postgres · ACTIVE ]</span>
                  <span className="mm-team-tag">MySQL · SUPERSEDED</span>
                  <span className="mm-team-tag">Redis · PROPOSAL</span>
                </div>
              </div>
            </div>
            <div className="mm-bento-copy">
              <h3>Context-Aware Query Rewrite</h3>
              <p>Resolves multi-turn pronouns automatically and blends ONNX vectors with FTS5 hybrid search without leaking stale chunks.</p>
              <button type="button" className="mm-card-cta mono" onClick={() => onEnterExplorer(undefined, "wiki")}>
                Open Wiki <ArrowRight size={12} />
              </button>
            </div>
          </article>

          {/* 4. 13 Core · 26 Full MCP Tools · Multi-Agent (Wide Row 2) */}
          <article className="mm-bento-card wide mm-blur-reveal" onPointerMove={handleCardMove}>
            <div className="mm-bento-visual">
              <div className="mm-iso-diamonds" aria-hidden="true">
                <div className="mm-iso-tile"><span className="mm-iso-dot" style={{ background: "#d97757" }} />Claude</div>
                <div className="mm-iso-tile"><span className="mm-iso-dot" style={{ background: "#171717" }} />Cursor</div>
                <div className="mm-iso-tile"><span className="mm-iso-dot" style={{ background: "#4338ca" }} />Antigravity</div>
                <div className="mm-iso-tile"><span className="mm-iso-dot" style={{ background: "#4f46e5" }} />Codex</div>
                <div className="mm-iso-tile"><span className="mm-iso-dot" style={{ background: "#4f46e5" }} />Gemini</div>
                <div className="mm-iso-tile"><span className="mm-iso-dot" style={{ background: "#312e81" }} />26 MCP</div>
              </div>
            </div>
            <div className="mm-bento-copy">
              <h3>13 Core · 26 Full MCP Tools · Shared Across Agents</h3>
              <p>Wire Claude Code, Cursor, Antigravity, and Codex once globally. What one agent verifies is immediately queryable with provenance by every other agent.</p>
              <button type="button" className="mm-card-cta mono" onClick={() => onEnterExplorer(undefined, "sync")}>
                Connect & Sync <ArrowRight size={12} />
              </button>
            </div>
          </article>

          {/* 5. Bi-Temporal Time Travel */}
          <article className="mm-bento-card mm-blur-reveal" onPointerMove={handleCardMove}>
            <div className="mm-bento-visual">
              <svg viewBox="0 0 240 130" width="224" height="122" aria-hidden="true">
                <line className="mm-flow-dash" x1="52" y1="62" x2="120" y2="86" stroke="#4338ca" strokeWidth="1.4" strokeDasharray="3.5 3" />
                <line className="mm-flow-dash" x1="120" y1="86" x2="188" y2="48" stroke="#4338ca" strokeWidth="1.4" strokeDasharray="3.5 3" />
                <line x1="52" y1="62" x2="188" y2="48" stroke="#7c96a8" strokeWidth="1" strokeDasharray="3 3" />
                <circle cx="52" cy="62" r="22" fill="#f8fafc" stroke="#312e81" strokeDasharray="3 2.5" />
                <circle cx="52" cy="62" r="3" fill="#312e81" />
                <text x="52" y="100" textAnchor="middle" fontFamily="monospace" fontSize="10" fill="#312e81">Jan · as_of</text>
                <circle cx="120" cy="86" r="22" fill="rgba(67,56,202,0.12)" stroke="#4338ca" strokeDasharray="3 2.5" />
                <circle cx="120" cy="86" r="3.2" fill="#4338ca" />
                <text x="120" y="122" textAnchor="middle" fontFamily="monospace" fontSize="10" fill="#4f46e5" fontWeight="600">diff()</text>
                <circle cx="188" cy="48" r="22" fill="#f8fafc" stroke="#312e81" strokeDasharray="3 2.5" />
                <circle cx="188" cy="48" r="3" fill="#312e81" />
                <text x="188" y="86" textAnchor="middle" fontFamily="monospace" fontSize="10" fill="#312e81">Now · active</text>
              </svg>
            </div>
            <div className="mm-bento-copy">
              <h3>Bi-Temporal Time Travel</h3>
              <p>Replay valid time separately from recorded time with <code>as_of</code>, <code>known_at</code>, and exact chronological diffs.</p>
              <button type="button" className="mm-card-cta mono" onClick={() => onEnterExplorer(undefined, "timeline")}>
                Open Timeline <ArrowRight size={12} />
              </button>
            </div>
          </article>

          {/* 6. Dispute Queue & Draft Verifier */}
          <article className="mm-bento-card mm-blur-reveal" onPointerMove={handleCardMove}>
            <div className="mm-bento-visual">
              <div className="mm-pr-rows">
                <div className="mm-pr-item"><span>framework → FastAPI</span><span className="mm-pr-pill active">ACTIVE</span></div>
                <div className="mm-pr-item"><span>auth_policy vs cookies</span><span className="mm-pr-pill disputed">DISPUTED</span></div>
                <div className="mm-pr-item"><span>framework → Flask</span><span className="mm-pr-pill hist">HISTORICAL</span></div>
              </div>
            </div>
            <div className="mm-bento-copy">
              <h3>Dispute Queue & Draft Verifier</h3>
              <p>Flags equal-trust contradictions with <code>abstain=true</code>, catches cross-predicate policy clashes, and verifies drafts before sending.</p>
              <button type="button" className="mm-card-cta mono" onClick={() => onEnterExplorer(undefined, "disputes")}>
                View Disputes <ArrowRight size={12} />
              </button>
            </div>
          </article>

          {/* 7. Injection Firewall & Live Ingestion */}
          <article className="mm-bento-card mm-blur-reveal" onPointerMove={handleCardMove}>
            <div className="mm-bento-visual">
              <svg viewBox="0 0 220 130" width="210" height="122" aria-hidden="true">
                <path className="mm-flow-dash" d="M24,96 Q62,96 76,65 T128,65" fill="none" stroke="#4338ca" strokeWidth="1.6" strokeDasharray="3 3" />
                <polygon points="76,57 84,65 76,73 68,65" fill="#4f46e5" />
                <path d="M132,32 L176,44 L176,74 C176,94 154,106 154,106 C154,106 132,94 132,74 Z" fill="rgba(67,56,202,0.12)" stroke="#4338ca" strokeWidth="1.3" strokeDasharray="3.5 2.5" />
                <polyline points="145,69 152,76 164,61" fill="none" stroke="#312e81" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </div>
            <div className="mm-bento-copy">
              <h3>Injection Firewall & Provenance</h3>
              <p>Quarantines prompt injections automatically and backs every belief with SHA-256 verified verbatim quotes and 1-click Undo.</p>
              <button type="button" className="mm-card-cta mono" onClick={() => onEnterExplorer(undefined, "graph", "ingest")}>
                View Provenance <ArrowRight size={12} />
              </button>
            </div>
          </article>
        </div>
      </div>
    </section>
  );
}
