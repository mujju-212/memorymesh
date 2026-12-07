import {
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Code2,
  FileCode2,
  FileText,
  FolderTree,
  GitBranch,
  Lightbulb,
  Search,
  ShieldAlert,
} from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../../api/client";
import type { WikiPage } from "../../types/memory";

export interface WikiViewProps {
  project: string | null;
  refreshKey: number;
  onOpenDisputes: () => void;
}

type WikiFilter = "all" | "memory" | "subsystem" | "disputed";

export function WikiView({ project, refreshKey, onOpenDisputes }: WikiViewProps) {
  const [pages, setPages] = useState<WikiPage[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [filterKind, setFilterKind] = useState<WikiFilter>("all");
  const [filesExpanded, setFilesExpanded] = useState(false);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api
      .wiki(project)
      .then((res) => {
        if (!alive) return;
        setPages(res.pages);
        if (res.pages.length > 0 && (!selectedId || !res.pages.some((p) => p.entity_id === selectedId))) {
          setSelectedId(res.pages[0].entity_id);
        }
      })
      .catch(() => {})
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [project, refreshKey]);

  const q = search.trim().toLowerCase();
  const filteredPages = pages.filter((p) => {
    const cat = p.category ?? (p.kind === "subsystem" ? "subsystem" : "memory");
    if (filterKind === "memory" && cat !== "memory") return false;
    if (filterKind === "subsystem" && cat !== "subsystem") return false;
    if (filterKind === "disputed" && p.disputes.length === 0) return false;
    if (q) {
      const hay = `${p.title} ${p.entity_id} ${p.narrative || ""} ${p.summary}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const memoryPages = filteredPages.filter((p) => (p.category ?? (p.kind === "subsystem" ? "subsystem" : "memory")) === "memory");
  const subsystemPages = filteredPages.filter((p) => (p.category ?? (p.kind === "subsystem" ? "subsystem" : "memory")) === "subsystem");
  const activePage = filteredPages.find((p) => p.entity_id === selectedId) ?? filteredPages[0] ?? null;

  if (loading) {
    return (
      <div style={{ padding: "2rem", color: "var(--text-muted)" }} className="mono">
        Synthesizing living knowledge &amp; subsystem wiki…
      </div>
    );
  }

  if (pages.length === 0) {
    return (
      <div style={{ padding: "3rem", maxWidth: 560, margin: "0 auto", textAlign: "center" }}>
        <BookOpen size={36} style={{ color: "var(--cerulean)", marginBottom: 12 }} />
        <h3 style={{ margin: "0 0 8px", color: "var(--deep-space-blue)" }}>No Wiki Pages Yet</h3>
        <p style={{ color: "var(--text-secondary)", margin: 0 }}>
          Ingest a conversation or connect a local repository to automatically generate categorized Memory &amp; Code
          Subsystem Wiki pages.
        </p>
      </div>
    );
  }

  const tocSections: { id: string; label: string }[] = [];
  if (activePage) {
    if (activePage.source_files && activePage.source_files.length > 0) tocSections.push({ id: "wiki-files", label: "Relevant Source Files" });
    if (activePage.narrative || activePage.agent_article) tocSections.push({ id: "wiki-overview", label: "Overview" });
    if (activePage.disputes.length > 0) tocSections.push({ id: "wiki-disputes", label: "Open Conflicts" });
    if (activePage.key_symbols && activePage.key_symbols.length > 0) tocSections.push({ id: "wiki-symbols", label: "Key Symbols" });
    if (activePage.wiring && (activePage.wiring.imports.length > 0 || activePage.wiring.imported_by.length > 0)) {
      tocSections.push({ id: "wiki-wiring", label: "How It Is Wired In" });
    }
    if (activePage.active_facts.length > 0) tocSections.push({ id: "wiki-beliefs", label: "Verified Beliefs" });
    if (activePage.decisions.length > 0 || activePage.proposals.length > 0) tocSections.push({ id: "wiki-decisions", label: "Decisions & Proposals" });
    if (activePage.historical_facts.length > 0) tocSections.push({ id: "wiki-history", label: "Historical Beliefs" });
    if (activePage.readme_excerpt) tocSections.push({ id: "wiki-readme", label: "Linked README" });
  }

  const renderPageItem = (p: WikiPage) => {
    const isSel = activePage?.entity_id === p.entity_id;
    const isSub = p.kind === "subsystem";
    return (
      <button
        key={p.entity_id}
        type="button"
        onClick={() => {
          setSelectedId(p.entity_id);
          setFilesExpanded(false);
        }}
        style={{
          width: "100%",
          textAlign: "left",
          padding: "8px 10px",
          borderRadius: "var(--radius-md)",
          border: isSel ? "1px solid var(--fresh-sky)" : "1px solid transparent",
          background: isSel ? "var(--bg-tint-sky)" : "transparent",
          cursor: "pointer",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 6 }}>
          <span
            className={isSub ? "mono" : undefined}
            style={{
              fontWeight: 600,
              color: "var(--deep-space-blue)",
              fontSize: isSub ? 12 : 13,
              overflow: "hidden",
              textOverflow: "ellipsis",
              whiteSpace: "nowrap",
            }}
          >
            {p.title}
          </span>
          {p.disputes.length > 0 ? (
            <span className="mono" style={{ fontSize: 10, padding: "1px 5px", borderRadius: 4, background: "var(--st-disputed-bg)", color: "var(--st-disputed-fg)" }}>
              {p.disputes.length}!
            </span>
          ) : isSub && p.source_files ? (
            <span className="mono" style={{ fontSize: 10, color: "var(--text-muted)" }}>
              {p.source_files.length}
            </span>
          ) : null}
        </div>
        <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 2 }}>
          {isSub
            ? `${p.source_files?.length ?? 0} files · ${p.key_symbols?.length ?? 0}+ syms`
            : `${p.active_facts.length} active · ${p.disputes.length} disputes · ${p.historical_facts.length} past`}
        </div>
      </button>
    );
  };

  return (
    <div style={{ display: "grid", gridTemplateColumns: "270px 1fr 195px", height: "100%", overflow: "hidden" }}>
      {/* Left Categorized Wiki Tree */}
      <aside
        style={{
          borderRight: "1px solid var(--border-solid)",
          background: "var(--white)",
          overflowY: "auto",
          padding: "14px 12px",
          display: "flex",
          flexDirection: "column",
          gap: 10,
        }}
      >
        <div style={{ position: "relative" }}>
          <Search size={13} style={{ position: "absolute", left: 10, top: "50%", transform: "translateY(-50%)", color: "var(--text-muted)" }} />
          <input
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search wiki pages…"
            aria-label="Filter wiki pages"
            style={{
              width: "100%",
              padding: "7px 10px 7px 28px",
              fontSize: 12,
              border: "1px solid var(--border-solid)",
              borderRadius: 6,
              background: "var(--bg-canvas)",
            }}
          />
        </div>

        <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }} role="group" aria-label="Wiki category filter">
          {(
            [
              { id: "all", label: `All (${pages.length})` },
              { id: "memory", label: "Memory" },
              { id: "subsystem", label: "Subsystems" },
              { id: "disputed", label: "Disputed" },
            ] as { id: WikiFilter; label: string }[]
          ).map((f) => {
            const on = filterKind === f.id;
            return (
              <button
                key={f.id}
                type="button"
                onClick={() => setFilterKind(f.id)}
                className="mono"
                style={{
                  fontSize: 10.5,
                  padding: "3px 7px",
                  borderRadius: 4,
                  border: on ? "1px solid #00a8e8" : "1px solid var(--border-solid)",
                  background: on ? "var(--bg-tint-sky)" : "var(--white)",
                  color: on ? "var(--deep-space-blue)" : "var(--text-secondary)",
                  fontWeight: on ? 700 : 500,
                  cursor: "pointer",
                }}
              >
                {f.label}
              </button>
            );
          })}
        </div>

        {memoryPages.length > 0 && (
          <div>
            <div className="mono" style={{ fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.08em", color: "var(--cerulean)", padding: "4px 4px 6px", fontWeight: 700 }}>
              Memory &amp; Entities ({memoryPages.length})
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>{memoryPages.map(renderPageItem)}</div>
          </div>
        )}

        {subsystemPages.length > 0 && (
          <div>
            <div className="mono" style={{ fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.08em", color: "var(--deep-space-blue)", padding: "8px 4px 6px", fontWeight: 700 }}>
              Subsystems ({subsystemPages.length})
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 3 }}>{subsystemPages.map(renderPageItem)}</div>
          </div>
        )}
      </aside>

      {/* Center Article Pane */}
      <main style={{ overflowY: "auto", padding: "24px 32px 96px", background: "var(--bg-canvas)" }}>
        {activePage && (
          <div style={{ maxWidth: 820 }}>
            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 16 }}>
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                  <span className="mono" style={{ fontSize: 11, padding: "2px 8px", borderRadius: 4, background: "var(--bg-tint-cerulean)", color: "var(--deep-space-blue)", textTransform: "uppercase" }}>
                    {activePage.kind}
                  </span>
                  <span className="mono" style={{ fontSize: 10.5, padding: "2px 8px", borderRadius: 4, background: "var(--bg-tint-sky)", color: "var(--cerulean)" }}>
                    AUTO-SYNCED WITH MEMORY
                  </span>
                </div>
                <h2 style={{ margin: "8px 0 4px", fontSize: 25, color: "var(--ink-black)" }}>{activePage.title}</h2>
                <div className="mono" style={{ fontSize: 12, color: "var(--text-muted)" }}>
                  {activePage.summary}
                </div>
              </div>
              {activePage.disputes.length > 0 && (
                <button
                  type="button"
                  onClick={onOpenDisputes}
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    padding: "8px 14px",
                    borderRadius: "var(--radius-md)",
                    border: "1px solid #d97706",
                    background: "var(--st-disputed-bg)",
                    color: "var(--st-disputed-fg)",
                    fontWeight: 600,
                    cursor: "pointer",
                  }}
                >
                  <AlertTriangle size={14} />
                  Resolve {activePage.disputes.length} Dispute{activePage.disputes.length > 1 ? "s" : ""}
                </button>
              )}
            </div>

            {/* Collapsible Relevant Source Files (Graphify-style) */}
            {activePage.source_files && activePage.source_files.length > 0 && (
              <section id="wiki-files" className="bracket-card" style={{ marginBottom: 18, overflow: "hidden" }}>
                <button
                  type="button"
                  onClick={() => setFilesExpanded((v) => !v)}
                  style={{
                    width: "100%",
                    padding: "12px 16px",
                    background: "var(--white)",
                    border: "none",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    cursor: "pointer",
                    fontWeight: 600,
                    color: "var(--deep-space-blue)",
                    fontSize: 13,
                  }}
                >
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                    {filesExpanded ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
                    <FileCode2 size={15} style={{ color: "var(--cerulean)" }} />
                    Relevant source files
                  </span>
                  <span className="mono" style={{ fontSize: 11.5, color: "var(--text-muted)" }}>
                    {activePage.source_files.length} files
                  </span>
                </button>
                {filesExpanded && (
                  <div style={{ padding: "8px 16px 14px", borderTop: "1px solid var(--border-solid)", display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 6 }}>
                    {activePage.source_files.map((sf) => (
                      <div key={sf.path} className="mono" style={{ fontSize: 11.5, padding: "5px 8px", borderRadius: 4, background: "var(--bg-subtle)", color: "var(--deep-space-blue)", display: "flex", justifyContent: "space-between", gap: 6 }}>
                        <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }} title={sf.path}>{sf.name}</span>
                        <span style={{ color: "var(--text-muted)", flexShrink: 0 }}>{sf.symbols ?? 0} syms</span>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}

            {/* Living Narrative Overview */}
            {(activePage.narrative || activePage.agent_article) && (
              <section
                id="wiki-overview"
                className="bracket-card"
                style={{
                  padding: 18,
                  marginBottom: 18,
                  borderColor: "rgba(0, 168, 232, 0.45)",
                  background: "linear-gradient(180deg, rgba(0, 168, 232, 0.04), #ffffff)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 8 }}>
                  <FileText size={16} style={{ color: "var(--cerulean)" }} /> Living Narrative Overview
                </div>
                {activePage.agent_article && (
                  <p style={{ margin: "0 0 10px", fontSize: 14, lineHeight: 1.65, color: "var(--ink-black)" }}>
                    {activePage.agent_article}
                  </p>
                )}
                {activePage.narrative && (
                  <p style={{ margin: 0, fontSize: 13.5, lineHeight: 1.65, color: "var(--text-secondary)" }}>
                    {activePage.narrative}
                  </p>
                )}
              </section>
            )}

            {/* Subsystem Key Symbols */}
            {activePage.key_symbols && activePage.key_symbols.length > 0 && (
              <section id="wiki-symbols" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                  <Code2 size={16} style={{ color: "var(--cerulean)" }} /> Key Symbols ({activePage.key_symbols.length})
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: 8 }}>
                  {activePage.key_symbols.map((sym, idx) => (
                    <div key={`${sym.path}:${sym.name}:${idx}`} style={{ padding: "8px 10px", borderRadius: 6, border: "1px solid var(--border-solid)", background: "var(--bg-canvas)" }}>
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                        <span className="mono" style={{ fontWeight: 700, fontSize: 12, color: "var(--ink-black)", overflow: "hidden", textOverflow: "ellipsis" }}>{sym.name}</span>
                        <span className="mono" style={{ fontSize: 10, padding: "1px 5px", borderRadius: 3, background: "var(--bg-tint-sky)", color: "var(--deep-space-blue)" }}>{sym.kind}</span>
                      </div>
                      <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 3, overflow: "hidden", textOverflow: "ellipsis" }}>{sym.path}</div>
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* Subsystem Wiring */}
            {activePage.wiring && (activePage.wiring.imports.length > 0 || activePage.wiring.imported_by.length > 0) && (
              <section id="wiki-wiring" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                  <FolderTree size={16} style={{ color: "var(--fresh-sky)" }} /> How It Is Wired In
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>
                  <div>
                    <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", marginBottom: 6 }}>DEPENDS ON (IMPORTS)</div>
                    {activePage.wiring.imports.length === 0 ? (
                      <div style={{ fontSize: 12, color: "var(--text-muted)" }}>None</div>
                    ) : (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {activePage.wiring.imports.map((imp) => (
                          <span key={imp} className="mono" style={{ fontSize: 11.5, padding: "3px 8px", borderRadius: 4, background: "var(--bg-subtle)", color: "var(--deep-space-blue)" }}>{imp}/</span>
                        ))}
                      </div>
                    )}
                  </div>
                  <div>
                    <div className="mono" style={{ fontSize: 11, color: "var(--text-muted)", marginBottom: 6 }}>USED BY (IMPORTERS)</div>
                    {activePage.wiring.imported_by.length === 0 ? (
                      <div style={{ fontSize: 12, color: "var(--text-muted)" }}>None</div>
                    ) : (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {activePage.wiring.imported_by.map((imp) => (
                          <span key={imp} className="mono" style={{ fontSize: 11.5, padding: "3px 8px", borderRadius: 4, background: "var(--bg-tint-sky)", color: "var(--deep-space-blue)" }}>{imp}/</span>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </section>
            )}

            {activePage.disputes.length > 0 && (
              <section id="wiki-disputes" className="bracket-card" style={{ padding: 16, marginBottom: 18, borderColor: "#d97706", background: "#fffbeb" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "#92400e", marginBottom: 10 }}>
                  <AlertTriangle size={16} /> Open Conflicting Claims
                </div>
                {activePage.disputes.map((d) => (
                  <div key={d.fact_id} style={{ padding: "8px 0", borderTop: "1px solid rgba(217,119,6,0.2)" }}>
                    <div className="mono" style={{ fontSize: 13 }}>
                      <strong>{d.predicate}</strong> = <code>{d.value}</code>
                    </div>
                    {d.quote && <div style={{ fontSize: 12, color: "var(--text-secondary)", marginTop: 4 }}>“{d.quote}”</div>}
                  </div>
                ))}
              </section>
            )}

            {activePage.cascade_warnings.length > 0 && (
              <section className="bracket-card" style={{ padding: 16, marginBottom: 18, borderColor: "#b91c1c", background: "#fef2f2" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "#991b1b", marginBottom: 8 }}>
                  <ShieldAlert size={16} /> Dependency Cascade Invalidations ({activePage.cascade_warnings.length})
                </div>
                {activePage.cascade_warnings.map((c) => (
                  <div key={c.fact_id} className="mono" style={{ fontSize: 12.5, color: "#7f1d1d", padding: "4px 0" }}>
                    {c.predicate} = <strong>{c.value}</strong> — invalidated after premise change
                  </div>
                ))}
              </section>
            )}

            {activePage.active_facts.length > 0 && (
              <section id="wiki-beliefs" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                  <CheckCircle2 size={16} style={{ color: "var(--cerulean)" }} /> Current Verified Beliefs ({activePage.active_facts.length})
                </div>
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                  <thead>
                    <tr style={{ textAlign: "left", borderBottom: "1px solid var(--border-solid)", color: "var(--text-muted)" }}>
                      <th style={{ padding: "6px 8px" }}>Attribute</th>
                      <th style={{ padding: "6px 8px" }}>Value</th>
                      <th style={{ padding: "6px 8px" }}>Scope</th>
                      <th style={{ padding: "6px 8px" }}>Confidence</th>
                    </tr>
                  </thead>
                  <tbody>
                    {activePage.active_facts.map((f) => (
                      <tr key={f.fact_id} style={{ borderBottom: "1px solid var(--border-solid)" }}>
                        <td className="mono" style={{ padding: "8px", fontWeight: 600 }}>{f.predicate}</td>
                        <td style={{ padding: "8px" }}>{f.value}</td>
                        <td className="mono" style={{ padding: "8px", fontSize: 11, color: "var(--text-muted)" }}>
                          {f.context && Object.keys(f.context).length > 0 ? JSON.stringify(f.context) : "global"}
                        </td>
                        <td className="mono" style={{ padding: "8px", fontSize: 12 }}>
                          {f.confidence != null ? `${Math.round(f.confidence * 100)}%` : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </section>
            )}

            {(activePage.decisions.length > 0 || activePage.proposals.length > 0) && (
              <section id="wiki-decisions" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                  <Lightbulb size={16} style={{ color: "var(--fresh-sky)" }} /> Decisions &amp; Proposals
                </div>
                {[...activePage.decisions, ...activePage.proposals].map((d) => (
                  <div key={d.fact_id} style={{ padding: "8px 0", borderBottom: "1px solid var(--border-solid)" }}>
                    <span className="mono" style={{ fontSize: 11, padding: "2px 6px", borderRadius: 4, background: d.predicate === "decision" ? "var(--bg-tint-sky-strong)" : "var(--bg-subtle)", color: "var(--deep-space-blue)", marginRight: 8 }}>
                      {d.predicate}
                    </span>
                    <span>{d.value}</span>
                  </div>
                ))}
              </section>
            )}

            {activePage.historical_facts.length > 0 && (
              <section id="wiki-history" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                  <Clock size={16} style={{ color: "var(--text-muted)" }} /> Historical / Superseded Beliefs ({activePage.historical_facts.length})
                </div>
                {activePage.historical_facts.map((h) => (
                  <div key={h.fact_id} style={{ padding: "8px 0", borderBottom: "1px solid var(--border-solid)", color: "var(--text-secondary)" }}>
                    <span className="mono" style={{ fontWeight: 600 }}>{h.predicate}</span> = <code>{h.value}</code>
                    <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)", marginLeft: 10 }}>
                      {(h.valid_from || "").slice(0, 10)} → {(h.valid_to || "superseded").slice(0, 10)}
                    </span>
                  </div>
                ))}
              </section>
            )}

            {activePage.readme_excerpt && (
              <section id="wiki-readme" className="bracket-card" style={{ padding: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 600, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  <GitBranch size={16} /> Linked Repository README
                </div>
                <pre className="mono" style={{ whiteSpace: "pre-wrap", fontSize: 12, color: "var(--text-secondary)", background: "var(--bg-subtle)", padding: 12, borderRadius: 6, margin: 0 }}>
                  {activePage.readme_excerpt}
                </pre>
              </section>
            )}
          </div>
        )}
      </main>

      {/* Right "On This Page" TOC */}
      <aside
        style={{
          borderLeft: "1px solid var(--border-solid)",
          background: "var(--white)",
          padding: "18px 14px",
          overflowY: "auto",
        }}
      >
        <div className="mono" style={{ fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.08em", color: "var(--text-muted)", marginBottom: 10 }}>
          On this page
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          {tocSections.map((s) => (
            <a
              key={s.id}
              href={`#${s.id}`}
              style={{
                fontSize: 12,
                color: "var(--text-secondary)",
                textDecoration: "none",
                padding: "3px 6px",
                borderLeft: "2px solid var(--border-solid)",
              }}
            >
              {s.label}
            </a>
          ))}
        </div>
      </aside>
    </div>
  );
}
