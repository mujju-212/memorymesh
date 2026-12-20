import { Check, Copy, Minus } from "lucide-react";
import { useState } from "react";
import {
  COMPARISON_ROWS,
  EVAL_SUITES,
  MAJOR_PROJECT_METRICS,
  type RichSegment,
} from "../../data/benchmarks";

type MobileCompetitorTab = "graphify" | "rag";

const INSTALL_CMD = "pip install git+https://github.com/mujju-212/memorymesh.git && memorymesh";

export function RichText({ segments }: { segments: RichSegment[] }) {
  return (
    <>
      {segments.map((seg, i) =>
        typeof seg === "string" ? <span key={i}>{seg}</span> : <code key={i}>{seg.code}</code>
      )}
    </>
  );
}

export function BenchmarkComparison() {
  const [mobileTab, setMobileTab] = useState<MobileCompetitorTab>("graphify");
  const [copiedCli, setCopiedCli] = useState(false);

  const copyInstallCmd = () => {
    navigator.clipboard?.writeText(INSTALL_CMD).catch(() => {});
    setCopiedCli(true);
    window.setTimeout(() => setCopiedCli(false), 1800);
  };

  return (
    <section id="benchmarks" className="mm-cmp-section" aria-labelledby="benchmarks-heading">
      <div className="mm-container">
        <div className="mm-section-head">
          <div>
            <span className="mm-eyebrow">[empirical benchmarks · nexlab 953 files &amp; 64/320 evals]</span>
            <h2 id="benchmarks-heading" className="mm-section-title">
              Measured Head-to-Head on a Real 953-File Monorepo
            </h2>
            <p className="mm-section-sub">
              Every timing and extraction count below was measured directly against{" "}
              <code>D:\AVTIVE PROJ\Major project</code> (NexLab — 953 files, 313,450 words) alongside
              MemoryMesh’s 64-case held-out and 320-case conflict evaluation suites.
            </p>
          </div>
        </div>

        {/* Mobile competitor switcher (< 768px) */}
        <div className="cmp-tabs" role="tablist" aria-label="Select competitor comparison column">
          <button
            type="button"
            role="tab"
            aria-selected={mobileTab === "graphify"}
            className="cmp-tab-btn"
            onClick={() => setMobileTab("graphify")}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
                e.preventDefault();
                setMobileTab("rag");
              }
            }}
          >
            vs Graphify v0.9.127
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mobileTab === "rag"}
            className="cmp-tab-btn"
            onClick={() => setMobileTab("rag")}
            onKeyDown={(e) => {
              if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
                e.preventDefault();
                setMobileTab("graphify");
              }
            }}
          >
            vs RAG / GraphRAG
          </button>
        </div>

        {/* Side-by-side matrix with #00a8e8 corner-bracketed MemoryMesh column */}
        <div className="mm-cmp-table-wrap">
          <table className="mm-cmp-table">
            <thead>
              <tr>
                <th scope="col">Capability / Benchmark</th>
                <th scope="col" className="cmp-highlight">
                  MemoryMesh (Phases 0–5)
                </th>
                <th
                  scope="col"
                  className={mobileTab === "rag" ? "cmp-col-hide-mobile" : undefined}
                >
                  Graphify v0.9.127
                </th>
                <th
                  scope="col"
                  className={mobileTab === "graphify" ? "cmp-col-hide-mobile" : undefined}
                >
                  RAG / GraphRAG Baselines
                </th>
              </tr>
            </thead>
            <tbody>
              {COMPARISON_ROWS.map((row) => (
                <tr key={row.id}>
                  <td>
                    <div style={{ display: "flex", flexDirection: "column", gap: 6, minWidth: 0, maxWidth: "100%" }}>
                      <span>
                        <RichText segments={row.dimension} />
                      </span>
                      <span
                        className={`pill-badge ${
                          row.advantage === "MemoryMesh" ? "pill-ACTIVE" : "pill-neutral"
                        }`}
                        style={{ alignSelf: "flex-start" }}
                      >
                        {row.advantage === "MemoryMesh" ? <Check size={11} /> : <Minus size={11} />}
                        {row.advantage === "MemoryMesh" ? "MemoryMesh leads" : "Graphify leads"}
                      </span>
                    </div>
                  </td>
                  <td className="cmp-highlight">
                    <RichText segments={row.memorymesh} />
                  </td>
                  <td
                    className={mobileTab === "rag" ? "cmp-col-hide-mobile" : undefined}
                    style={{ color: "var(--text-secondary)" }}
                  >
                    <RichText segments={row.graphify} />
                  </td>
                  <td
                    className={mobileTab === "graphify" ? "cmp-col-hide-mobile" : undefined}
                    style={{ color: "var(--text-secondary)" }}
                  >
                    <RichText segments={row.rag} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mm-cmp-footnote mono">
          Benchmarks from MemoryMesh&apos;s open reproducible eval suite &amp; QuickCart repo — full logs in Architecture &amp; eval docs.
        </p>

        {/* Empirical Telemetry Bar Grid */}
        <div className="mm-bench-bars" aria-label="NexLab quantitative telemetry bars">
          {MAJOR_PROJECT_METRICS.map((metric) => (
            <article key={metric.id} className="mm-bench-card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 8 }}>
                <div style={{ minWidth: 0 }}>
                  <h3 style={{ margin: 0, fontSize: 15, fontWeight: 600, color: "var(--ink-black)" }}>
                    {metric.label}
                  </h3>
                  <p style={{ margin: "4px 0 0", fontSize: 12, lineHeight: 1.45, color: "var(--text-muted)" }}>
                    <RichText segments={metric.sublabel} />
                  </p>
                </div>
                <span
                  className={`pill-badge ${metric.winner === "memorymesh" ? "pill-ACTIVE" : "pill-neutral"}`}
                >
                  {metric.deltaBadge}
                </span>
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 8, marginTop: 4 }}>
                <div className="mm-bar-row">
                  <span className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", fontWeight: 600 }}>
                    MemoryMesh
                  </span>
                  <div className="mm-bar-track">
                    <div
                      className="mm-bar-fill mm-bar-fill-mm"
                      style={{ width: `${Math.max(4, metric.mmPct)}%` }}
                    />
                  </div>
                  <span className="mono" style={{ fontSize: 11, fontWeight: 600, color: "var(--ink-black)", textAlign: "right" }}>
                    {metric.mmLabel}
                  </span>
                </div>

                <div className="mm-bar-row">
                  <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                    Graphify
                  </span>
                  <div className="mm-bar-track">
                    <div
                      className="mm-bar-fill mm-bar-fill-other"
                      style={{ width: `${Math.max(4, metric.otherPct)}%` }}
                    />
                  </div>
                  <span className="mono" style={{ fontSize: 11, color: "var(--text-secondary)", textAlign: "right" }}>
                    {metric.otherLabel}
                  </span>
                </div>
              </div>

              <p style={{ margin: "2px 0 0", fontSize: 12, lineHeight: 1.5, color: "var(--text-secondary)" }}>
                <RichText segments={metric.note} />
              </p>
            </article>
          ))}
        </div>

        {/* Eval Correctness & 5k-File Latency Summary */}
        <div className="mm-verdict-banner" role="region" aria-label="Evaluation suites and benchmark verdict">
          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px 18px", marginBottom: 10, paddingBottom: 10, borderBottom: "1px dashed var(--border-dotted)" }}>
            {EVAL_SUITES.map((suite, idx) => (
              <div
                key={suite.name}
                style={{
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  fontSize: 12,
                  fontFamily: "var(--font-mono)",
                  color: idx === 0 ? "var(--deep-space-blue)" : "var(--text-secondary)",
                  fontWeight: idx === 0 ? 700 : 500,
                }}
              >
                <span>{suite.name}:</span>
                <span>{suite.heldOut.toFixed(1)}%</span>
                <span className={`pill-badge ${suite.staleLeak === 0 ? "pill-ACTIVE" : "pill-QUARANTINED"}`}>
                  {suite.staleLeak.toFixed(1)}% stale
                </span>
              </div>
            ))}
          </div>
          <div>
            <strong style={{ color: "var(--deep-space-blue)" }}>Empirical Verdict:</strong>{" "}
            MemoryMesh delivers <code>8.0x</code> faster cold init + backend Python AST (
            <code>13.10 s</code> vs <code>105.14 s</code>), <code>10.7x</code> faster incremental no-op
            updates (<code>2.25 s</code> vs <code>24.01 s</code>), <code>60</code> verified config/env
            facts at <code>0</code> LLM tokens, zero-cut <code>232</code>-token context packing,{" "}
            deterministic conflict policy &amp; bi-temporal replay verified across{" "}
            <code>413</code> automated tests and multi-repo stress runs (<code>&lt; 500 ms</code> offline Q&amp;A). Graphify leads on polyglot
            TSX/TS frontend AST (<code>2,633</code> TSX/TS nodes on NexLab) and LLM-assisted
            doc/PDF/video extraction.
          </div>
        </div>

        {/* Copyable CLI install strip */}
        <div className="mm-cli-strip">
          <div className="mm-cli-code">
            <span className="mm-cli-prompt" aria-hidden="true">$</span>
            <span>{INSTALL_CMD}</span>
          </div>
          <button type="button" className="mm-copy-btn mono" onClick={copyInstallCmd}>
            {copiedCli ? <Check size={12} /> : <Copy size={12} />}
            {copiedCli ? "Copied" : "Copy"}
          </button>
        </div>
      </div>
    </section>
  );
}
