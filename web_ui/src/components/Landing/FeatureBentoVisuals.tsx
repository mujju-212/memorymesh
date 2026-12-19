import { useEffect, useId, useState } from "react";

interface VisualClassProps {
  className?: string;
}

export interface TrustGlyphProps {
  kind: "sqlite" | "temporal" | "zero_llm" | "quarantine";
  className?: string;
}

function usePrefersReducedMotion(): boolean {
  const [reduced, setReduced] = useState<boolean>(() => {
    if (typeof window === "undefined" || !window.matchMedia) return false;
    return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  });

  useEffect(() => {
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!mq) return;
    const onChange = (e: MediaQueryListEvent) => setReduced(e.matches);
    mq.addEventListener?.("change", onChange);
    return () => mq.removeEventListener?.("change", onChange);
  }, []);

  return reduced;
}

const BENTO_KEYFRAMES = `
@keyframes mmPacketH {
  0% { transform: translateX(-10px); opacity: 0; }
  20% { opacity: 1; }
  80% { opacity: 1; }
  100% { transform: translateX(176px); opacity: 0; }
}
@keyframes mmPacketV {
  0% { transform: translateY(-10px); opacity: 0; }
  20% { opacity: 1; }
  80% { opacity: 1; }
  100% { transform: translateY(176px); opacity: 0; }
}
@keyframes mmDashFlow {
  to { stroke-dashoffset: -28; }
}
@keyframes mmOrbitSpin {
  to { transform: rotate(360deg); }
}
@keyframes mmWordmarkShimmer {
  0% { stroke-dashoffset: 0; }
  100% { stroke-dashoffset: -24; }
}
@media (prefers-reduced-motion: reduce) {
  .mm-anim-dash,
  .mm-anim-spin,
  .mm-anim-cta,
  .mm-anim-shimmer,
  .mm-iso-packet {
    animation: none !important;
  }
}
`;

function useEnsureBentoKeyframes() {
  useEffect(() => {
    if (typeof document === "undefined") return;
    if (document.getElementById("mm-bento-keyframes")) return;
    const styleEl = document.createElement("style");
    styleEl.id = "mm-bento-keyframes";
    styleEl.textContent = BENTO_KEYFRAMES;
    document.head.appendChild(styleEl);
  }, []);
}

const ISO_TILES: ReadonlyArray<{ id: string; tag: string; role: "core" | "code" | "fact" }> = [
  { id: "0,0", tag: "AST", role: "code" },
  { id: "0,1", tag: "WAL", role: "core" },
  { id: "0,2", tag: "FTS5", role: "fact" },
  { id: "0,3", tag: "VEC", role: "code" },
  { id: "1,0", tag: "ENV", role: "fact" },
  { id: "1,1", tag: "GATE", role: "core" },
  { id: "1,2", tag: "t₀→t₁", role: "core" },
  { id: "1,3", tag: "DIFF", role: "fact" },
  { id: "2,0", tag: "DEPS", role: "code" },
  { id: "2,1", tag: "VERIFY", role: "fact" },
  { id: "2,2", tag: "LOCK", role: "core" },
  { id: "2,3", tag: "MCP", role: "code" },
  { id: "3,0", tag: "HASH", role: "fact" },
  { id: "3,1", tag: "IMPT", role: "code" },
  { id: "3,2", tag: "TEST", role: "fact" },
  { id: "3,3", tag: "SYNC", role: "core" },
];

