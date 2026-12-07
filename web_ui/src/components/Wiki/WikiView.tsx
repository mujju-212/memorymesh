import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Boxes,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Code2,
  FileCode2,
  FileText,
  FlaskConical,
  FolderTree,
  GitBranch,
  Lightbulb,
  Maximize2,
  MessageSquare,
  Minimize2,
  Network,
  Search,
  Settings2,
  ShieldAlert,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../../api/client";
import type { WikiFactEntry, WikiPage, WikiResponse } from "../../types/memory";
import { WikiDiagramSvg } from "./WikiDiagramSvg";

export interface WikiViewProps {
  project: string | null;
  refreshKey: number;
  onOpenDisputes: () => void;
  onSelectProject?: (projectId: string | null) => void;
  onShowInGraph?: (nodeId: string) => void;
  onAskWiki?: (query: string) => void;
}

type WikiFilter = "all" | "overview" | "subsystem" | "memory" | "disputed";

function cleanPred(raw: string | undefined | null): string {
  return String(raw || "").replace(/^unmapped:/i, "").replace(/_/g, " ");
}

function formatScope(ctx?: Record<string, string>): string {
  if (!ctx || Object.keys(ctx).length === 0) return "global";
  return Object.entries(ctx)
    .map(([k, v]) => `${k}=${v}`)
    .join(", ");
}

function shortDate(iso?: string | null): string {
  if (!iso) return "";
  return iso.slice(0, 10);
}

function ConfidenceBadge({ label, confidence }: { label?: string; confidence?: number }) {
  const lbl = label || (typeof confidence === "number" && confidence >= 0.85 ? "Verified" : "Inferred");
  const styles: Record<string, { bg: string; fg: string; border: string }> = {
    Verified: { bg: "#ecfdf5", fg: "#065f46", border: "#a7f3d0" },
    Inferred: { bg: "var(--bg-tint-sky)", fg: "var(--deep-space-blue)", border: "#bae6fd" },
    "Needs review": { bg: "#fffbeb", fg: "#92400e", border: "#fde68a" },
    Disputed: { bg: "#fef2f2", fg: "#991b1b", border: "#fecaca" },
  };
  const st = styles[lbl] || styles.Inferred;
  const pct = typeof confidence === "number" ? `${Math.round(confidence * 100)}%` : "";
  return (
    <span
      className="mono"
      title={pct ? `Confidence ${pct}` : lbl}
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 4,
        fontSize: 10.5,
        fontWeight: 600,
        padding: "2px 7px",
        borderRadius: 999,
        background: st.bg,
        color: st.fg,
        border: `1px solid ${st.border}`,
        whiteSpace: "nowrap",
      }}
    >
      {lbl}
      {pct && <span style={{ opacity: 0.72 }}>{pct}</span>}
    </span>
  );
}

function pageTypeTag(page: WikiPage): { label: string; bg: string; fg: string } {
  if (page.disputes.length > 0) return { label: "Disputed", bg: "#fef3c7", fg: "#92400e" };
  if (page.category === "overview") return { label: "Overview", bg: "var(--deep-space-blue)", fg: "#ffffff" };
  if (page.category === "subsystem") return { label: "Subsystem", bg: "#e0f2fe", fg: "#0369a1" };
  if (page.kind === "project") return { label: "Project", bg: "var(--bg-subtle)", fg: "var(--deep-space-blue)" };
  return { label: "Memory", bg: "#f1f5f9", fg: "#475569" };
}

