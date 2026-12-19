import { Maximize2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { GraphEdge, GraphKind, GraphNode, GraphResponse } from "../../types/memory";

interface GraphCanvasProps {
  data: GraphResponse | null;
  kind: GraphKind;
  onChangeKind: (k: GraphKind) => void;
  layer: string;
  onChangeLayer: (l: string) => void;
  includeHistorical: boolean;
  onToggleHistorical: () => void;
  includeSymbols: boolean;
  onToggleSymbols: () => void;
  selectedCluster: string | null;
  selectedNodeId: string | null;
  onSelectNode: (node: GraphNode) => void;
}

interface SimNode extends GraphNode {
  x: number;
  y: number;
  vx: number;
  vy: number;
}

const LAYER_COLORS: Record<string, string> = {
  code: "#0f172a",
  config: "#4338ca",
  doc: "#6366f1",
  chat: "#334155",
  external: "#64748b",
};

export function GraphCanvas({
  data,
  kind,
  onChangeKind,
  layer,
  onChangeLayer,
  includeHistorical,
  onToggleHistorical,
  includeSymbols,
  onToggleSymbols,
  selectedCluster,
  selectedNodeId,
  onSelectNode,
}: GraphCanvasProps) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const [filterText, setFilterText] = useState("");
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const nodesRef = useRef<SimNode[]>([]);
  const camRef = useRef({ x: 0, y: 0, scale: 1 });
  const dragRef = useRef<{ mode: "node" | "pan"; node?: SimNode; lastX: number; lastY: number; moved: boolean } | null>(
    null
  );
  const [, setTick] = useState(0);

  // Build deterministic clustered layout whenever graph dataset changes
  useEffect(() => {
    const rawNodes = data?.nodes ?? [];
    const rawEdges = data?.edges ?? [];
    const clusters = Array.from(new Set(rawNodes.map((n) => n.cluster))).sort();
    const clusterAngle = new Map<string, { cx: number; cy: number }>();
    const ringRadius = Math.max(240, Math.min(460, clusters.length * 42));
    clusters.forEach((c, idx) => {
      const theta = (idx / Math.max(1, clusters.length)) * Math.PI * 2;
      clusterAngle.set(c, {
        cx: clusters.length === 1 ? 0 : Math.cos(theta) * ringRadius,
        cy: clusters.length === 1 ? 0 : Math.sin(theta) * ringRadius,
      });
    });

    const simNodes: SimNode[] = rawNodes.map((n, idx) => {
      const anchor = clusterAngle.get(n.cluster) ?? { cx: 0, cy: 0 };
      const phi = idx * 2.3999632;
      const r = 24 + ((idx % 12) * 10);
      return {
        ...n,
        x: anchor.cx + Math.cos(phi) * r,
        y: anchor.cy + Math.sin(phi) * r,
        vx: 0,
        vy: 0,
      };
    });

    const byId = new Map(simNodes.map((n) => [n.id, n]));
    // Run bounded deterministic relaxation (clean separation without continuous CPU drain)
    const steps = simNodes.length > 180 ? 35 : 70;
    for (let s = 0; s < steps; s++) {
      for (let i = 0; i < simNodes.length; i++) {
        const a = simNodes[i];
        const anc = clusterAngle.get(a.cluster);
        if (anc) {
          a.vx += (anc.cx - a.x) * 0.015;
          a.vy += (anc.cy - a.y) * 0.015;
        }
        for (let j = i + 1; j < simNodes.length; j++) {
          const b = simNodes[j];
          const dx = a.x - b.x;
          const dy = a.y - b.y;
          const d2 = dx * dx + dy * dy + 0.01;
          if (d2 < 48000) {
            const f = 3400 / d2;
            const fx = (dx / Math.sqrt(d2)) * f;
            const fy = (dy / Math.sqrt(d2)) * f;
            a.vx += fx;
            a.vy += fy;
            b.vx -= fx;
            b.vy -= fy;
          }
        }
      }
      for (const e of rawEdges) {
        const src = byId.get(e.source);
        const dst = byId.get(e.target);
        if (!src || !dst) continue;
        const dx = dst.x - src.x;
        const dy = dst.y - src.y;
        const dist = Math.hypot(dx, dy) || 1;
        const targetLen = e.graph_kind === "hierarchy" ? 110 : 155;
        const pull = (dist - targetLen) * 0.04;
        src.vx += (dx / dist) * pull;
        src.vy += (dy / dist) * pull;
        dst.vx -= (dx / dist) * pull;
        dst.vy -= (dy / dist) * pull;
      }
      for (const n of simNodes) {
        n.x += Math.max(-14, Math.min(14, n.vx));
        n.y += Math.max(-14, Math.min(14, n.vy));
        n.vx *= 0.65;
        n.vy *= 0.65;
      }
    }

    nodesRef.current = simNodes;
    fitCamera();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  const fitCamera = () => {
    const canvas = canvasRef.current;
    const nodes = nodesRef.current;
    if (!canvas || nodes.length === 0) {
      camRef.current = { x: 0, y: 0, scale: 1 };
      setTick((t) => t + 1);
      return;
    }
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const n of nodes) {
      minX = Math.min(minX, n.x);
      maxX = Math.max(maxX, n.x);
      minY = Math.min(minY, n.y);
      maxY = Math.max(maxY, n.y);
    }
    const w = Math.max(200, canvas.clientWidth);
    const h = Math.max(200, canvas.clientHeight);
    const spanX = Math.max(120, maxX - minX + 140);
    const spanY = Math.max(120, maxY - minY + 140);
    const scale = Math.max(0.25, Math.min(1.6, Math.min(w / spanX, h / spanY) * 0.88));
    camRef.current = {
      x: -(minX + maxX) / 2,
      y: -(minY + maxY) / 2,
      scale,
    };
    setTick((t) => t + 1);
  };

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => {
      if (canvas.clientWidth > 0 && canvas.clientHeight > 0) {
        fitCamera();
      }
    });
    ro.observe(canvas);
    return () => ro.disconnect();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const draw = () => {
      const dpr = window.devicePixelRatio || 1;
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
        canvas.width = Math.floor(w * dpr);
        canvas.height = Math.floor(h * dpr);
      }
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      const cam = camRef.current;
      ctx.save();
      ctx.translate(w / 2, h / 2);
      ctx.scale(cam.scale, cam.scale);
      ctx.translate(cam.x, cam.y);

      const nodes = nodesRef.current;
      const byId = new Map(nodes.map((n) => [n.id, n]));
      const qLow = filterText.trim().toLowerCase();
      const focusId = selectedNodeId || hoveredId;
      const matchesNode = (n: SimNode) =>
        (!selectedCluster || n.cluster === selectedCluster) &&
        (!qLow || `${n.id} ${n.label} ${n.cluster}`.toLowerCase().includes(qLow));

      // Cluster boundary labels (anchored cleanly above cluster minY)
      const clusterBounds = new Map<string, { x: number; minY: number; n: number }>();
      for (const n of nodes) {
        if (!matchesNode(n)) continue;
        const b = clusterBounds.get(n.cluster) ?? { x: 0, minY: Infinity, n: 0 };
        b.x += n.x;
        b.minY = Math.min(b.minY, n.y);
        b.n += 1;
        clusterBounds.set(n.cluster, b);
      }

      // Edges (track sibling edges per source+type to prevent label overlap)
      const edges: GraphEdge[] = data?.edges ?? [];
      const siblingCount = new Map<string, number>();
      const siblingIdx = new Map<string, number>();
      for (const e of edges) {
        const k = `${e.source}|${String(e.type || "").replace(/^unmapped:/, "")}`;
        siblingCount.set(k, (siblingCount.get(k) ?? 0) + 1);
      }
      for (const e of edges) {
        const src = byId.get(e.source);
        const dst = byId.get(e.target);
        if (!src || !dst) continue;
        const touchingFocus = focusId && (src.id === focusId || dst.id === focusId);
        const visiblePair = matchesNode(src) && matchesNode(dst);

        ctx.beginPath();
        if (e.graph_kind === "hierarchy" || e.graph_kind === "bridge" || String(e.type || "").replace(/^unmapped:/, "") === "DEPENDS_ON" || String(e.type || "").replace(/^unmapped:/, "") === "tests") {
          ctx.setLineDash([4, 4]);
        } else {
          ctx.setLineDash([]);
        }
        ctx.moveTo(src.x, src.y);
        ctx.lineTo(dst.x, dst.y);
        if (touchingFocus) {
          ctx.strokeStyle = "#4338ca";
          ctx.lineWidth = 2 / cam.scale;
          ctx.globalAlpha = 0.95;
        } else {
          ctx.strokeStyle =
            String(e.type || "").replace(/^unmapped:/, "") === "CONTRADICTS" || e.status === "DISPUTED"
              ? "#d97706"
              : e.graph_kind === "code"
              ? "#4f46e5"
              : "#312e81";
          ctx.lineWidth = 1.1 / cam.scale;
          ctx.globalAlpha = visiblePair ? (focusId ? 0.18 : 0.34) : 0.06;
        }
        ctx.stroke();

        // Draw crisp predicate label at midpoint on small graphs or focused edges
        if (String(e.type || "").replace(/^unmapped:/, "") && (touchingFocus || (visiblePair && nodes.length <= 36))) {
          const sk = `${e.source}|${String(e.type || "").replace(/^unmapped:/, "")}`;
          const totalSib = siblingCount.get(sk) ?? 1;
          const curSib = siblingIdx.get(sk) ?? 0;
          siblingIdx.set(sk, curSib + 1);
          // Stagger label t-position and perpendicular offset when multiple edges share source+type
          const tPos = totalSib > 1 ? 0.36 + (curSib / Math.max(1, totalSib - 1)) * 0.28 : 0.5;
          const perpShift = totalSib > 1 ? (curSib % 2 === 0 ? -12 : 12) : 0;
          const edx = dst.x - src.x;
          const edy = dst.y - src.y;
          const elen = Math.hypot(edx, edy) || 1;
          const mx = src.x + edx * tPos + (-edy / elen) * perpShift;
          const my = src.y + edy * tPos + (edx / elen) * perpShift;
          const labelText = e.status === "DISPUTED" ? `${String(e.type || "").replace(/^unmapped:/, "")} [DISPUTED]` : String(e.type || "").replace(/^unmapped:/, "");
          ctx.save();
          ctx.setLineDash([]);
          ctx.globalAlpha = touchingFocus ? 1 : 0.85;
          ctx.font = `600 ${Math.max(8.5, 9.5 / Math.max(0.85, cam.scale))}px ui-monospace, monospace`;
          const tw = ctx.measureText(labelText).width;
          ctx.fillStyle = e.status === "DISPUTED" ? "#fffbeb" : "rgba(255, 255, 255, 0.9)";
          ctx.fillRect(mx - tw / 2 - 4, my - 7, tw + 8, 13);
          ctx.fillStyle = e.status === "DISPUTED" ? "#92400e" : "#4f46e5";
          ctx.fillText(labelText, mx - tw / 2, my + 3);
          ctx.restore();
        }
      }
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;

      // Cluster tags anchored cleanly above cluster top edge
      ctx.font = `600 ${Math.max(10, 11 / cam.scale)}px ui-monospace, monospace`;
      clusterBounds.forEach((b, cname) => {
        if (b.n < 2) return;
        const cx = b.x / b.n;
        const cy = b.minY - 26;
        ctx.fillStyle = "rgba(49, 46, 129, 0.65)";
        ctx.fillText(`[${cname}]`, cx - 22, cy);
      });

      // Nodes
      for (const n of nodes) {
        const activeMatch = matchesNode(n);
        const isSelected = n.id === selectedNodeId;
        const isHovered = n.id === hoveredId;
        const radius = Math.max(5.5, Math.min(13, 5.5 + Math.sqrt(n.degree) * 1.3));
        ctx.globalAlpha = activeMatch ? 1 : 0.14;

        const fill =
          n.disputed_count > 0
            ? "#d97706"
            : n.cascade_count > 0
            ? "#b91c1c"
            : LAYER_COLORS[n.layer] ?? "#312e81";

        ctx.beginPath();
        ctx.arc(n.x, n.y, radius, 0, Math.PI * 2);
        ctx.fillStyle = isSelected ? "#4338ca" : fill;
        ctx.fill();
        ctx.lineWidth = (isSelected || isHovered ? 2.2 : 1.2) / cam.scale;
        ctx.strokeStyle = isSelected ? "#171717" : "#ffffff";
        ctx.stroke();

        // Draw signature 4 L-shaped Fresh Sky brackets around selected/hovered node
        if (isSelected || isHovered) {
          const pad = radius + 6;
          const arm = 5;
          ctx.strokeStyle = "#4338ca";
          ctx.lineWidth = 2 / cam.scale;
          ctx.beginPath();
          // TL
          ctx.moveTo(n.x - pad, n.y - pad + arm);
          ctx.lineTo(n.x - pad, n.y - pad);
          ctx.lineTo(n.x - pad + arm, n.y - pad);
          // TR
          ctx.moveTo(n.x + pad - arm, n.y - pad);
          ctx.lineTo(n.x + pad, n.y - pad);
          ctx.lineTo(n.x + pad, n.y - pad + arm);
          // BR
          ctx.moveTo(n.x + pad, n.y + pad - arm);
          ctx.lineTo(n.x + pad, n.y + pad);
          ctx.lineTo(n.x + pad - arm, n.y + pad);
          // BL
          ctx.moveTo(n.x - pad + arm, n.y + pad);
          ctx.lineTo(n.x - pad, n.y + pad);
          ctx.lineTo(n.x - pad, n.y + pad - arm);
          ctx.stroke();
        }

        const denseGraph = nodes.length > 80;
        const showLabel =
          isSelected ||
          isHovered ||
          (activeMatch && Boolean(qLow)) ||
          (activeMatch && Boolean(selectedCluster) && (!denseGraph || n.degree >= 6 || cam.scale >= 1.1)) ||
          cam.scale >= 1.25 ||
          (denseGraph ? n.degree >= 16 : n.degree >= 5);
        if (showLabel) {
          const shortLabel = denseGraph && !isSelected && !isHovered && n.label.includes("/")
            ? n.label.split("/").pop() || n.label
            : n.label;
          ctx.fillStyle = "#171717";
          ctx.font = `${isSelected ? "600" : "500"} ${Math.max(10, 11.5 / Math.max(0.85, cam.scale))}px "Space Grotesk", sans-serif`;
          ctx.fillText(shortLabel, n.x + radius + 5, n.y + 4);
        }
      }
      ctx.restore();
    };
    draw();
  });

  useEffect(() => {
    const el = canvasRef.current;
    if (!el) return;
    const handleWheel = (e: WheelEvent) => {
      e.preventDefault();
      const factor = e.deltaY < 0 ? 1.12 : 0.89;
      camRef.current.scale = Math.max(0.2, Math.min(3.5, camRef.current.scale * factor));
      setTick((t) => t + 1);
    };
    el.addEventListener("wheel", handleWheel, { passive: false });
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => setTick((t) => t + 1)) : null;
    if (ro && el.parentElement) ro.observe(el.parentElement);
    return () => {
      el.removeEventListener("wheel", handleWheel);
      ro?.disconnect();
    };
  }, []);

  const toWorld = (clientX: number, clientY: number) => {
    const canvas = canvasRef.current!;
    const rect = canvas.getBoundingClientRect();
    const cam = camRef.current;
    const x = (clientX - rect.left - rect.width / 2) / cam.scale - cam.x;
    const y = (clientY - rect.top - rect.height / 2) / cam.scale - cam.y;
    return { x, y };
  };

  const hitTest = (wx: number, wy: number): SimNode | undefined => {
    const nodes = nodesRef.current;
    for (let i = nodes.length - 1; i >= 0; i--) {
      const n = nodes[i];
      const r = Math.max(9, 7 + Math.sqrt(n.degree) * 1.4);
      if (Math.hypot(n.x - wx, n.y - wy) <= r + 4) return n;
    }
    return undefined;
  };

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100%", minHeight: 0, minWidth: 0 }}>
      <div className="graph-toolbar">
        <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8, minWidth: 0 }}>
          <div className="pill-group" role="group" aria-label="Graph data source">
            {(["unified", "memory", "code"] as GraphKind[]).map((k) => (
              <button
                key={k}
                type="button"
                className="seg-btn"
                aria-pressed={kind === k}
                onClick={() => {
                  onChangeKind(k);
                  if (k === "code" && layer !== "all" && layer !== "code") {
                    onChangeLayer("all");
                  }
                }}
              >
                {k === "unified" ? "Unified" : k === "memory" ? "Memory" : "AST Code"}
              </button>
            ))}
          </div>

          {kind !== "code" && (
            <div className="pill-group" role="group" aria-label="Layer filter">
              {["all", "code", "config", "doc", "chat"].map((l) => (
                <button key={l} type="button" className="seg-btn mono" aria-pressed={layer === l} onClick={() => onChangeLayer(l)}>
                  {l}
                </button>
              ))}
            </div>
          )}

          <button type="button" className="btn" aria-pressed={includeHistorical} onClick={onToggleHistorical}>
            {includeHistorical ? "Historical: On" : "Historical: Off"}
          </button>

          {kind !== "memory" && (
            <button type="button" className="btn" aria-pressed={includeSymbols} onClick={onToggleSymbols}>
              {includeSymbols ? "Symbols: On" : "Files Only"}
            </button>
          )}
        </div>

        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", minWidth: 0 }}>
          <input
            className="input-ctl"
            type="search"
            value={filterText}
            onChange={(e) => setFilterText(e.target.value)}
            placeholder="Filter nodes..."
            aria-label="Filter graph nodes"
            style={{ width: "min(165px, 100%)", minWidth: 110 }}
          />
          <button type="button" className="btn" onClick={fitCamera} title="Fit graph to view">
            <Maximize2 size={13} /> Fit
          </button>
        </div>
      </div>

      <div className="canvas-wrap blueprint-grid">
        <canvas
          ref={canvasRef}
          style={{ position: "absolute", inset: 0, width: "100%", height: "100%", display: "block", cursor: hoveredId ? "pointer" : "grab" }}
          onMouseDown={(e) => {
            const { x, y } = toWorld(e.clientX, e.clientY);
            const hit = hitTest(x, y);
            dragRef.current = {
              mode: hit ? "node" : "pan",
              node: hit,
              lastX: e.clientX,
              lastY: e.clientY,
              moved: false,
            };
          }}
          onMouseMove={(e) => {
            const drag = dragRef.current;
            if (!drag) {
              const { x, y } = toWorld(e.clientX, e.clientY);
              const hit = hitTest(x, y);
              if ((hit?.id ?? null) !== hoveredId) setHoveredId(hit?.id ?? null);
              return;
            }
            const dx = e.clientX - drag.lastX;
            const dy = e.clientY - drag.lastY;
            if (Math.abs(dx) + Math.abs(dy) > 2) drag.moved = true;
            drag.lastX = e.clientX;
            drag.lastY = e.clientY;
            const cam = camRef.current;
            if (drag.mode === "node" && drag.node) {
              drag.node.x += dx / cam.scale;
              drag.node.y += dy / cam.scale;
            } else {
              cam.x += dx / cam.scale;
              cam.y += dy / cam.scale;
            }
            setTick((t) => t + 1);
          }}
          onMouseUp={() => {
            const drag = dragRef.current;
            dragRef.current = null;
            if (drag && !drag.moved && drag.node) {
              onSelectNode(drag.node);
            }
          }}
        />
        <div className="canvas-hud">
          <span className="hud-chip">
            {data?.summary.truncated
              ? `${data.summary.returned_nodes ?? data.nodes.length} / ${data.summary.total_nodes} nodes (capped)`
              : `${data?.summary.total_nodes ?? 0} nodes`}
          </span>
          <span className="hud-chip">
            {data?.summary.truncated
              ? `${data.summary.returned_edges ?? data.edges.length} / ${data.summary.total_edges} edges`
              : `${data?.summary.total_edges ?? 0} edges`}
          </span>
          {data?.summary.truncated && (
            <span className="hud-chip" style={{ color: "#1d4ed8", borderColor: "#93c5fd" }} title="Showing highest-degree & disputed hub nodes to stay fast">
              Top {data.summary.max_nodes ?? 600} hubs
            </span>
          )}
          {(data?.summary.disputed_nodes ?? 0) > 0 && (
            <span className="hud-chip" style={{ color: "#92400e", borderColor: "#d97706" }}>
              {data?.summary.disputed_nodes} disputed
            </span>
          )}
        </div>
      </div>
    </div>
  );
}