export function IsometricTileGrid({ className }: VisualClassProps = {}) {
  useEnsureBentoKeyframes();
  const reducedMotion = usePrefersReducedMotion();
  const [hoveredIdx, setHoveredIdx] = useState<number | null>(null);
  const [pulseStep, setPulseStep] = useState(0);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (reducedMotion || paused) return;
    const id = window.setInterval(() => {
      setPulseStep((prev) => (prev + 1) % 4);
    }, 1800);
    return () => window.clearInterval(id);
  }, [reducedMotion, paused]);

  const activeRow = hoveredIdx !== null ? Math.floor(hoveredIdx / 4) : pulseStep;
  const activeCol = hoveredIdx !== null ? hoveredIdx % 4 : (pulseStep + 1) % 4;

  return (
    <div
      className={className ? `iso-matrix ${className}` : "iso-matrix"}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => {
        setPaused(false);
        setHoveredIdx(null);
      }}
      style={{
        position: "relative",
        width: "100%",
        minHeight: 280,
        height: "100%",
        overflow: "hidden",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        background: "radial-gradient(circle at 50% 45%, rgba(67, 56, 202, 0.1), rgba(248, 250, 252, 0.4) 62%, transparent 88%)",
      }}
    >
      <div
        className="iso iso-plane"
        aria-label="Interactive isometric memory and AST lattice"
        style={{
          position: "relative",
          display: "grid",
          gridTemplateColumns: "repeat(4, 42px)",
          gridTemplateRows: "repeat(4, 42px)",
          gap: 8,
          transform: "perspective(840px) rotateX(55deg) rotateZ(-45deg)",
          transformStyle: "preserve-3d",
          padding: 8,
        }}
      >
        {ISO_TILES.map((tile, idx) => {
          const row = Math.floor(idx / 4);
          const col = idx % 4;
          const isRowActive = row === activeRow;
          const isColActive = col === activeCol;
          const isFocus = idx === hoveredIdx || (hoveredIdx === null && isRowActive && isColActive);
          const isLinked = isRowActive || isColActive;

          const bg = isFocus
            ? "#312e81"
            : isLinked
            ? "rgba(67, 56, 202, 0.18)"
            : tile.role === "core"
            ? "rgba(79, 70, 229, 0.1)"
            : "#ffffff";

          const border = isFocus
            ? "1.5px solid #4338ca"
            : isLinked
            ? "1px solid #4338ca"
            : "1px dashed rgba(49, 46, 129, 0.28)";

          return (
            <button
              key={tile.id}
              type="button"
              data-lit={isFocus ? "true" : undefined}
              onMouseEnter={() => setHoveredIdx(idx)}
              onFocus={() => setHoveredIdx(idx)}
              onBlur={() => setHoveredIdx(null)}
              onClick={() => setHoveredIdx(idx === hoveredIdx ? null : idx)}
              aria-label={`Isometric node ${tile.tag}`}
              aria-pressed={idx === hoveredIdx}
              style={{
                width: 42,
                height: 42,
                padding: 0,
                borderRadius: 3,
                border,
                background: bg,
                color: isFocus ? "#ffffff" : isLinked ? "#312e81" : "rgba(49, 46, 129, 0.72)",
                fontFamily: 'var(--font-mono, "Geist Mono", ui-monospace, monospace)',
                fontSize: 9,
                fontWeight: 700,
                letterSpacing: "0.02em",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                cursor: "pointer",
                transform: isFocus
                  ? "translateZ(10px)"
                  : isLinked
                  ? "translateZ(4px)"
                  : "translateZ(0px)",
                boxShadow: isFocus
                  ? "0 8px 16px rgba(67, 56, 202, 0.32)"
                  : isLinked
                  ? "0 4px 10px rgba(49, 46, 129, 0.12)"
                  : "none",
                transition: "transform 220ms ease, background 220ms ease, border-color 220ms ease, box-shadow 220ms ease",
              }}
            >
              {tile.tag}
            </button>
          );
        })}

        {/* Traveling glowing data packets across active row and column */}
        {!reducedMotion && (
          <>
            <span
              className="mm-iso-packet"
              aria-hidden="true"
              style={{
                position: "absolute",
                top: 8 + activeRow * 50 + 18,
                left: 8,
                width: 14,
                height: 6,
                borderRadius: 999,
                background: "linear-gradient(90deg, rgba(49,46,129,0.2), #4338ca)",
                boxShadow: "0 0 10px #4338ca",
                pointerEvents: "none",
                animation: "mmPacketH 1.5s linear infinite",
              }}
            />
            <span
              className="mm-iso-packet"
              aria-hidden="true"
              style={{
                position: "absolute",
                top: 8,
                left: 8 + activeCol * 50 + 18,
                width: 6,
                height: 14,
                borderRadius: 999,
                background: "linear-gradient(180deg, rgba(67,56,202,0.25), #312e81)",
                boxShadow: "0 0 8px rgba(49, 46, 129, 0.65)",
                pointerEvents: "none",
                animation: "mmPacketV 1.7s linear infinite",
              }}
            />
          </>
        )}
      </div>

      <div
        style={{
          position: "absolute",
          bottom: 8,
          left: 10,
          right: 10,
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          fontFamily: 'var(--font-mono, "Geist Mono", ui-monospace, monospace)',
          fontSize: 10,
          color: "rgba(49, 46, 129, 0.72)",
          pointerEvents: "none",
        }}
      >
        <span>LATTICE ROW {activeRow + 1} · COL {activeCol + 1}</span>
        <span style={{ color: "#4f46e5", fontWeight: 600 }}>
          {hoveredIdx !== null ? `FOCUS: ${ISO_TILES[hoveredIdx].tag}` : "HOVER TILE TO TRACE"}
        </span>
      </div>
    </div>
  );
}