function renderReadmeExcerpt(raw: string) {
  const sanitized = raw
    .replace(/<!--[\s\S]*?-->/g, "")
    .replace(/<\/?[a-zA-Z][a-zA-Z0-9:-]*(?:\s+[^>]*)?>/g, "")
    .replace(/\[!\[[^\]]*\]\([^)]*\)\]\([^)]*\)/g, "")
    .replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1");

  const blocks = sanitized
    .split(/\n{2,}/)
    .map((b) => b.trim())
    .filter(Boolean);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10, fontSize: 13, color: "var(--text-secondary)", lineHeight: 1.6 }}>
      {blocks.map((block, idx) => {
        if (block.startsWith("```")) {
          const codeBody = block.replace(/^```[^\n]*\n?/, "").replace(/\n?```$/, "");
          return (
            <pre
              key={idx}
              className="mono"
              style={{
                margin: 0,
                padding: 10,
                borderRadius: 6,
                background: "var(--bg-subtle)",
                fontSize: 11.5,
                overflowX: "auto",
                whiteSpace: "pre-wrap",
                overflowWrap: "anywhere",
              }}
            >
              {codeBody}
            </pre>
          );
        }
        const headingMatch = block.match(/^(#{1,6})\s+(.+)$/);
        if (headingMatch) {
          const level = headingMatch[1].length;
          return (
            <div
              key={idx}
              style={{
                fontWeight: 700,
                fontSize: level === 1 ? 16 : level === 2 ? 14.5 : 13.5,
                color: "var(--deep-space-blue)",
                marginTop: idx > 0 ? 4 : 0,
              }}
            >
              {headingMatch[2]}
            </div>
          );
        }
        const lines = block.split("\n").map((l) => l.trim()).filter(Boolean);
        if (lines.every((l) => /^[-*]\s+/.test(l))) {
          return (
            <ul key={idx} style={{ margin: 0, paddingLeft: 18 }}>
              {lines.map((l, j) => (
                <li key={j}>{l.replace(/^[-*]\s+/, "")}</li>
              ))}
            </ul>
          );
        }
        return (
          <p key={idx} style={{ margin: 0, whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
            {block}
          </p>
        );
      })}
    </div>
  );
}

function FactsTable({ facts, showEntity }: { facts: WikiFactEntry[]; showEntity?: boolean }) {
  return (
    <div style={{ overflowX: "auto" }}>
      <table style={{ width: "100%", minWidth: 500, borderCollapse: "collapse", fontSize: 12.5, tableLayout: "fixed" }}>
      <thead>
        <tr style={{ borderBottom: "1px solid var(--border-solid)", textAlign: "left", color: "var(--text-muted)", fontSize: 11 }}>
          <th style={{ padding: "7px 8px", width: showEntity ? "22%" : "24%" }}>Predicate</th>
          <th style={{ padding: "7px 8px", width: showEntity ? "34%" : "38%" }}>Value</th>
          <th style={{ padding: "7px 8px", width: "18%" }}>Scope</th>
          <th style={{ padding: "7px 8px", width: "20%" }}>Confidence</th>
        </tr>
      </thead>
      <tbody>
        {facts.map((f, i) => (
          <tr key={`${f.fact_id}:${i}`} style={{ borderBottom: "1px solid var(--bg-subtle)", verticalAlign: "top" }}>
            <td className="mono" style={{ padding: "8px 8px", fontWeight: 600, color: "var(--deep-space-blue)", overflowWrap: "anywhere" }}>
              {cleanPred(f.predicate)}
              {showEntity && f.entity_title && (
                <div style={{ fontSize: 10.5, fontWeight: 400, color: "var(--text-muted)", marginTop: 2 }}>{f.entity_title}</div>
              )}
            </td>
            <td style={{ padding: "8px 8px", color: "var(--ink-black)", overflowWrap: "anywhere" }}>
              <div style={{ fontWeight: 500 }}>{f.value}</div>
              {f.quote && (
                <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3, fontStyle: "italic", overflowWrap: "anywhere" }}>
                  “{f.quote.slice(0, 140)}
                  {f.quote.length > 140 ? "..." : ""}”
                </div>
              )}
            </td>
            <td className="mono" style={{ padding: "8px 8px", fontSize: 11, color: "var(--text-secondary)", overflowWrap: "anywhere" }}>
              {formatScope(f.context)}
            </td>
            <td style={{ padding: "8px 8px" }}>
              <ConfidenceBadge label={f.confidence_label} confidence={f.confidence} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    </div>
  );
}

export function WikiView({
  project,
  refreshKey,
  onOpenDisputes,
  onSelectProject,
  onShowInGraph,
  onAskWiki,
}: WikiViewProps) {
  const [wikiProject, setWikiProject] = useState<string | null>(project);
  const [data, setData] = useState<WikiResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<WikiFilter>("all");
  const [showHistorical, setShowHistorical] = useState(false);
  const [showAllSymbols, setShowAllSymbols] = useState(false);
  const [showAllFiles, setShowAllFiles] = useState(false);
  const [showAllConfigs, setShowAllConfigs] = useState(false);
  const [readingMode, setReadingMode] = useState(false);
  const [activeSection, setActiveSection] = useState("wiki-overview");
  const [openGroups, setOpenGroups] = useState({ overview: true, subsystem: true, memory: true });
  const mainRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setWikiProject(project);
  }, [project]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api
      .wiki(wikiProject)
      .then((res) => {
        if (!alive) return;
        setData(res);
        setSelectedId((prev) => {
          if (prev && res.pages.some((p) => p.entity_id === prev)) return prev;
          return res.pages[0]?.entity_id ?? null;
        });
      })
      .catch(() => {})
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [wikiProject, refreshKey]);

  const allPages = useMemo(() => data?.pages ?? [], [data]);
  const counts = useMemo(
    () => ({
      all: allPages.length,
      overview: allPages.filter((p) => p.category === "overview").length,
      subsystem: allPages.filter((p) => p.category === "subsystem").length,
      memory: allPages.filter((p) => p.category !== "overview" && p.category !== "subsystem").length,
      disputed: allPages.filter((p) => p.disputes.length > 0).length,
    }),
    [allPages],
  );

  const filteredPages = useMemo(() => {
    const q = search.trim().toLowerCase();
    return allPages.filter((p) => {
      if (filter === "overview" && p.category !== "overview") return false;
      if (filter === "subsystem" && p.category !== "subsystem") return false;
      if (filter === "memory" && (p.category === "overview" || p.category === "subsystem")) return false;
      if (filter === "disputed" && p.disputes.length === 0) return false;
      if (!q) return true;
      const inTitle = p.title.toLowerCase().includes(q) || p.entity_id.toLowerCase().includes(q);
      const inFacts = p.active_facts.some((f) => cleanPred(f.predicate).toLowerCase().includes(q) || f.value.toLowerCase().includes(q));
      const inFiles = (p.source_files || []).some((sf) => sf.path.toLowerCase().includes(q));
      const inSyms = (p.key_symbols || []).some((ks) => ks.name.toLowerCase().includes(q));
      return inTitle || inFacts || inFiles || inSyms;
    });
  }, [allPages, search, filter]);

  const grouped = useMemo(
    () => ({
      overview: filteredPages.filter((p) => p.category === "overview"),
      subsystem: filteredPages.filter((p) => p.category === "subsystem"),
      memory: filteredPages.filter((p) => p.category !== "overview" && p.category !== "subsystem"),
    }),
    [filteredPages],
  );

  const orderedVisible = useMemo(() => [...grouped.overview, ...grouped.subsystem, ...grouped.memory], [grouped]);

  const activePage: WikiPage | null = useMemo(() => {
    if (orderedVisible.length === 0) return allPages[0] ?? null;
    return orderedVisible.find((p) => p.entity_id === selectedId) ?? orderedVisible[0] ?? allPages[0] ?? null;
  }, [orderedVisible, allPages, selectedId]);

  const activeIdx = activePage ? orderedVisible.findIndex((p) => p.entity_id === activePage.entity_id) : -1;
  const prevPage = activeIdx > 0 ? orderedVisible[activeIdx - 1] : null;
  const nextPage = activeIdx >= 0 && activeIdx < orderedVisible.length - 1 ? orderedVisible[activeIdx + 1] : null;

  useEffect(() => {
    setShowAllSymbols(false);
    setShowAllFiles(false);
    setShowAllConfigs(false);
    setActiveSection("wiki-overview");
    if (mainRef.current) mainRef.current.scrollTop = 0;
  }, [activePage?.entity_id]);

  const scrollToSection = (sectionId: string) => {
    setActiveSection(sectionId);
    const el = document.getElementById(sectionId);
    if (el) {
      el.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  };

  const navigatePage = (entityId: string) => {
    if (allPages.some((p) => p.entity_id === entityId)) {
      setSelectedId(entityId);
    } else if (onShowInGraph) {
      onShowInGraph(entityId);
    }
  };

  const tocSections = useMemo(() => {
    if (!activePage) return [];
    const list: { id: string; label: string }[] = [{ id: "wiki-overview", label: "Overview" }];
    if (activePage.diagram && activePage.diagram.nodes.length > 0) {
      list.push({ id: "wiki-diagram", label: activePage.category === "overview" ? "Architecture Diagram" : "Call Flow Diagram" });
    }
    if (activePage.subsystem_index && activePage.subsystem_index.length > 0) {
      list.push({ id: "wiki-subsystems", label: "Subsystems Directory" });
    }
    if (activePage.key_symbols && activePage.key_symbols.length > 0) {
      list.push({ id: "wiki-key-code", label: "Key Code" });
    }
    if (activePage.source_files && activePage.source_files.length > 0) {
      list.push({ id: "wiki-files", label: "Relevant Source Files" });
    }
    if (activePage.test_files && activePage.test_files.length > 0) {
      list.push({ id: "wiki-tests", label: "Tests & Coverage" });
    }
    if (activePage.wiring && (activePage.wiring.imports.length > 0 || activePage.wiring.imported_by.length > 0)) {
      list.push({ id: "wiki-wiring", label: "Dependencies & Callers" });
    }
    if (activePage.config_facts && activePage.config_facts.length > 0) {
      list.push({ id: "wiki-config", label: "Configuration & Stack" });
    }
    if (
      activePage.relationships &&
      (activePage.relationships.outgoing.length > 0 || activePage.relationships.incoming.length > 0)
    ) {
      list.push({ id: "wiki-relations", label: "Entity Relationships" });
    }
    if (activePage.related_memory && activePage.related_memory.length > 0) {
      list.push({ id: "wiki-related-memory", label: "Linked Memory Beliefs" });
    }
    if (activePage.active_facts.length > 0) {
      list.push({ id: "wiki-facts", label: "Verified Beliefs" });
    }
    if (activePage.decisions.length > 0 || activePage.proposals.length > 0) {
      list.push({ id: "wiki-decisions", label: "Decisions & Proposals" });
    }
    if (activePage.disputes.length > 0) {
      list.push({ id: "wiki-disputes", label: "Conflicts & Disputes" });
    }
    if (activePage.historical_facts.length > 0) {
      list.push({ id: "wiki-history", label: "History & Transitions" });
    }
    if (activePage.readme_excerpt) {
      list.push({ id: "wiki-readme", label: "Linked README" });
    }
    return list;
  }, [activePage]);

  if (loading && !data) {
    return (
      <div style={{ padding: 36, textAlign: "center", color: "var(--text-secondary)" }}>
        Compiling repository architecture & knowledge wiki...
      </div>
    );
  }

  if (!data || allPages.length === 0) {
    return (
      <div style={{ padding: 48, textAlign: "center", maxWidth: 560, margin: "0 auto" }}>
        <BookOpen size={36} style={{ color: "var(--cerulean)", marginBottom: 12 }} />
        <div style={{ fontSize: 18, fontWeight: 700, color: "var(--deep-space-blue)" }}>No Wiki pages available for this filter</div>
        <p style={{ color: "var(--text-secondary)", fontSize: 13.5, marginTop: 8 }}>
          Connect a repository or store beliefs via MCP or Ingest to auto-generate architectural overviews, subsystem guides, and entity wiki articles.
        </p>
        {wikiProject && (
          <button
            type="button"
            className="btn-secondary"
            onClick={() => {
              setWikiProject(null);
              onSelectProject?.(null);
            }}
            style={{ marginTop: 10 }}
          >
            Show all projects
          </button>
        )}
      </div>
    );
  }

  const renderSidebarGroup = (key: "overview" | "subsystem" | "memory", label: string, items: WikiPage[]) => {
    if (items.length === 0) return null;
    const isOpen = openGroups[key];
    return (
      <div key={key} style={{ marginBottom: 10 }}>
        <button
          type="button"
          onClick={() => setOpenGroups((g) => ({ ...g, [key]: !g[key] }))}
          style={{
            width: "100%",
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            padding: "5px 6px",
            background: "transparent",
            border: "none",
            cursor: "pointer",
            color: "var(--text-muted)",
            fontSize: 10.5,
            fontWeight: 700,
            letterSpacing: "0.07em",
            textTransform: "uppercase",
          }}
        >
          <span style={{ display: "inline-flex", alignItems: "center", gap: 4 }}>
            {isOpen ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            {label}
          </span>
          <span className="mono">{items.length}</span>
        </button>

        {isOpen && (
          <div style={{ display: "flex", flexDirection: "column", gap: 2, marginTop: 2 }}>
            {items.map((p) => {
              const selected = activePage?.entity_id === p.entity_id;
              const tag = pageTypeTag(p);
              return (
                <button
                  key={p.entity_id}
                  type="button"
                  onClick={() => setSelectedId(p.entity_id)}
                  style={{
                    textAlign: "left",
                    padding: "7px 9px",
                    borderRadius: 6,
                    border: selected ? "1px solid var(--cerulean)" : "1px solid transparent",
                    background: selected ? "var(--bg-tint-sky)" : "transparent",
                    cursor: "pointer",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 6 }}>
                    <span
                      style={{
                        fontWeight: selected ? 700 : 500,
                        fontSize: 12.5,
                        color: "var(--deep-space-blue)",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {p.title}
                    </span>
                    <span
                      className="mono"
                      style={{
                        fontSize: 9.5,
                        fontWeight: 600,
                        padding: "1px 5px",
                        borderRadius: 4,
                        background: tag.bg,
                        color: tag.fg,
                        flexShrink: 0,
                      }}
                    >
                      {tag.label}
                    </span>
                  </div>
                  <div style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 2, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {p.project_id ? `${p.project_id} · ` : ""}
                    {p.category === "subsystem"
                      ? `${p.source_files?.length ?? 0} files · ${p.key_symbols?.length ?? 0} syms`
                      : p.category === "overview"
                        ? `${p.subsystem_index?.length ?? 0} subsystems`
                        : `${p.active_facts.length} beliefs`}
                  </div>
                </button>
              );
            })}
          </div>
        )}
      </div>
    );
  };

  const projectsList = data.projects ?? [];
  const activeTag = activePage ? pageTypeTag(activePage) : null;

  return (
    <div
      style={{
        display: "grid",
        gridTemplateColumns: readingMode ? "1fr" : "290px 1fr 220px",
        height: "100%",
        minHeight: 0,
        background: "var(--bg-canvas)",
      }}
    >
      {/* Left Organized Sidebar */}
      {!readingMode && (
        <aside
          style={{
            borderRight: "1px solid var(--border-solid)",
            background: "var(--white)",
            display: "flex",
            flexDirection: "column",
            minHeight: 0,
          }}
        >
          <div style={{ padding: "12px 12px 10px", borderBottom: "1px solid var(--border-solid)", display: "flex", flexDirection: "column", gap: 8 }}>
            {/* Project Filter Selector */}
            <div>
              <div className="mono" style={{ fontSize: 10, textTransform: "uppercase", letterSpacing: "0.08em", color: "var(--text-muted)", marginBottom: 4 }}>
                Repository / Scope
              </div>
              <select
                value={wikiProject ?? ""}
                onChange={(e) => {
                  const val = e.target.value || null;
                  setWikiProject(val);
                  onSelectProject?.(val);
                }}
                aria-label="Filter wiki by project"
                style={{
                  width: "100%",
                  padding: "6px 8px",
                  borderRadius: 6,
                  border: "1px solid var(--border-solid)",
                  background: "var(--bg-canvas)",
                  fontSize: 12.5,
                  fontWeight: 600,
                  color: "var(--deep-space-blue)",
                  outline: "none",
                }}
              >
                <option value="">All projects ({allPages.length} pages)</option>
                {projectsList.map((pr) => (
                  <option key={pr.project_id} value={pr.project_id}>
                    {pr.name} ({pr.project_id})
                  </option>
                ))}
              </select>
            </div>

            {/* Search Input */}
            <div style={{ position: "relative" }}>
              <Search size={13} style={{ position: "absolute", left: 9, top: "50%", transform: "translateY(-50%)", color: "var(--text-muted)" }} />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Search pages, files, symbols..."
                style={{
                  width: "100%",
                  boxSizing: "border-box",
                  padding: "6px 10px 6px 28px",
                  borderRadius: 6,
                  border: "1px solid var(--border-solid)",
                  fontSize: 12.5,
                  outline: "none",
                }}
              />
            </div>

            {/* Category Filter Pills */}
            <div style={{ display: "flex", gap: 4, flexWrap: "wrap" }}>
              {(
                [
                  ["all", `All (${counts.all})`],
                  ["overview", `Overview (${counts.overview})`],
                  ["subsystem", `Code (${counts.subsystem})`],
                  ["memory", `Memory (${counts.memory})`],
                  ...(counts.disputed > 0 ? [["disputed", `Disputes (${counts.disputed})`]] : []),
                ] as [WikiFilter, string][]
              ).map(([val, lbl]) => {
                const active = filter === val;
                return (
                  <button
                    key={val}
                    type="button"
                    onClick={() => setFilter(val)}
                    style={{
                      fontSize: 11,
                      padding: "2px 8px",
                      borderRadius: 999,
                      border: "1px solid var(--border-solid)",
                      background: active ? "var(--deep-space-blue)" : "var(--white)",
                      color: active ? "#fff" : "var(--text-secondary)",
                      cursor: "pointer",
                    }}
                  >
                    {lbl}
                  </button>
                );
              })}
            </div>
          </div>

          <div style={{ flex: 1, overflowY: "auto", padding: 10 }}>
            {renderSidebarGroup("overview", "Overview", grouped.overview)}
            {renderSidebarGroup("subsystem", "Subsystems", grouped.subsystem)}
            {renderSidebarGroup("memory", "Memory & Entities", grouped.memory)}

            {orderedVisible.length === 0 && (
              <div style={{ padding: 14, fontSize: 12, color: "var(--text-muted)", textAlign: "center" }}>
                No matching pages for “{search}”.
              </div>
            )}

            {search.trim() && onAskWiki && (
              <button
                type="button"
                onClick={() => onAskWiki(search.trim())}
                style={{
                  width: "100%",
                  marginTop: 8,
                  padding: "8px 10px",
                  borderRadius: 6,
                  border: "1px dashed var(--cerulean)",
                  background: "var(--bg-tint-sky)",
                  color: "var(--deep-space-blue)",
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: "pointer",
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  textAlign: "left",
                }}
              >
                <MessageSquare size={13} style={{ flexShrink: 0, color: "var(--cerulean)" }} />
                <span style={{ overflowWrap: "anywhere" }}>Ask the wiki about “{search.trim()}”</span>
              </button>
            )}
          </div>
        </aside>
      )}

      {/* Main Article Column */}
      <div ref={mainRef} role="region" aria-label="Wiki article" style={{ overflowY: "auto", padding: "26px 34px 120px", minWidth: 0 }}>
        {activePage && (
          <div style={{ maxWidth: 880, margin: "0 auto" }}>
            {/* Header & Quick Actions */}
            <div style={{ marginBottom: 18 }}>
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap", marginBottom: 8 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                  {activeTag && (
                    <span
                      className="mono"
                      style={{
                        fontSize: 10.5,
                        fontWeight: 700,
                        padding: "2px 8px",
                        borderRadius: 4,
                        background: activeTag.bg,
                        color: activeTag.fg,
                        textTransform: "uppercase",
                      }}
                    >
                      {activeTag.label}
                    </span>
                  )}
                  {activePage.project_id && (
                    <span className="mono" style={{ fontSize: 11, color: "var(--cerulean)", fontWeight: 600 }}>
                      {activePage.project_id}
                    </span>
                  )}
                  {activePage.last_scan_at && (
                    <span className="mono" style={{ fontSize: 11, color: "var(--text-muted)" }}>
                      · Indexed {shortDate(activePage.last_scan_at)}
                      {activePage.last_commit ? ` (${activePage.last_commit.slice(0, 7)})` : ""}
                    </span>
                  )}
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 6, flexWrap: "wrap" }}>
                  {onShowInGraph && activePage.category === "memory" && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => onShowInGraph(`mem:${activePage.entity_id}`)}
                      style={{ padding: "5px 10px", fontSize: 12, display: "inline-flex", alignItems: "center", gap: 5 }}
                    >
                      <Network size={13} /> Show in Graph
                    </button>
                  )}
                  {onShowInGraph && activePage.source_files?.[0]?.node_id && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => onShowInGraph(activePage.source_files![0].node_id!)}
                      style={{ padding: "5px 10px", fontSize: 12, display: "inline-flex", alignItems: "center", gap: 5 }}
                    >
                      <Network size={13} /> Show in Graph
                    </button>
                  )}
                  {onAskWiki && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => onAskWiki(`Tell me about ${activePage.title}`)}
                      style={{ padding: "5px 10px", fontSize: 12, display: "inline-flex", alignItems: "center", gap: 5 }}
                    >
                      <MessageSquare size={13} /> Ask AI
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setReadingMode((v) => !v)}
                    style={{ padding: "5px 10px", fontSize: 12, display: "inline-flex", alignItems: "center", gap: 5 }}
                  >
                    {readingMode ? <Minimize2 size={13} /> : <Maximize2 size={13} />}
                    {readingMode ? "Exit reading mode" : "Reading mode"}
                  </button>
                </div>
              </div>

              <h1 style={{ margin: 0, fontSize: 27, fontWeight: 800, color: "var(--deep-space-blue)", letterSpacing: "-0.02em" }}>
                {activePage.title}
              </h1>
              <div className="mono" style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 4, overflowWrap: "anywhere" }}>
                {activePage.entity_id} · {activePage.summary}
              </div>
            </div>

            {/* Confidence Trail Legend */}
            {(activePage.active_facts.length > 0 || (activePage.config_facts?.length ?? 0) > 0 || (activePage.related_memory?.length ?? 0) > 0) && (
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  flexWrap: "wrap",
                  padding: "8px 12px",
                  borderRadius: 8,
                  background: "var(--white)",
                  border: "1px solid var(--border-solid)",
                  marginBottom: 16,
                  fontSize: 11.5,
                  color: "var(--text-secondary)",
                }}
              >
                <span className="mono" style={{ fontWeight: 700, color: "var(--deep-space-blue)", fontSize: 10.5, textTransform: "uppercase" }}>
                  Confidence trail:
                </span>
                <ConfidenceBadge label="Verified" />
                <span>read from config / verified tool</span>
                <ConfidenceBadge label="Inferred" />
                <span>code graph / agent extraction</span>
                <ConfidenceBadge label="Disputed" />
                <span>conflicting claims</span>
              </div>
            )}

            {/* 1. Overview Section */}
            <section id="wiki-overview" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
              <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                <BookOpen size={16} style={{ color: "var(--cerulean)" }} /> Overview
              </div>

              {activePage.narrative && (
                <p style={{ margin: 0, lineHeight: 1.65, color: "var(--text-primary)", fontSize: 14 }}>
                  {activePage.narrative}
                </p>
              )}

              {activePage.agent_article && (
                <div style={{ marginTop: 14, padding: 14, borderRadius: 8, background: "var(--bg-tint-sky)", border: "1px solid var(--fresh-sky)" }}>
                  <div className="mono" style={{ fontSize: 10.5, textTransform: "uppercase", color: "var(--cerulean)", marginBottom: 6 }}>
                    Agent-Authored Knowledge Note
                  </div>
                  <div style={{ fontSize: 13.5, lineHeight: 1.65, whiteSpace: "pre-wrap", color: "var(--ink-black)", overflowWrap: "anywhere" }}>
                    {activePage.agent_article}
                  </div>
                </div>
              )}

              <div style={{ display: "flex", gap: 10, marginTop: 14, flexWrap: "wrap" }}>
                {activePage.category === "overview" && (
                  <>
                    <div style={{ fontSize: 12, padding: "4px 10px", borderRadius: 6, background: "var(--bg-subtle)" }}>
                      <strong>{activePage.subsystem_index?.length ?? 0}</strong> Subsystems
                    </div>
                    <div style={{ fontSize: 12, padding: "4px 10px", borderRadius: 6, background: "var(--bg-subtle)" }}>
                      <strong>{activePage.config_facts?.length ?? 0}</strong> Config / Stack entries
                    </div>
                  </>
                )}
                {activePage.category === "subsystem" && (
                  <>
                    <div style={{ fontSize: 12, padding: "4px 10px", borderRadius: 6, background: "var(--bg-subtle)" }}>
                      <strong>{activePage.source_files?.length ?? 0}</strong> Source files
                    </div>
                    <div style={{ fontSize: 12, padding: "4px 10px", borderRadius: 6, background: "var(--bg-subtle)" }}>
                      <strong>{activePage.key_symbols?.length ?? 0}</strong> Key symbols
                    </div>
                    {(activePage.test_files?.length ?? 0) > 0 && (
                      <div style={{ fontSize: 12, padding: "4px 10px", borderRadius: 6, background: "#ecfdf5", color: "#065f46" }}>
                        <strong>{activePage.test_files!.length}</strong> Test files
                      </div>
                    )}
                  </>
                )}
                {(activePage.active_facts.length > 0 || activePage.category === "memory") && (
                  <div style={{ fontSize: 12, padding: "4px 10px", borderRadius: 6, background: "var(--bg-subtle)" }}>
                    <strong>{activePage.active_facts.length}</strong> Active beliefs
                  </div>
                )}
                {activePage.disputes.length > 0 && (
                  <button
                    type="button"
                    onClick={onOpenDisputes}
                    style={{
                      fontSize: 12,
                      padding: "4px 10px",
                      borderRadius: 6,
                      background: "#fef3c7",
                      color: "#92400e",
                      border: "1px solid #f59e0b",
                      cursor: "pointer",
                      fontWeight: 600,
                    }}
                  >
                    <strong>{activePage.disputes.length}</strong> Open Disputes →
                  </button>
                )}
              </div>
            </section>

            {/* 2. Interactive Architecture / Call-Flow Diagram */}
            {activePage.diagram && activePage.diagram.nodes.length > 0 && (
              <section id="wiki-diagram" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  <GitBranch size={16} style={{ color: "var(--cerulean)" }} /> {activePage.diagram.title}
                </div>
                <WikiDiagramSvg diagram={activePage.diagram} onSelectNodeId={navigatePage} />
              </section>
            )}

            {/* 3. Subsystems Directory (Overview pages) */}
            {activePage.subsystem_index && activePage.subsystem_index.length > 0 && (
              <section id="wiki-subsystems" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                  <Boxes size={16} style={{ color: "var(--cerulean)" }} /> Subsystems Directory ({activePage.subsystem_index.length})
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(230px, 1fr))", gap: 8 }}>
                  {activePage.subsystem_index.map((sub) => (
                    <button
                      key={sub.entity_id}
                      type="button"
                      onClick={() => navigatePage(sub.entity_id)}
                      style={{
                        textAlign: "left",
                        padding: "10px 12px",
                        borderRadius: 8,
                        border: "1px solid var(--border-solid)",
                        background: "var(--bg-canvas)",
                        cursor: "pointer",
                      }}
                    >
                      <div className="mono" style={{ fontWeight: 700, fontSize: 12.5, color: "var(--deep-space-blue)", overflow: "hidden", textOverflow: "ellipsis" }}>
                        {sub.title}
                      </div>
                      <div style={{ fontSize: 11.5, color: "var(--text-secondary)", marginTop: 4 }}>
                        {sub.files} files · {sub.symbols} symbols
                      </div>
                      <div className="mono" style={{ fontSize: 10, color: "var(--text-muted)", marginTop: 2 }}>
                        {sub.langs.join(", ")}
                      </div>
                    </button>
                  ))}
                </div>
              </section>
            )}

            {/* 4. Key Code Table (Subsystem pages) */}
            {activePage.key_symbols && activePage.key_symbols.length > 0 && (
              <section id="wiki-key-code" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                    <Code2 size={16} style={{ color: "var(--cerulean)" }} /> Key Code ({activePage.key_symbols.length})
                  </div>
                  {activePage.key_symbols.length > 12 && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => setShowAllSymbols((v) => !v)}
                      style={{ padding: "3px 9px", fontSize: 11 }}
                    >
                      {showAllSymbols ? "Show top 12" : `Show all ${activePage.key_symbols.length}`}
                    </button>
                  )}
                </div>
                <div style={{ overflowX: "auto" }}>
                  <table style={{ width: "100%", minWidth: 560, borderCollapse: "collapse", fontSize: 12.5, tableLayout: "fixed" }}>
                    <thead>
                      <tr style={{ borderBottom: "1px solid var(--border-solid)", textAlign: "left", color: "var(--text-muted)", fontSize: 11 }}>
                        <th style={{ padding: "6px 8px", width: "26%" }}>Code / Symbol</th>
                        <th style={{ padding: "6px 8px", width: "13%" }}>Kind</th>
                        <th style={{ padding: "6px 8px", width: "33%" }}>Defined In</th>
                        <th style={{ padding: "6px 8px", width: "18%" }}>Connections</th>
                        <th style={{ padding: "6px 8px", width: "10%" }}>Graph</th>
                      </tr>
                    </thead>
                    <tbody>
                      {(showAllSymbols ? activePage.key_symbols : activePage.key_symbols.slice(0, 12)).map((sym, idx) => (
                        <tr key={`${sym.path}:${sym.name}:${idx}`} style={{ borderBottom: "1px solid var(--bg-subtle)" }}>
                          <td className="mono" style={{ padding: "7px 8px", fontWeight: 700, color: "var(--ink-black)", overflowWrap: "anywhere" }}>
                            {sym.name}
                          </td>
                          <td style={{ padding: "7px 8px" }}>
                            <span className="mono" style={{ fontSize: 10.5, padding: "1px 6px", borderRadius: 4, background: "var(--bg-tint-sky)", color: "var(--deep-space-blue)", whiteSpace: "nowrap" }}>
                              {sym.kind}
                            </span>
                          </td>
                          <td className="mono" style={{ padding: "7px 8px", fontSize: 11, color: "var(--text-secondary)", overflowWrap: "anywhere" }}>
                            {sym.path}
                          </td>
                          <td className="mono" style={{ padding: "7px 8px", fontSize: 11, color: "var(--text-muted)", whiteSpace: "nowrap" }}>
                            {sym.in_deg ?? 0} in · {sym.out_deg ?? 0} out
                          </td>
                          <td style={{ padding: "7px 8px" }}>
                            {onShowInGraph && sym.node_id && (
                              <button
                                type="button"
                                onClick={() => onShowInGraph(sym.node_id!)}
                                title="Show symbol in Graph Explorer"
                                style={{
                                  border: "1px solid var(--border-solid)",
                                  background: "var(--white)",
                                  borderRadius: 4,
                                  padding: "2px 6px",
                                  fontSize: 10.5,
                                  cursor: "pointer",
                                  color: "var(--cerulean)",
                                }}
                              >
                                Graph
                              </button>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {/* 5. Relevant Source Files */}
            {activePage.source_files && activePage.source_files.length > 0 && (
              <section id="wiki-files" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                    <FileCode2 size={16} style={{ color: "var(--cerulean)" }} /> Relevant Source Files ({activePage.source_files.length})
                  </div>
                  {activePage.source_files.length > 14 && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => setShowAllFiles((v) => !v)}
                      style={{ padding: "3px 9px", fontSize: 11 }}
                    >
                      {showAllFiles ? "Show fewer" : `Show all ${activePage.source_files.length}`}
                    </button>
                  )}
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 7 }}>
                  {(showAllFiles ? activePage.source_files : activePage.source_files.slice(0, 14)).map((sf) => (
                    <div
                      key={sf.path}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: 8,
                        padding: "7px 10px",
                        borderRadius: 6,
                        border: "1px solid var(--border-solid)",
                        background: "var(--bg-canvas)",
                      }}
                    >
                      <div style={{ minWidth: 0 }}>
                        <div className="mono" style={{ fontSize: 11.5, fontWeight: 600, color: "var(--ink-black)", overflow: "hidden", textOverflow: "ellipsis" }}>
                          {sf.path}
                        </div>
                        <div style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 2 }}>
                          {sf.lang} · {sf.symbols ?? 0} syms · {sf.in_edges ?? 0} in / {sf.out_edges ?? 0} out
                        </div>
                      </div>
                      {onShowInGraph && sf.node_id && (
                        <button
                          type="button"
                          onClick={() => onShowInGraph(sf.node_id!)}
                          style={{
                            border: "1px solid var(--border-solid)",
                            background: "var(--white)",
                            borderRadius: 4,
                            padding: "3px 7px",
                            fontSize: 10.5,
                            cursor: "pointer",
                            color: "var(--cerulean)",
                            flexShrink: 0,
                          }}
                        >
                          Graph
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              </section>
            )}

            {/* 6. Tests & Verification */}
            {activePage.test_files && activePage.test_files.length > 0 && (
              <section id="wiki-tests" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  <FlaskConical size={16} style={{ color: "#059669" }} /> Tests & Verification ({activePage.test_files.length})
                </div>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                  {activePage.test_files.map((tf) => (
                    <span
                      key={tf.path}
                      className="mono"
                      style={{
                        fontSize: 11.5,
                        padding: "4px 9px",
                        borderRadius: 6,
                        background: "#ecfdf5",
                        border: "1px solid #a7f3d0",
                        color: "#065f46",
                      }}
                    >
                      {tf.path}
                    </span>
                  ))}
                </div>
              </section>
            )}

            {/* 7. Subsystem Wiring */}
            {activePage.wiring && (activePage.wiring.imports.length > 0 || activePage.wiring.imported_by.length > 0) && (
              <section id="wiki-wiring" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                  <FolderTree size={16} style={{ color: "var(--fresh-sky)" }} /> Dependencies & Callers
                </div>
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>
                  <div>
                    <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginBottom: 6 }}>DEPENDS ON (IMPORTS)</div>
                    {activePage.wiring.imports.length === 0 ? (
                      <div style={{ fontSize: 12, color: "var(--text-muted)" }}>None</div>
                    ) : (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {activePage.wiring.imports.map((imp) => (
                          <button
                            key={imp}
                            type="button"
                            className="mono"
                            onClick={() => navigatePage(`subsystem:${activePage.project_id}:${imp}`)}
                            style={{
                              fontSize: 11.5,
                              padding: "3px 8px",
                              borderRadius: 4,
                              border: "1px solid var(--border-solid)",
                              background: "var(--bg-subtle)",
                              color: "var(--deep-space-blue)",
                              cursor: "pointer",
                            }}
                          >
                            {imp}/
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                  <div>
                    <div className="mono" style={{ fontSize: 10.5, color: "var(--text-muted)", marginBottom: 6 }}>USED BY (IMPORTERS)</div>
                    {activePage.wiring.imported_by.length === 0 ? (
                      <div style={{ fontSize: 12, color: "var(--text-muted)" }}>None</div>
                    ) : (
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        {activePage.wiring.imported_by.map((imp) => (
                          <button
                            key={imp}
                            type="button"
                            className="mono"
                            onClick={() => navigatePage(`subsystem:${activePage.project_id}:${imp}`)}
                            style={{
                              fontSize: 11.5,
                              padding: "3px 8px",
                              borderRadius: 4,
                              border: "1px solid #bae6fd",
                              background: "var(--bg-tint-sky)",
                              color: "var(--deep-space-blue)",
                              cursor: "pointer",
                            }}
                          >
                            {imp}/
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              </section>
            )}

            {/* 8. Configuration & Tech Stack (Overview pages) */}
            {activePage.config_facts && activePage.config_facts.length > 0 && (
              <section id="wiki-config" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                    <Settings2 size={16} style={{ color: "var(--cerulean)" }} /> Configuration & Tech Stack ({activePage.config_facts.length})
                  </div>
                  {activePage.config_facts.length > 10 && (
                    <button
                      type="button"
                      className="btn-secondary"
                      onClick={() => setShowAllConfigs((v) => !v)}
                      style={{ padding: "3px 9px", fontSize: 11 }}
                    >
                      {showAllConfigs ? "Show top 10" : `Show all ${activePage.config_facts.length}`}
                    </button>
                  )}
                </div>
                <FactsTable facts={showAllConfigs ? activePage.config_facts : activePage.config_facts.slice(0, 10)} />
              </section>
            )}

            {/* 9. Multi-Hop Relationships (Memory pages) */}
            {activePage.relationships &&
              (activePage.relationships.outgoing.length > 0 || activePage.relationships.incoming.length > 0) && (
                <section id="wiki-relations" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 12 }}>
                    <Network size={16} style={{ color: "var(--cerulean)" }} /> Multi-Hop Entity Relationships
                  </div>
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    {activePage.relationships.outgoing.map((rel, idx) => (
                      <div key={`out-${idx}`} style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12.5 }}>
                        <span className="mono" style={{ color: "var(--text-muted)" }}>{activePage.title}</span>
                        <span className="mono" style={{ fontSize: 11, padding: "1px 6px", borderRadius: 4, background: "var(--bg-subtle)", color: "var(--cerulean)" }}>
                          → {rel.predicate} →
                        </span>
                        <button
                          type="button"
                          onClick={() => navigatePage(rel.target_id)}
                          style={{
                            border: "1px solid var(--cerulean)",
                            background: "var(--bg-tint-sky)",
                            color: "var(--deep-space-blue)",
                            borderRadius: 6,
                            padding: "2px 9px",
                            fontWeight: 600,
                            fontSize: 12,
                            cursor: "pointer",
                          }}
                        >
                          {rel.target_title}
                        </button>
                      </div>
                    ))}
                    {activePage.relationships.incoming.map((rel, idx) => (
                      <div key={`in-${idx}`} style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 12.5 }}>
                        <button
                          type="button"
                          onClick={() => navigatePage(rel.source_id)}
                          style={{
                            border: "1px solid var(--border-solid)",
                            background: "var(--white)",
                            color: "var(--deep-space-blue)",
                            borderRadius: 6,
                            padding: "2px 9px",
                            fontWeight: 600,
                            fontSize: 12,
                            cursor: "pointer",
                          }}
                        >
                          {rel.source_title}
                        </button>
                        <span className="mono" style={{ fontSize: 11, padding: "1px 6px", borderRadius: 4, background: "var(--bg-subtle)", color: "var(--text-secondary)" }}>
                          → {rel.predicate} →
                        </span>
                        <span className="mono" style={{ color: "var(--text-muted)" }}>{activePage.title}</span>
                      </div>
                    ))}
                  </div>
                </section>
              )}

            {/* 10. Linked Memory Beliefs (Subsystem pages) */}
            {activePage.related_memory && activePage.related_memory.length > 0 && (
              <section id="wiki-related-memory" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  <CheckCircle2 size={16} style={{ color: "#15803d" }} /> Linked Memory Beliefs ({activePage.related_memory.length})
                </div>
                <FactsTable facts={activePage.related_memory} showEntity />
              </section>
            )}

            {/* 11. Active Verified Beliefs */}
            {activePage.active_facts.length > 0 && (
              <section id="wiki-facts" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  <CheckCircle2 size={16} style={{ color: "#15803d" }} /> Verified Beliefs ({activePage.active_facts.length})
                </div>
                <FactsTable facts={activePage.active_facts} />
              </section>
            )}

            {/* 12. Decisions & Proposals */}
            {(activePage.decisions.length > 0 || activePage.proposals.length > 0) && (
              <section id="wiki-decisions" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  <Lightbulb size={16} style={{ color: "var(--cerulean)" }} /> Decisions & Proposals
                </div>
                {[...activePage.decisions, ...activePage.proposals].map((d, idx) => (
                  <div key={`${d.fact_id}:${idx}`} style={{ padding: "8px 0", borderTop: idx > 0 ? "1px solid var(--bg-subtle)" : "none" }}>
                    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                      <span className="mono" style={{ fontSize: 12, fontWeight: 700, color: "var(--deep-space-blue)" }}>
                        [{d.status}] {cleanPred(d.predicate)}
                      </span>
                      <ConfidenceBadge label={d.confidence_label} confidence={d.confidence} />
                    </div>
                    <div style={{ fontSize: 13.5, marginTop: 4, color: "var(--ink-black)", overflowWrap: "anywhere" }}>{d.value}</div>
                  </div>
                ))}
              </section>
            )}

            {/* 13. Disputes */}
            {activePage.disputes.length > 0 && (
              <section id="wiki-disputes" className="bracket-card" style={{ padding: 16, marginBottom: 18, borderColor: "#d97706", background: "#fffbeb" }}>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "#92400e" }}>
                    <AlertTriangle size={16} /> Open Conflicting Claims ({activePage.disputes.length})
                  </div>
                  <button type="button" className="btn-secondary" onClick={onOpenDisputes} style={{ fontSize: 11.5, padding: "3px 9px" }}>
                    Resolve in Disputes
                  </button>
                </div>
                {activePage.disputes.map((d) => (
                  <div key={d.fact_id} style={{ padding: "8px 0", borderTop: "1px solid rgba(217,119,6,0.2)" }}>
                    <div className="mono" style={{ fontSize: 13, overflowWrap: "anywhere" }}>
                      <strong>{cleanPred(d.predicate)}</strong> = <code>{d.value}</code>
                    </div>
                    {d.quote && <div style={{ fontSize: 12, color: "var(--text-secondary)", marginTop: 4 }}>“{d.quote}”</div>}
                  </div>
                ))}
              </section>
            )}

            {/* 14. Cascade Warnings */}
            {activePage.cascade_warnings.length > 0 && (
              <section className="bracket-card" style={{ padding: 16, marginBottom: 18, borderColor: "#b91c1c", background: "#fef2f2" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "#991b1b", marginBottom: 8 }}>
                  <ShieldAlert size={16} /> Dependency Cascade Invalidations ({activePage.cascade_warnings.length})
                </div>
                {activePage.cascade_warnings.map((c) => (
                  <div key={c.fact_id} className="mono" style={{ fontSize: 12.5, padding: "4px 0", overflowWrap: "anywhere" }}>
                    {cleanPred(c.predicate)} = {c.value}
                  </div>
                ))}
              </section>
            )}

            {/* 15. Historical Facts */}
            {activePage.historical_facts.length > 0 && (
              <section id="wiki-history" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <button
                  type="button"
                  onClick={() => setShowHistorical((v) => !v)}
                  style={{
                    width: "100%",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    background: "transparent",
                    border: "none",
                    cursor: "pointer",
                    fontWeight: 700,
                    color: "var(--deep-space-blue)",
                    padding: 0,
                  }}
                >
                  <span style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <Clock size={16} style={{ color: "var(--text-muted)" }} /> Historical State Transitions ({activePage.historical_facts.length})
                  </span>
                  {showHistorical ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                </button>
                {showHistorical && (
                  <div style={{ marginTop: 12 }}>
                    {activePage.historical_facts.map((h) => (
                      <div key={h.fact_id} style={{ padding: "7px 0", borderTop: "1px solid var(--bg-subtle)", fontSize: 12.5 }}>
                        <span className="mono" style={{ fontWeight: 600 }}>{cleanPred(h.predicate)}</span> = {h.value}
                        <span className="mono" style={{ marginLeft: 8, fontSize: 11, color: "var(--text-muted)" }}>
                          [{shortDate(h.valid_from)} → {shortDate(h.valid_to) || "ended"}]
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </section>
            )}

            {/* 16. Linked README */}
            {activePage.readme_excerpt && (
              <section id="wiki-readme" className="bracket-card" style={{ padding: 18, marginBottom: 18 }}>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, color: "var(--deep-space-blue)", marginBottom: 10 }}>
                  <FileText size={16} style={{ color: "var(--cerulean)" }} /> Linked README
                </div>
                {renderReadmeExcerpt(activePage.readme_excerpt)}
              </section>
            )}

            {/* Previous / Next Page Footer */}
            {(prevPage || nextPage) && (
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  gap: 12,
                  marginTop: 22,
                  paddingTop: 14,
                  borderTop: "1px solid var(--border-solid)",
                }}
              >
                {prevPage ? (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setSelectedId(prevPage.entity_id)}
                    style={{ display: "inline-flex", alignItems: "center", gap: 8, padding: "8px 14px", fontSize: 12.5 }}
                  >
                    <ArrowLeft size={14} />
                    <span>
                      <span style={{ fontSize: 10, display: "block", color: "var(--text-muted)", textAlign: "left" }}>Previous page</span>
                      {prevPage.title}
                    </span>
                  </button>
                ) : (
                  <span />
                )}

                {nextPage && (
                  <button
                    type="button"
                    className="btn-secondary"
                    onClick={() => setSelectedId(nextPage.entity_id)}
                    style={{ display: "inline-flex", alignItems: "center", gap: 8, padding: "8px 14px", fontSize: 12.5, textAlign: "right" }}
                  >
                    <span>
                      <span style={{ fontSize: 10, display: "block", color: "var(--text-muted)" }}>Next page</span>
                      {nextPage.title}
                    </span>
                    <ArrowRight size={14} />
                  </button>
                )}
              </div>
            )}
          </div>
        )}
      </div>

      {/* Right "On This Page" TOC — Smooth scroll buttons ONLY (never hash links!) */}
      {!readingMode && (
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
          <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
            {tocSections.map((s) => {
              const active = activeSection === s.id;
              return (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => scrollToSection(s.id)}
                  style={{
                    textAlign: "left",
                    background: active ? "var(--bg-tint-sky)" : "transparent",
                    border: "none",
                    borderLeft: active ? "2px solid var(--cerulean)" : "2px solid var(--border-solid)",
                    fontSize: 12,
                    fontWeight: active ? 600 : 400,
                    color: active ? "var(--deep-space-blue)" : "var(--text-secondary)",
                    padding: "5px 8px",
                    borderRadius: "0 4px 4px 0",
                    cursor: "pointer",
                  }}
                >
                  {s.label}
                </button>
              );
            })}
          </div>
        </aside>
      )}
    </div>
  );
}
