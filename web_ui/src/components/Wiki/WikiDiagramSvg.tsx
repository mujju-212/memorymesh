import { Maximize2, Minimize2 } from "lucide-react";
import { useMemo, useState } from "react";
import type { WikiDiagram, WikiDiagramNode } from "../../types/memory";

interface Props {
  diagram: WikiDiagram;
  onSelectNodeId: (entityId: string) => void;
}

interface PositionedNode extends WikiDiagramNode {
  x: number;
  y: number;
  w: number;
  h: number;
}

function roleStyles(role: string): { fill: string; stroke: string; badge: string; text: string } {
  switch (role) {
    case "focus":
      return { fill: "#0c3559", stroke: "#0c3559", badge: "#38bdf8", text: "#ffffff" };
    case "core":
    case "foundation":
      return { fill: "#e8f4fc", stroke: "#0284c7", badge: "#0284c7", text: "#0c3559" };
    default:
      return { fill: "#f8fafc", stroke: "#64748b", badge: "#475569", text: "#0f172a" };
  }
}

export function WikiDiagramSvg({ diagram, onSelectNodeId }: Props) {
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [expanded, setExpanded] = useState(false);

  const layout = useMemo(() => {
    const nodes = diagram.nodes.slice(0, 14);
    const hasFocus = nodes.some((n) => n.role === "focus");
    const boxW = 196;
    const boxH = 52;
    const positioned: PositionedNode[] = [];
    let width = 760;
    let height = 280;

    if (hasFocus) {
      const focus = nodes.find((n) => n.role === "focus")!;
      const callers = nodes.filter((n) => n.role === "caller");
      const foundations = nodes.filter((n) => n.role !== "focus" && n.role !== "caller");
      const maxCol = Math.max(1, callers.length, foundations.length);
      height = Math.max(240, maxCol * 74 + 44);
      width = 760;

      const placeColumn = (colNodes: WikiDiagramNode[], x: number) => {
        const totalH = colNodes.length * boxH + Math.max(0, colNodes.length - 1) * 18;
        const startY = Math.max(20, (height - totalH) / 2);
        colNodes.forEach((n, idx) => {
          positioned.push({ ...n, x, y: startY + idx * (boxH + 18), w: boxW, h: boxH });
        });
      };

      placeColumn(callers, 26);
      placeColumn([focus], (width - boxW) / 2);
      placeColumn(foundations, width - boxW - 26);
    } else {
      // Overview tier layout: callers on left half / top, core on right half / bottom
      const callers = nodes.filter((n) => n.role === "caller");
      const cores = nodes.filter((n) => n.role !== "caller");
      const ordered = [...callers, ...cores];
      const cols = ordered.length <= 4 ? 2 : 3;
      const gapX = 36;
      const gapY = 24;
      width = cols * boxW + (cols + 1) * gapX;
      const rows = Math.ceil(ordered.length / cols);
      height = Math.max(210, rows * boxH + (rows + 1) * gapY);

      ordered.forEach((n, idx) => {
        const col = idx % cols;
        const row = Math.floor(idx / cols);
        positioned.push({
          ...n,
          x: gapX + col * (boxW + gapX),
          y: gapY + row * (boxH + gapY),
          w: boxW,
          h: boxH,
        });
      });
    }

    const byId = new Map(positioned.map((n) => [n.id, n]));
    return { positioned, byId, width, height };
  }, [diagram]);

  const connectedToHovered = useMemo(() => {
    if (!hoveredId) return null;
    const set = new Set<string>([hoveredId]);
    for (const e of diagram.edges) {
      if (e.source === hoveredId) set.add(e.target);
      if (e.target === hoveredId) set.add(e.source);
    }
    return set;
  }, [hoveredId, diagram.edges]);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>{diagram.caption}</div>
        <button
          type="button"
          className="btn-secondary"
          onClick={() => setExpanded((v) => !v)}
          style={{ padding: "4px 9px", fontSize: 11.5, display: "inline-flex", alignItems: "center", gap: 5, flexShrink: 0 }}
        >
          {expanded ? <Minimize2 size={12} /> : <Maximize2 size={12} />}
          {expanded ? "Compact" : "Expand"}
        </button>
      </div>

      <div
        style={{
          border: "1px solid var(--border-solid)",
          borderRadius: 8,
          background: "linear-gradient(180deg, #fafcff 0%, #f4f8fc 100%)",
          overflowX: "auto",
          padding: 8,
        }}
      >
        <svg
          viewBox={`0 0 ${layout.width} ${layout.height}`}
          style={{
            width: "100%",
            minWidth: Math.min(640, layout.width),
            height: expanded ? Math.max(360, layout.height * 1.15) : Math.min(340, layout.height),
            display: "block",
          }}
        >
          <defs>
            <marker id="wiki-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#64748b" />
            </marker>
            <marker id="wiki-arrow-active" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#0284c7" />
            </marker>
          </defs>

          {/* Edges */}
          {diagram.edges.map((edge, idx) => {
            const src = layout.byId.get(edge.source);
            const dst = layout.byId.get(edge.target);
            if (!src || !dst) return null;
            const isActive = hoveredId ? edge.source === hoveredId || edge.target === hoveredId : false;
            const dimmed = hoveredId !== null && !isActive;

            const sx = src.x + src.w / 2;
            const sy = src.y + src.h / 2;
            const dx = dst.x + dst.w / 2;
            const dy = dst.y + dst.h / 2;
            const horizontal = Math.abs(dx - sx) >= Math.abs(dy - sy);

            const x1 = horizontal ? (dx > sx ? src.x + src.w : src.x) : sx;
            const y1 = horizontal ? sy : dy > sy ? src.y + src.h : src.y;
            const x2 = horizontal ? (dx > sx ? dst.x : dst.x + dst.w) : dx;
            const y2 = horizontal ? dy : dy > sy ? dst.y : dst.y + dst.h;

            const mx = (x1 + x2) / 2;
            const my = (y1 + y2) / 2;
            const d = horizontal
              ? `M ${x1} ${y1} C ${mx} ${y1}, ${mx} ${y2}, ${x2} ${y2}`
              : `M ${x1} ${y1} C ${x1} ${my}, ${x2} ${my}, ${x2} ${y2}`;

            return (
              <g key={`${edge.source}->${edge.target}:${idx}`} opacity={dimmed ? 0.14 : isActive ? 1 : 0.65}>
                <path
                  d={d}
                  fill="none"
                  stroke={isActive ? "#0284c7" : "#94a3b8"}
                  strokeWidth={isActive ? 2.2 : Math.min(2.2, 1 + edge.count * 0.2)}
                  markerEnd={isActive ? "url(#wiki-arrow-active)" : "url(#wiki-arrow)"}
                />
                {edge.count > 1 && (
                  <g transform={`translate(${mx}, ${my})`}>
                    <rect x={-11} y={-8} width={22} height={16} rx={4} fill="#ffffff" stroke={isActive ? "#0284c7" : "#cbd5e1"} />
                    <text textAnchor="middle" dominantBaseline="central" fontSize={9.5} fontWeight={600} fill={isActive ? "#0284c7" : "#475569"}>
                      {edge.count}
                    </text>
                  </g>
                )}
              </g>
            );
          })}

          {/* Nodes */}
          {layout.positioned.map((node) => {
            const st = roleStyles(node.role);
            const dimmed = connectedToHovered !== null && !connectedToHovered.has(node.id);
            const isHovered = hoveredId === node.id;
            const shortLabel = node.label.length > 24 ? `${node.label.slice(0, 22)}..` : node.label;

            return (
              <g
                key={node.id}
                transform={`translate(${node.x}, ${node.y})`}
                opacity={dimmed ? 0.22 : 1}
                style={{ cursor: "pointer", transition: "opacity 120ms ease" }}
                onMouseEnter={() => setHoveredId(node.id)}
                onMouseLeave={() => setHoveredId(null)}
                onClick={() => onSelectNodeId(node.id)}
              >
                <rect
                  width={node.w}
                  height={node.h}
                  rx={8}
                  fill={st.fill}
                  stroke={isHovered ? "#0ea5e9" : st.stroke}
                  strokeWidth={isHovered ? 2.2 : 1.3}
                />
                <text x={11} y={20} fontSize={12} fontWeight={700} fill={st.text} style={{ fontFamily: "ui-monospace, monospace" }}>
                  {shortLabel}
                </text>
                <text x={11} y={38} fontSize={10} fill={node.role === "focus" ? "#bae6fd" : "#475569"}>
                  {node.files} file{node.files === 1 ? "" : "s"} · {node.symbols} sym
                </text>
                <rect x={node.w - 64} y={30} width={54} height={14} rx={3} fill={st.badge} opacity={0.16} />
                <text
                  x={node.w - 37}
                  y={37}
                  textAnchor="middle"
                  dominantBaseline="central"
                  fontSize={8.5}
                  fontWeight={700}
                  fill={node.role === "focus" ? "#bae6fd" : st.badge}
                >
                  {node.role.toUpperCase()}
                </text>
              </g>
            );
          })}
        </svg>
      </div>

      {/* Legend */}
      <div style={{ display: "flex", gap: 14, flexWrap: "wrap", fontSize: 11, color: "var(--text-muted)" }}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
          <span style={{ width: 10, height: 10, borderRadius: 2, background: "#0c3559", display: "inline-block" }} /> Focus
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
          <span style={{ width: 10, height: 10, borderRadius: 2, background: "#e8f4fc", border: "1px solid #0284c7", display: "inline-block" }} /> Core / Foundation
        </span>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
          <span style={{ width: 10, height: 10, borderRadius: 2, background: "#f8fafc", border: "1px solid #64748b", display: "inline-block" }} /> Caller / Module
        </span>
      </div>
    </div>
  );
}