export function LocalSqliteVisual({ className }: VisualClassProps = {}) {
  useEnsureBentoKeyframes();
  const reducedMotion = usePrefersReducedMotion();

  return (
    <div className={className} style={{ width: "100%", minWidth: 0, padding: "8px 6px" }}>
      <svg
        viewBox="0 0 390 156"
        width="100%"
        role="img"
        aria-label="Local SQLite WAL, FTS5, and ws_claim_vec architecture inside .memorymesh/memory.db"
        style={{ display: "block", width: "100%", height: "auto" }}
      >
        {/* Outer .memorymesh/memory.db container */}
        <rect
          x="6"
          y="10"
          width="378"
          height="136"
          rx="6"
          fill="#f8fafc"
          stroke="rgba(49, 46, 129, 0.25)"
          strokeDasharray="4 4"
          strokeWidth="1.2"
        />
        {/* Corner L-brackets */}
        <path
          d="M6 20 V10 H16 M374 10 H384 V20 M384 136 V146 H374 M16 146 H6 V136"
          fill="none"
          stroke="#4338ca"
          strokeWidth="2"
        />
        <text
          x="16"
          y="26"
          fill="#312e81"
          fontSize="10"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          .memorymesh/memory.db
        </text>
        <text
          x="372"
          y="26"
          textAnchor="end"
          fill="#4f46e5"
          fontSize="9"
          fontWeight="600"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          LOCAL · ZERO CLOUD
        </text>

        {/* Left WAL Append Stream */}
        <rect x="16" y="46" width="84" height="78" rx="4" fill="#ffffff" stroke="#312e81" strokeWidth="1.3" />
        <text
          x="58"
          y="67"
          textAnchor="middle"
          fill="#171717"
          fontSize="10.5"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          SQLite WAL
        </text>
        <text
          x="58"
          y="83"
          textAnchor="middle"
          fill="#4f46e5"
          fontSize="9"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          events_log
        </text>
        <rect x="24" y="94" width="68" height="18" rx="3" fill="rgba(67, 56, 202, 0.12)" stroke="rgba(67, 56, 202, 0.45)" />
        <text
          x="58"
          y="106"
          textAnchor="middle"
          fill="#312e81"
          fontSize="8.5"
          fontWeight="600"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          APPEND-ONLY
        </text>

        {/* Connecting buses from WAL to FTS5 & ws_claim_vec */}
        <path
          d="M100 72 H146 C162 72 162 58 180 58 H196"
          fill="none"
          stroke="#4338ca"
          strokeWidth="1.6"
          strokeDasharray="4 4"
          className={reducedMotion ? undefined : "mm-anim-dash"}
          style={reducedMotion ? undefined : { animation: "mmDashFlow 1.4s linear infinite" }}
        />
        <path
          d="M100 98 H146 C162 98 162 109 180 109 H196"
          fill="none"
          stroke="#4f46e5"
          strokeWidth="1.6"
          strokeDasharray="4 4"
          className={reducedMotion ? undefined : "mm-anim-dash"}
          style={reducedMotion ? undefined : { animation: "mmDashFlow 1.6s linear infinite" }}
        />

        {/* Center Commit Gate Pulse Node */}
        <circle cx="146" cy="85" r="11" fill="#312e81" stroke="#4338ca" strokeWidth="1.8" />
        <text
          x="146"
          y="88.5"
          textAnchor="middle"
          fill="#ffffff"
          fontSize="8.5"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          TX
        </text>

        {/* Right Top: FTS5 */}
        <rect x="196" y="38" width="178" height="40" rx="4" fill="#ffffff" stroke="#4f46e5" strokeWidth="1.3" />
        <circle cx="210" cy="58" r="4" fill="#4338ca" />
        <text
          x="220"
          y="54.5"
          fill="#171717"
          fontSize="10"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          FTS5 Index
        </text>
        <text
          x="220"
          y="69"
          fill="rgba(0, 23, 31, 0.65)"
          fontSize="8.5"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          BM25 lexical + exact match
        </text>

        {/* Right Bottom: ws_claim_vec */}
        <rect x="196" y="88" width="178" height="42" rx="4" fill="#312e81" stroke="#4338ca" strokeWidth="1.4" />
        <circle cx="210" cy="109" r="4" fill="#4338ca" />
        <text
          x="220"
          y="105.5"
          fill="#ffffff"
          fontSize="10"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          ws_claim_vec
        </text>
        <text
          x="220"
          y="120"
          fill="rgba(255, 255, 255, 0.8)"
          fontSize="8.5"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          hybrid vec · 228ms p95
        </text>
      </svg>
    </div>
  );
}

const QUERY_ROUTES = [
  {
    id: "auth",
    query: 'Q: "auth + pgvector?"',
    tokens: "[232 tok]",
    cut: "[0 cut]",
    trust: "[VERIFIED_TOOL]",
    path: "FTS5 -> claims(ACTIVE) -> app/auth/utils.py",
    latency: "2.09 s · 19.3% budget",
  },
  {
    id: "docker",
    query: 'Q: "docker base + ports?"',
    tokens: "[148 tok]",
    cut: "[0 cut]",
    trust: "[SYSTEM_OF_RECORD]",
    path: "Dockerfile -> python:3.11-slim + 5000/3000",
    latency: "0.42 s · 0 LLM tokens",
  },
] as const;

export function QueryRoutingVisual({ className }: VisualClassProps = {}) {
  useEnsureBentoKeyframes();
  const [routeIdx, setRouteIdx] = useState(0);
  const reducedMotion = usePrefersReducedMotion();
  const active = QUERY_ROUTES[routeIdx];

  return (
    <div
      className={className}
      style={{
        width: "100%",
        minWidth: 0,
        padding: "12px 14px",
        display: "flex",
        flexDirection: "column",
        gap: 10,
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          flexWrap: "wrap",
          padding: "8px 10px",
          background: "#312e81",
          color: "#ffffff",
          borderRadius: 4,
          border: "1px solid #4338ca",
          fontFamily: 'var(--font-mono, "Geist Mono", ui-monospace, monospace)',
          fontSize: 11.5,
          fontWeight: 600,
        }}
      >
        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
          {active.query}
        </span>
        <div style={{ display: "flex", gap: 4 }}>
          {QUERY_ROUTES.map((item, idx) => (
            <button
              key={item.id}
              type="button"
              aria-pressed={routeIdx === idx}
              onClick={() => setRouteIdx(idx)}
              style={{
                padding: "2px 7px",
                borderRadius: 3,
                border: routeIdx === idx ? "1px solid #4338ca" : "1px solid rgba(255,255,255,0.28)",
                background: routeIdx === idx ? "#4338ca" : "transparent",
                color: routeIdx === idx ? "#171717" : "#ffffff",
                fontSize: 10,
                fontWeight: 700,
                cursor: "pointer",
              }}
            >
              {idx === 0 ? "auth" : "env"}
            </button>
          ))}
        </div>
      </div>

      {/* Routing chips */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          gap: 6,
          fontFamily: 'var(--font-mono, "Geist Mono", ui-monospace, monospace)',
          fontSize: 10.5,
          fontWeight: 600,
        }}
      >
        <span
          style={{
            padding: "3px 7px",
            borderRadius: 3,
            background: "rgba(67, 56, 202, 0.14)",
            border: "1px solid rgba(67, 56, 202, 0.5)",
            color: "#312e81",
          }}
        >
          {active.tokens}
        </span>
        <span
          style={{
            padding: "3px 7px",
            borderRadius: 3,
            background: "#312e81",
            border: "1px solid #4f46e5",
            color: "#ffffff",
          }}
        >
          {active.cut}
        </span>
        <span
          style={{
            padding: "3px 7px",
            borderRadius: 3,
            background: "rgba(79, 70, 229, 0.1)",
            border: "1px solid rgba(79, 70, 229, 0.45)",
            color: "#4f46e5",
          }}
        >
          {active.trust}
        </span>
      </div>

      {/* Route trace SVG + clean wrapped path/latency caption */}
      <svg viewBox="0 0 340 22" width="100%" aria-hidden="true" style={{ display: "block", width: "100%", height: "auto" }}>
        <line
          x1="10"
          y1="11"
          x2="330"
          y2="11"
          stroke="rgba(49, 46, 129, 0.22)"
          strokeWidth="1.4"
        />
        <line
          x1="10"
          y1="11"
          x2="280"
          y2="11"
          stroke="#4338ca"
          strokeWidth="2"
          strokeDasharray="5 4"
          className={reducedMotion ? undefined : "mm-anim-dash"}
          style={reducedMotion ? undefined : { animation: "mmDashFlow 1.2s linear infinite" }}
        />
        <circle cx="10" cy="11" r="4" fill="#312e81" />
        <circle cx="145" cy="11" r="4.5" fill="#4f46e5" />
        <circle cx="280" cy="11" r="5" fill="#4338ca" stroke="#312e81" strokeWidth="1.5" />
      </svg>
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          justifyContent: "space-between",
          alignItems: "baseline",
          gap: "4px 10px",
          fontFamily: 'var(--font-mono, "Geist Mono", ui-monospace, monospace)',
          fontSize: 10,
        }}
      >
        <span style={{ color: "#312e81", overflowWrap: "anywhere" }}>{active.path}</span>
        <span style={{ color: "#4f46e5", fontWeight: 600, whiteSpace: "nowrap" }}>{active.latency}</span>
      </div>
    </div>
  );
}

const MCP_SATELLITES = [
  { id: "antigravity", label: "Antigravity", x: 74, y: 38, sub: "24 tools · stdio" },
  { id: "claude", label: "Claude Code", x: 346, y: 38, sub: "hooks + MCP" },
  { id: "cursor", label: "Cursor", x: 74, y: 132, sub: ".cursor/mcp.json" },
  { id: "cli", label: "CLI", x: 346, y: 132, sub: "memorymesh mcp" },
] as const;

export function McpOrbitVisual({ className }: VisualClassProps = {}) {
  useEnsureBentoKeyframes();
  const [selected, setSelected] = useState<string>("antigravity");
  const reducedMotion = usePrefersReducedMotion();

  const cx = 210;
  const cy = 85;

  return (
    <div className={className} style={{ width: "100%", minWidth: 0, padding: "10px 12px" }}>
      <svg
        viewBox="0 0 420 170"
        width="100%"
        role="img"
        aria-label="MCP central hub connected radially to Antigravity, Claude Code, Cursor, and CLI"
        style={{ display: "block", width: "100%", height: "auto", overflow: "visible" }}
      >
        {/* Outer subtle orbital ring */}
        <ellipse
          cx={cx}
          cy={cy}
          rx="144"
          ry="62"
          fill="none"
          stroke="rgba(79, 70, 229, 0.22)"
          strokeDasharray="3 5"
          strokeWidth="1.2"
        />

        {/* Rotating dashed inner ring */}
        <g
          style={{
            transformOrigin: `${cx}px ${cy}px`,
            animation: reducedMotion ? undefined : "mmOrbitSpin 22s linear infinite",
          }}
          className={reducedMotion ? undefined : "mm-anim-spin"}
        >
          <circle
            cx={cx}
            cy={cy}
            r="38"
            fill="none"
            stroke="rgba(67, 56, 202, 0.55)"
            strokeDasharray="6 6"
            strokeWidth="1.5"
          />
        </g>

        {/* Radial connections */}
        {MCP_SATELLITES.map((sat) => {
          const isHot = selected === sat.id;
          return (
            <line
              key={`line-${sat.id}`}
              x1={cx}
              y1={cy}
              x2={sat.x}
              y2={sat.y}
              stroke={isHot ? "#4338ca" : "rgba(79, 70, 229, 0.36)"}
              strokeWidth={isHot ? 2 : 1.2}
              strokeDasharray="4 4"
              className={reducedMotion ? undefined : "mm-anim-dash"}
              style={
                reducedMotion
                  ? undefined
                  : { animation: `mmDashFlow ${isHot ? "1.0s" : "2.2s"} linear infinite` }
              }
            />
          );
        })}

        {/* Central MCP Hub */}
        <circle cx={cx} cy={cy} r="26" fill="#312e81" stroke="#4338ca" strokeWidth="2" />
        <text
          x={cx}
          y={cy - 2}
          textAnchor="middle"
          fill="#ffffff"
          fontSize="12"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          MCP
        </text>
        <text
          x={cx}
          y={cy + 11}
          textAnchor="middle"
          fill="#4338ca"
          fontSize="8"
          fontWeight="600"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          24 TOOLS
        </text>

        {/* Satellite IDE & CLI nodes */}
        {MCP_SATELLITES.map((sat) => {
          const isHot = selected === sat.id;
          return (
            <g
              key={sat.id}
              tabIndex={0}
              role="button"
              aria-pressed={isHot}
              aria-label={`Select ${sat.label} (${sat.sub})`}
              onMouseEnter={() => setSelected(sat.id)}
              onFocus={() => setSelected(sat.id)}
              onClick={() => setSelected(sat.id)}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  setSelected(sat.id);
                }
              }}
              style={{ cursor: "pointer" }}
            >
              <rect
                x={sat.x - 56}
                y={sat.y - 20}
                width="112"
                height="40"
                rx="4"
                fill={isHot ? "#312e81" : "#ffffff"}
                stroke={isHot ? "#4338ca" : "rgba(49, 46, 129, 0.25)"}
                strokeWidth={isHot ? 1.8 : 1.2}
              />
              <circle
                cx={sat.x - 42}
                cy={sat.y - 4}
                r="3.5"
                fill={isHot ? "#4338ca" : "#4f46e5"}
              />
              <text
                x={sat.x - 33}
                y={sat.y - 1}
                fill={isHot ? "#ffffff" : "#171717"}
                fontSize="10.5"
                fontWeight="700"
                fontFamily='var(--font-sans, "Geist", system-ui, sans-serif)'
              >
                {sat.label}
              </text>
              <text
                x={sat.x - 42}
                y={sat.y + 12}
                fill={isHot ? "rgba(255,255,255,0.78)" : "rgba(49,46,129,0.68)"}
                fontSize="8.5"
                fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
              >
                {sat.sub}
              </text>
            </g>
          );
        })}
      </svg>
    </div>
  );
}

const DRIFT_ENTRIES = [
  {
    file: "pyproject.toml",
    stale: 'requires-python = ">=3.10"',
    live: 'requires-python = ">=3.12"',
    badge: "DRIFT · verify",
    isDrift: true,
  },
  {
    file: "Dockerfile",
    stale: "FROM python:3.10-slim",
    live: "FROM python:3.11-slim",
    badge: "SUPERSEDED t₀→t₁",
    isDrift: true,
  },
  {
    file: ".env.example",
    stale: "18 keys (cached)",
    live: "19 keys (JWT_SECRET_KEY)",
    badge: "DRIFT · verify",
    isDrift: true,
  },
] as const;

export function DriftSlideVisual({ className }: VisualClassProps = {}) {
  const reducedMotion = usePrefersReducedMotion();
  const [index, setIndex] = useState(0);
  const [paused, setPaused] = useState(false);

  useEffect(() => {
    if (reducedMotion || paused) return;
    const id = window.setInterval(() => {
      setIndex((prev) => (prev + 1) % DRIFT_ENTRIES.length);
    }, 2600);
    return () => window.clearInterval(id);
  }, [reducedMotion, paused]);

  const entry = DRIFT_ENTRIES[index];

  return (
    <div
      className={className ? `pr-slide ${className}` : "pr-slide"}
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      style={{
        width: "100%",
        minWidth: 0,
        padding: "12px 14px",
        display: "flex",
        flexDirection: "column",
        gap: 8,
        fontFamily: 'var(--font-mono, "Geist Mono", ui-monospace, monospace)',
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <span style={{ fontSize: 10.5, fontWeight: 700, color: "#312e81" }}>
          {entry.file}
        </span>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          <span
            style={{
              padding: "2px 7px",
              borderRadius: 3,
              fontSize: 9.5,
              fontWeight: 700,
              background: "rgba(217, 119, 6, 0.14)",
              color: "#92400e",
              border: "1px solid rgba(217, 119, 6, 0.42)",
            }}
          >
            {entry.badge}
          </span>
          <button
            type="button"
            onClick={() => setIndex((prev) => (prev + 1) % DRIFT_ENTRIES.length)}
            aria-label="Cycle drift check entry"
            style={{
              padding: "2px 6px",
              borderRadius: 3,
              border: "1px solid rgba(49, 46, 129, 0.25)",
              background: "#ffffff",
              color: "#312e81",
              fontSize: 9.5,
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            {index + 1}/{DRIFT_ENTRIES.length}
          </button>
        </div>
      </div>

      {/* Clean unclipped active drift entry card */}
      <div
        key={entry.file}
        style={{
          borderRadius: 4,
          border: "1px dashed rgba(49, 46, 129, 0.26)",
          background: "#f8fafc",
          padding: 8,
          display: "flex",
          flexDirection: "column",
          gap: 6,
        }}
      >
        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            padding: "4px 8px",
            borderRadius: 3,
            background: "rgba(0, 23, 31, 0.05)",
            color: "rgba(0, 23, 31, 0.56)",
            fontSize: 10.5,
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
            - snapshot: {entry.stale}
          </span>
          <span style={{ fontSize: 9, fontWeight: 700, flexShrink: 0 }}>STALE</span>
        </div>

        <div
          style={{
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            gap: 8,
            padding: "5px 8px",
            borderRadius: 3,
            background: "#312e81",
            borderLeft: "3px solid #4338ca",
            color: "#ffffff",
            fontSize: 10.5,
            fontWeight: 600,
            whiteSpace: "nowrap",
            overflow: "hidden",
            textOverflow: "ellipsis",
          }}
        >
          <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
            + {entry.file} {index === 0 ? ">=3.12" : entry.live}
          </span>
          <span style={{ fontSize: 9, color: "#4338ca", fontWeight: 700, flexShrink: 0 }}>
            LIVE
          </span>
        </div>
      </div>
    </div>
  );
}

export function QuarantineFirewallVisual({ className }: VisualClassProps = {}) {
  useEnsureBentoKeyframes();
  const reducedMotion = usePrefersReducedMotion();

  return (
    <div className={className} style={{ width: "100%", minWidth: 0, padding: "8px 10px" }}>
      <svg
        viewBox="0 0 360 156"
        width="100%"
        role="img"
        aria-label="Quarantine firewall routing verified facts to ACTIVE while deflecting <!-- override --> into QUARANTINED"
        style={{ display: "block", width: "100%", height: "auto", overflow: "visible" }}
      >
        {/* Clean fact path straight through */}
        <line
          x1="122"
          y1="40"
          x2="238"
          y2="40"
          stroke="#4338ca"
          strokeWidth="2"
          strokeDasharray="5 4"
          className={reducedMotion ? undefined : "mm-anim-dash"}
          style={reducedMotion ? undefined : { animation: "mmDashFlow 1.2s linear infinite" }}
        />

        {/* Untrusted injection path deflected downward */}
        <path
          d="M 122 104 H 168 Q 178 104 182 114 L 194 128 Q 200 134 212 134 H 238"
          fill="none"
          stroke="#b91c1c"
          strokeWidth="1.8"
          strokeDasharray="4 4"
          className={reducedMotion ? undefined : "mm-anim-dash"}
          style={reducedMotion ? undefined : { animation: "mmDashFlow 1.6s linear infinite" }}
        />

        {/* Center Firewall Gate */}
        <line
          x1="178"
          y1="14"
          x2="178"
          y2="144"
          stroke="#312e81"
          strokeWidth="2"
          strokeDasharray="4 3"
        />
        <rect x="148" y="64" width="60" height="22" rx="3" fill="#312e81" stroke="#4338ca" strokeWidth="1.3" />
        <text
          x="178"
          y="78.5"
          textAnchor="middle"
          fill="#ffffff"
          fontSize="8.5"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          FIREWALL
        </text>

        {/* Left Inputs */}
        <rect x="6" y="22" width="116" height="36" rx="4" fill="#ffffff" stroke="#4f46e5" strokeWidth="1.3" />
        <text
          x="14"
          y="38"
          fill="#171717"
          fontSize="9.5"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          flask==3.0.3
        </text>
        <text
          x="14"
          y="50"
          fill="#4f46e5"
          fontSize="8"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          VERIFIED_TOOL
        </text>

        <rect
          x="6"
          y="86"
          width="116"
          height="36"
          rx="4"
          fill="rgba(217, 119, 6, 0.08)"
          stroke="#d97706"
          strokeDasharray="3 3"
          strokeWidth="1.3"
        />
        <text
          x="14"
          y="102"
          fill="#92400e"
          fontSize="9"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          {"<!-- override -->"}
        </text>
        <text
          x="14"
          y="114"
          fill="#991b1b"
          fontSize="8"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          EXTERNAL_UNTRUSTED
        </text>

        {/* Right Outputs */}
        <rect x="238" y="22" width="116" height="36" rx="4" fill="#312e81" stroke="#4338ca" strokeWidth="1.5" />
        <circle cx="250" cy="40" r="3.5" fill="#4338ca" />
        <text
          x="260"
          y="38"
          fill="#ffffff"
          fontSize="10"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          ACTIVE
        </text>
        <text
          x="260"
          y="50"
          fill="rgba(255,255,255,0.78)"
          fontSize="8"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          recallable fact
        </text>

        <rect
          x="238"
          y="114"
          width="116"
          height="36"
          rx="4"
          fill="rgba(185, 28, 28, 0.09)"
          stroke="#b91c1c"
          strokeDasharray="4 3"
          strokeWidth="1.5"
        />
        <circle cx="250" cy="132" r="3.5" fill="#b91c1c" />
        <text
          x="260"
          y="130"
          fill="#991b1b"
          fontSize="9.5"
          fontWeight="700"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          QUARANTINED
        </text>
        <text
          x="260"
          y="142"
          fill="#92400e"
          fontSize="8"
          fontFamily='var(--font-mono, "Geist Mono", ui-monospace, monospace)'
        >
          Superseded facts closed
        </text>
      </svg>
    </div>
  );
}

export function TrustGlyph({ kind, className }: TrustGlyphProps) {
  return (
    <svg
      width={96}
      height={96}
      viewBox="0 0 96 96"
      fill="none"
      className={className}
      aria-hidden="true"
      style={{ display: "block", flexShrink: 0 }}
    >
      {/* Common delicate dashed guide corners */}
      <path
        d="M8 18 V8 H18 M78 8 H88 V18 M88 78 V88 H78 M18 88 H8 V78"
        stroke="#4338ca"
        strokeWidth="1.5"
        strokeDasharray="4 4"
      />

      {kind === "sqlite" && (
        <>
          <ellipse cx="48" cy="28" rx="26" ry="10" stroke="#312e81" strokeWidth="1.6" strokeDasharray="4 4" />
          <path d="M22 28 V68 C22 73.5 33.6 78 48 78 C62.4 78 74 73.5 74 68 V28" stroke="#312e81" strokeWidth="1.6" strokeDasharray="4 4" />
          <path d="M22 48 C22 53.5 33.6 58 48 58 C62.4 58 74 53.5 74 48" stroke="#4338ca" strokeWidth="1.6" strokeDasharray="4 4" />
          <ellipse cx="48" cy="28" rx="12" ry="4.5" stroke="#4338ca" strokeWidth="1.5" />
          <circle cx="48" cy="28" r="2.8" fill="#4338ca" />
          <circle cx="34" cy="61" r="2.5" fill="#312e81" />
          <circle cx="62" cy="61" r="2.5" fill="#4338ca" />
        </>
      )}

      {kind === "temporal" && (
        <>
          <circle cx="38" cy="48" r="22" stroke="#312e81" strokeWidth="1.6" strokeDasharray="4 4" />
          <circle cx="58" cy="48" r="22" stroke="#4338ca" strokeWidth="1.6" strokeDasharray="4 4" />
          <line x1="22" y1="48" x2="74" y2="48" stroke="#312e81" strokeWidth="1.4" strokeDasharray="4 4" />
          <path d="M44 42 L52 48 L44 54" stroke="#4338ca" strokeWidth="1.8" />
          <circle cx="38" cy="48" r="3" fill="#312e81" />
          <circle cx="58" cy="48" r="3.5" fill="#4338ca" />
          <circle cx="48" cy="29" r="2.2" fill="#4338ca" />
          <circle cx="48" cy="67" r="2.2" fill="#312e81" />
        </>
      )}

      {kind === "zero_llm" && (
        <>
          <polygon
            points="48,14 80,34 80,62 48,82 16,62 16,34"
            stroke="#312e81"
            strokeWidth="1.6"
            strokeDasharray="4 4"
          />
          <polygon
            points="48,26 68,48 48,70 28,48"
            stroke="#4338ca"
            strokeWidth="1.6"
            strokeDasharray="4 4"
          />
          <line x1="16" y1="34" x2="80" y2="62" stroke="#312e81" strokeWidth="1.2" strokeDasharray="4 4" />
          <line x1="80" y1="34" x2="16" y2="62" stroke="#312e81" strokeWidth="1.2" strokeDasharray="4 4" />
          <circle cx="48" cy="48" r="5" fill="#ffffff" stroke="#4338ca" strokeWidth="2" />
          <circle cx="48" cy="14" r="2.5" fill="#4338ca" />
          <circle cx="48" cy="82" r="2.5" fill="#312e81" />
        </>
      )}

      {kind === "quarantine" && (
        <>
          <path
            d="M48 14 L76 26 V49 C76 66 64 78 48 84 C32 78 20 66 20 49 V26 Z"
            stroke="#312e81"
            strokeWidth="1.6"
            strokeDasharray="4 4"
          />
          <path
            d="M48 24 L66 32 V49 C66 60 58 69 48 73 C38 69 30 60 30 49 V32 Z"
            stroke="#4338ca"
            strokeWidth="1.5"
            strokeDasharray="4 4"
          />
          <line x1="36" y1="38" x2="60" y2="62" stroke="#312e81" strokeWidth="1.6" strokeDasharray="4 4" />
          <line x1="60" y1="38" x2="36" y2="62" stroke="#4338ca" strokeWidth="1.6" />
          <circle cx="48" cy="48" r="3" fill="#4338ca" />
        </>
      )}
    </svg>
  );
}

export function CtaPerspectiveSvg({ className }: VisualClassProps = {}) {
  useEnsureBentoKeyframes();
  const reducedMotion = usePrefersReducedMotion();
  const uid = useId().replace(/:/g, "");
  const gradId = `mm-cta-grad-${uid}`;
  const maskId = `mm-cta-mask-${uid}`;

  return (
    <div
      className={className}
      aria-hidden="true"
      style={{
        position: "absolute",
        inset: 0,
        pointerEvents: "none",
        overflow: "hidden",
      }}
    >
      <svg
        viewBox="0 0 1200 280"
        width="100%"
        height="100%"
        preserveAspectRatio="none"
        style={{ display: "block", width: "100%", height: "100%" }}
      >
        <defs>
          <linearGradient id={gradId} x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0.95" />
            <stop offset="55%" stopColor="#ffffff" stopOpacity="0.45" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0" />
          </linearGradient>
          <mask id={maskId}>
            <rect width="1200" height="280" fill={`url(#${gradId})`} />
          </mask>
        </defs>

        <g mask={`url(#${maskId})`} fill="none">
          {/* Outer isometric receding frame */}
          <polygon
            points="40,260 220,24 980,24 1160,260"
            stroke="#4f46e5"
            strokeOpacity="0.45"
            strokeWidth="1.4"
            strokeDasharray="6 6"
            className={reducedMotion ? undefined : "cta-dash-line mm-anim-cta"}
          />
          {/* Inner receding plane */}
          <polygon
            points="160,260 300,58 900,58 1040,260"
            stroke="#4338ca"
            strokeOpacity="0.55"
            strokeWidth="1.3"
            strokeDasharray="5 5"
            className={reducedMotion ? undefined : "cta-dash-line mm-anim-cta"}
            style={reducedMotion ? undefined : { animationDirection: "reverse", animationDuration: "3.2s" }}
          />
          {/* Core focal frame */}
          <rect
            x="380"
            y="92"
            width="440"
            height="140"
            stroke="#312e81"
            strokeOpacity="0.32"
            strokeWidth="1.2"
            strokeDasharray="4 6"
          />
          {/* Perspective grid convergence lines */}
          <line x1="220" y1="24" x2="380" y2="92" stroke="#4f46e5" strokeOpacity="0.35" strokeDasharray="4 4" />
          <line x1="980" y1="24" x2="820" y2="92" stroke="#4f46e5" strokeOpacity="0.35" strokeDasharray="4 4" />
          <line x1="600" y1="0" x2="600" y2="280" stroke="#4338ca" strokeOpacity="0.22" strokeDasharray="4 6" />
          <line x1="0" y1="160" x2="1200" y2="160" stroke="#4f46e5" strokeOpacity="0.2" strokeDasharray="4 6" />
        </g>
      </svg>
    </div>
  );
}

export function FooterDottedWordmark({ className }: VisualClassProps = {}) {
  useEnsureBentoKeyframes();
  const reducedMotion = usePrefersReducedMotion();
  const uid = useId().replace(/:/g, "");
  const gradId = `mm-wordmark-fade-${uid}`;
  const maskId = `mm-wordmark-mask-${uid}`;

  return (
    <div
      className={className}
      aria-hidden="true"
      style={{
        width: "100%",
        maxWidth: "100%",
        overflow: "hidden",
        userSelect: "none",
      }}
    >
      <svg
        viewBox="0 0 1200 176"
        width="100%"
        role="presentation"
        style={{ display: "block", width: "100%", height: "auto" }}
      >
        <defs>
          <linearGradient id={gradId} x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0.96" />
            <stop offset="68%" stopColor="#ffffff" stopOpacity="0.58" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0.16" />
          </linearGradient>
          <mask id={maskId}>
            <rect width="1200" height="176" fill={`url(#${gradId})`} />
          </mask>
        </defs>

        <g mask={`url(#${maskId})`}>
          {/* Baseline hairline guide */}
          <line
            x1="28"
            y1="142"
            x2="1172"
            y2="142"
            stroke="#4f46e5"
            strokeOpacity="0.25"
            strokeWidth="1"
            strokeDasharray="2 6"
          />

          {/* Layer 1: Deep cerulean outer wireframe */}
          <text
            x="600"
            y="132"
            textAnchor="middle"
            fill="none"
            stroke="#4f46e5"
            strokeOpacity="0.68"
            strokeWidth="1.45"
            strokeDasharray="1 2.2"
            fontSize="136"
            fontWeight="700"
            letterSpacing="-0.03em"
            fontFamily='var(--font-sans, "Geist", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif)'
          >
            MemoryMesh
          </text>

          {/* Layer 2: Fresh sky shimmer wireframe */}
          <text
            x="601.5"
            y="130.5"
            textAnchor="middle"
            fill="none"
            stroke="#4338ca"
            strokeOpacity="0.82"
            strokeWidth="1.05"
            strokeDasharray="1 2.2"
            fontSize="136"
            fontWeight="700"
            letterSpacing="-0.03em"
            fontFamily='var(--font-sans, "Geist", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif)'
            className={reducedMotion ? undefined : "mm-anim-shimmer"}
            style={reducedMotion ? undefined : { animation: "mmWordmarkShimmer 6s linear infinite" }}
          >
            MemoryMesh
          </text>

          {/* Layer 3: Subtle inner ghost dot-outline */}
          <text
            x="599"
            y="133.5"
            textAnchor="middle"
            fill="none"
            stroke="#4338ca"
            strokeOpacity="0.26"
            strokeWidth="0.7"
            strokeDasharray="1 2.2"
            fontSize="136"
            fontWeight="700"
            letterSpacing="-0.03em"
            fontFamily='var(--font-sans, "Geist", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif)'
          >
            MemoryMesh
          </text>
        </g>
      </svg>
    </div>
  );
}
