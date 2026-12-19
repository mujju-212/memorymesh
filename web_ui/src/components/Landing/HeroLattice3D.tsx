import { useEffect, useRef } from "react";

export interface HeroLattice3DProps {
  step: 0 | 1 | 2;
  className?: string;
}

type NodeTone = "sky" | "cerulean" | "deep" | "dim";

interface TopoNode {
  x: number;
  y: number;
  z: number;
  radius: number;
  tone: NodeTone;
  bracket?: boolean;
  pulse?: boolean;
  label?: string;
}

interface TopoEdge {
  a: number;
  b: number;
  tone: NodeTone;
  dashed: boolean;
  pulseFlow?: boolean;
}

interface TopologyData {
  nodes: TopoNode[];
  edges: TopoEdge[];
  cameraPitch: number;
  cameraDistance: number;
  orbitSpeed: number;
  caption: string;
}

const NODE_COUNT = 38;

function buildTopology0(): TopologyData {
  // Deterministic Capture: 3x4 Config Plane (top) + 4x4 AST Plane (bottom) + 10 scanned anchor beacons
  const nodes: TopoNode[] = [];
  const edges: TopoEdge[] = [];

  // Top Config Plane (indices 0..11)
  const topCols = 4;
  const topRows = 3;
  for (let r = 0; r < topRows; r++) {
    for (let c = 0; c < topCols; c++) {
      const idx = r * topCols + c;
      const isCorner = (r === 0 || r === topRows - 1) && (c === 0 || c === topCols - 1);
      nodes.push({
        x: (c - (topCols - 1) / 2) * 0.68,
        y: -0.58 + (r - 1) * 0.06,
        z: (r - (topRows - 1) / 2) * 0.68,
        radius: isCorner ? 5.2 : 3.6,
        tone: isCorner ? "sky" : "cerulean",
        bracket: idx === 0 || idx === 11,
        label: idx === 0 ? "pyproject.toml" : idx === 3 ? "Dockerfile" : idx === 8 ? ".env.example" : undefined,
      });
      if (c + 1 < topCols) {
        edges.push({ a: idx, b: idx + 1, tone: "cerulean", dashed: true, pulseFlow: r === 1 });
      }
      if (r + 1 < topRows) {
        edges.push({ a: idx, b: idx + topCols, tone: "cerulean", dashed: true });
      }
    }
  }

  // Bottom AST Plane (indices 12..27)
  const botCols = 4;
  const botRows = 4;
  const botOffset = 12;
  for (let r = 0; r < botRows; r++) {
    for (let c = 0; c < botCols; c++) {
      const idx = botOffset + r * botCols + c;
      const center = (r === 1 || r === 2) && (c === 1 || c === 2);
      nodes.push({
        x: (c - (botCols - 1) / 2) * 0.62,
        y: 0.52,
        z: (r - (botRows - 1) / 2) * 0.62,
        radius: center ? 4.6 : 3.1,
        tone: center ? "sky" : "deep",
        bracket: idx === botOffset + 5,
        label: idx === botOffset + 5 ? "AST 2,064 nodes" : undefined,
      });
      if (c + 1 < botCols) {
        edges.push({ a: idx, b: idx + 1, tone: "cerulean", dashed: true });
      }
      if (r + 1 < botRows) {
        edges.push({ a: idx, b: idx + botCols, tone: "cerulean", dashed: true, pulseFlow: c === 2 });
      }
    }
  }

  // Vertical deterministic mapping struts between Config Plane and AST Plane
  for (let c = 0; c < 4; c++) {
    edges.push({ a: c, b: botOffset + c, tone: "sky", dashed: true, pulseFlow: c % 2 === 0 });
    edges.push({ a: 8 + c, b: botOffset + 12 + c, tone: "cerulean", dashed: true });
  }
  edges.push({ a: 5, b: botOffset + 5, tone: "sky", dashed: false, pulseFlow: true });
  edges.push({ a: 6, b: botOffset + 6, tone: "sky", dashed: false, pulseFlow: true });

  // Remaining 10 anchor scanner nodes (indices 28..37)
  for (let i = 0; i < NODE_COUNT - 28; i++) {
    const angle = (i / 10) * Math.PI * 2;
    const rad = 1.32 + (i % 2) * 0.22;
    const y = i % 2 === 0 ? -0.18 : 0.16;
    const idx = 28 + i;
    nodes.push({
      x: Math.cos(angle) * rad,
      y,
      z: Math.sin(angle) * rad,
      radius: i % 3 === 0 ? 4.5 : 2.8,
      tone: i % 3 === 0 ? "sky" : "cerulean",
      pulse: i % 3 === 0,
    });
    const anchorTarget = i < 5 ? i * 2 : botOffset + (i - 5) * 3;
    edges.push({ a: idx, b: Math.min(27, anchorTarget), tone: "sky", dashed: true, pulseFlow: i % 2 === 0 });
  }

  return {
    nodes,
    edges,
    cameraPitch: 0.36,
    cameraDistance: 4.35,
    orbitSpeed: 0.22,
    caption: "01 · CONFIG + AST LATTICE (0 LLM TOKENS)",
  };
}

function buildTopology1(): TopologyData {
  // 5-Gate Bi-Temporal Replay: Icosahedron trust core (0..11) + Core center (12)
  // + Historical plane left (13..24) + Active plane right (25..37)
  const nodes: TopoNode[] = [];
  const edges: TopoEdge[] = [];

  const phi = (1 + Math.sqrt(5)) / 2;
  const rawIco: [number, number, number][] = [
    [-1, phi, 0],
    [1, phi, 0],
    [-1, -phi, 0],
    [1, -phi, 0],
    [0, -1, phi],
    [0, 1, phi],
    [0, -1, -phi],
    [0, 1, -phi],
    [phi, 0, -1],
    [phi, 0, 1],
    [-phi, 0, -1],
    [-phi, 0, 1],
  ];

  const icoRadius = 0.72;
  const icoVerts = rawIco.map(([x, y, z]) => {
    const len = Math.hypot(x, y, z);
    return [(x / len) * icoRadius, (y / len) * icoRadius, (z / len) * icoRadius] as const;
  });

  icoVerts.forEach(([x, y, z], i) => {
    nodes.push({
      x,
      y,
      z,
      radius: 4.1,
      tone: i % 2 === 0 ? "sky" : "cerulean",
      bracket: i === 1 || i === 5,
    });
  });

  // 30 true icosahedron edges
  for (let i = 0; i < 12; i++) {
    for (let j = i + 1; j < 12; j++) {
      const dx = icoVerts[i][0] - icoVerts[j][0];
      const dy = icoVerts[i][1] - icoVerts[j][1];
      const dz = icoVerts[i][2] - icoVerts[j][2];
      if (Math.hypot(dx, dy, dz) < icoRadius * 1.18) {
        edges.push({ a: i, b: j, tone: "sky", dashed: true, pulseFlow: (i + j) % 5 === 0 });
      }
    }
  }

  // Central trust anchor (index 12)
  nodes.push({
    x: 0,
    y: 0,
    z: 0,
    radius: 7.4,
    tone: "deep",
    bracket: true,
    pulse: true,
    label: "5-GATE CORE",
  });

  // Left converging HISTORICAL plane (indices 13..24 -> 12 nodes in 3x4 arc)
  for (let i = 0; i < 12; i++) {
    const row = Math.floor(i / 4) - 1;
    const col = (i % 4) - 1.5;
    const idx = 13 + i;
    nodes.push({
      x: -1.48 + col * 0.14,
      y: row * 0.48,
      z: col * 0.44,
      radius: 3.1,
      tone: "dim",
      label: i === 1 ? "HISTORICAL (t₀)" : undefined,
    });
    if (i % 4 < 3) edges.push({ a: idx, b: idx + 1, tone: "dim", dashed: true });
    if (i + 4 < 12) edges.push({ a: idx, b: idx + 4, tone: "dim", dashed: true });
    if (i % 3 === 1) {
      edges.push({ a: idx, b: 12, tone: "dim", dashed: true, pulseFlow: true });
    }
  }

  // Right converging ACTIVE plane (indices 25..37 -> 13 nodes)
  for (let i = 0; i < 13; i++) {
    const row = Math.floor(i / 4) - 1;
    const col = (i % 4) - 1.5;
    const idx = 25 + i;
    const isLead = i === 5 || i === 12;
    nodes.push({
      x: 1.46 - (i === 12 ? 0.18 : col * 0.14),
      y: i === 12 ? 0 : row * 0.48,
      z: i === 12 ? 0 : col * 0.44,
      radius: isLead ? 5.2 : 3.8,
      tone: isLead ? "sky" : "cerulean",
      bracket: i === 5,
      pulse: i === 12,
      label: i === 1 ? "ACTIVE (t₁)" : undefined,
    });
    if (i < 12) {
      if (i % 4 < 3) edges.push({ a: idx, b: idx + 1, tone: "sky", dashed: true });
      if (i + 4 < 12) edges.push({ a: idx, b: idx + 4, tone: "sky", dashed: true });
    }
    if (i % 2 === 0 && i < 12) {
      edges.push({ a: 12, b: idx, tone: "sky", dashed: false, pulseFlow: true });
    }
  }
  edges.push({ a: 12, b: 37, tone: "sky", dashed: false, pulseFlow: true });

  return {
    nodes,
    edges,
    cameraPitch: 0.24,
    cameraDistance: 4.55,
    orbitSpeed: 0.28,
    caption: "Bi-Temporal Replay — Superseded Facts Archived",
  };
}

function buildTopology2(): TopologyData {
  // Drift & Blast-Radius Impact: Central pulsing drift hub + inner direct shell + outer Fibonacci sphere transitive reverse importers
  const nodes: TopoNode[] = [];
  const edges: TopoEdge[] = [];

  // Index 0: Central Drift / Target Hub
  nodes.push({
    x: 0,
    y: -0.04,
    z: 0,
    radius: 8.2,
    tone: "sky",
    bracket: true,
    pulse: true,
    label: "DRIFT HUB · auth/utils.py",
  });

  // Inner Direct Importers Shell (indices 1..12 -> 12 nodes)
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < 12; i++) {
    const y = 1 - (i / 11) * 2;
    const rSlice = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = goldenAngle * i;
    const rad = 0.86;
    const idx = 1 + i;
    nodes.push({
      x: Math.cos(theta) * rSlice * rad,
      y: y * rad * 0.85,
      z: Math.sin(theta) * rSlice * rad,
      radius: 4.7,
      tone: i % 3 === 0 ? "sky" : "deep",
      bracket: i === 2 || i === 7,
      label: i === 2 ? "41 direct" : undefined,
    });
    edges.push({ a: 0, b: idx, tone: "sky", dashed: false, pulseFlow: true });
    if (i > 0) {
      edges.push({ a: idx, b: 1 + ((i + 3) % 12), tone: "cerulean", dashed: true });
    }
  }

  // Outer Transitive Reverse Importers & Tests (indices 13..37 -> 25 nodes)
  const outerCount = NODE_COUNT - 13;
  for (let i = 0; i < outerCount; i++) {
    const y = 1 - (i / (outerCount - 1)) * 2;
    const rSlice = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = goldenAngle * (i + 12);
    const rad = 1.48 + (i % 3) * 0.14;
    const idx = 13 + i;
    const isHighlighted = i % 2 === 0;
    nodes.push({
      x: Math.cos(theta) * rSlice * rad,
      y: y * rad * 0.82,
      z: Math.sin(theta) * rSlice * rad,
      radius: isHighlighted ? 4.0 : 2.9,
      tone: isHighlighted ? "sky" : "cerulean",
      pulse: i === 4 || i === 16,
      label: i === 4 ? "69 transitive · 5 tests" : undefined,
    });
    const parent = 1 + (i % 12);
    edges.push({
      a: parent,
      b: idx,
      tone: isHighlighted ? "sky" : "cerulean",
      dashed: true,
      pulseFlow: isHighlighted,
    });
    if (i % 4 === 0 && i + 1 < outerCount) {
      edges.push({ a: idx, b: idx + 1, tone: "cerulean", dashed: true });
    }
  }

  return {
    nodes,
    edges,
    cameraPitch: 0.28,
    cameraDistance: 4.65,
    orbitSpeed: 0.32,
    caption: "03 · BLAST-RADIUS CONSTELLATION (1.43s IMPACT)",
  };
}

const TOPOLOGIES: readonly [TopologyData, TopologyData, TopologyData] = [
  buildTopology0(),
  buildTopology1(),
  buildTopology2(),
];

function toneColor(tone: NodeTone, alpha: number): string {
  switch (tone) {
    case "sky":
      return `rgba(0, 168, 232, ${alpha.toFixed(3)})`;
    case "cerulean":
      return `rgba(0, 126, 167, ${alpha.toFixed(3)})`;
    case "deep":
      return `rgba(0, 52, 89, ${alpha.toFixed(3)})`;
    case "dim":
      return `rgba(0, 23, 31, ${(alpha * 0.42).toFixed(3)})`;
  }
}

export function HeroLattice3D({ step, className }: HeroLattice3DProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const stepRef = useRef<0 | 1 | 2>(step);
  const redrawRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    stepRef.current = step;
    redrawRef.current?.();
  }, [step]);

  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    const motionQuery = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    let reducedMotion = motionQuery?.matches ?? false;
    let isVisible = true;
    let width = Math.max(1, container.clientWidth);
    let height = Math.max(1, container.clientHeight);
    let rafId = 0;

    // Live interpolated 3D node positions
    const initial = TOPOLOGIES[stepRef.current];
    const currentPositions = initial.nodes.map((n) => ({ x: n.x, y: n.y, z: n.z, r: n.radius }));
    let currentPitch = initial.cameraPitch;
    let currentDist = initial.cameraDistance;
    let pointerX = 0;
    let pointerY = 0;
    let smoothPtrX = 0;
    let smoothPtrY = 0;
    let orbitAngle = 0.42;
    let lastTime = performance.now();

    // Per-topology edge cross-fade weights [w0, w1, w2]
    const topoWeights: [number, number, number] = [
      stepRef.current === 0 ? 1 : 0,
      stepRef.current === 1 ? 1 : 0,
      stepRef.current === 2 ? 1 : 0,
    ];

    const syncCanvasSize = () => {
      width = Math.max(1, container.clientWidth);
      height = Math.max(1, container.clientHeight);
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const targetW = Math.round(width * dpr);
      const targetH = Math.round(height * dpr);
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };

    const drawBrackets = (x: number, y: number, r: number, color: string) => {
      const pad = r + 5;
      const arm = 5;
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(x - pad, y - pad + arm);
      ctx.lineTo(x - pad, y - pad);
      ctx.lineTo(x - pad + arm, y - pad);

      ctx.moveTo(x + pad - arm, y - pad);
      ctx.lineTo(x + pad, y - pad);
      ctx.lineTo(x + pad, y - pad + arm);

      ctx.moveTo(x + pad, y + pad - arm);
      ctx.lineTo(x + pad, y + pad);
      ctx.lineTo(x + pad - arm, y + pad);

      ctx.moveTo(x - pad + arm, y + pad);
      ctx.lineTo(x - pad, y + pad);
      ctx.lineTo(x - pad, y + pad - arm);
      ctx.stroke();
    };

    const renderFrame = (now: number) => {
      const dt = Math.min(0.05, (now - lastTime) / 1000);
      lastTime = now;
      const activeIdx = stepRef.current;
      const targetTopo = TOPOLOGIES[activeIdx];
      const tSec = reducedMotion ? 1.5 : now * 0.001;

      const lerpAlpha = reducedMotion ? 1 : 1 - Math.exp(-dt * 5.6);
      const ptrAlpha = reducedMotion ? 1 : 1 - Math.exp(-dt * 7.5);

      for (let i = 0; i < NODE_COUNT; i++) {
        const tgt = targetTopo.nodes[i];
        const cur = currentPositions[i];
        cur.x += (tgt.x - cur.x) * lerpAlpha;
        cur.y += (tgt.y - cur.y) * lerpAlpha;
        cur.z += (tgt.z - cur.z) * lerpAlpha;
        cur.r += (tgt.radius - cur.r) * lerpAlpha;
      }

      for (let k = 0; k < 3; k++) {
        const goal = k === activeIdx ? 1 : 0;
        topoWeights[k] += (goal - topoWeights[k]) * lerpAlpha;
      }

      currentPitch += (targetTopo.cameraPitch - currentPitch) * lerpAlpha;
      currentDist += (targetTopo.cameraDistance - currentDist) * lerpAlpha;
      smoothPtrX += (pointerX - smoothPtrX) * ptrAlpha;
      smoothPtrY += (pointerY - smoothPtrY) * ptrAlpha;

      if (!reducedMotion) {
        orbitAngle += dt * targetTopo.orbitSpeed;
      }

      ctx.clearRect(0, 0, width, height);

      // Subtle architectural blueprint dot-matrix + crosshair backdrop
      ctx.save();
      ctx.fillStyle = "rgba(0, 52, 89, 0.1)";
      const gridStep = 28;
      for (let gx = (width % gridStep) * 0.5; gx < width; gx += gridStep) {
        for (let gy = (height % gridStep) * 0.5; gy < height; gy += gridStep) {
          ctx.fillRect(gx - 0.6, gy - 0.6, 1.2, 1.2);
        }
      }
      ctx.restore();

      const yaw = orbitAngle + smoothPtrX * 0.34;
      const pitch = currentPitch + smoothPtrY * 0.24;
      const cosY = Math.cos(yaw);
      const sinY = Math.sin(yaw);
      const cosX = Math.cos(pitch);
      const sinX = Math.sin(pitch);

      const cx = width * 0.5;
      const cy = height * 0.5;
      const focal = Math.min(width, height) * 0.92;

      const projected = currentPositions.map((p, idx) => {
        // Gentle orbital breathing in Z/Y when motion is enabled
        const microFloat = reducedMotion ? 0 : Math.sin(tSec * 1.4 + idx * 0.65) * 0.025;
        const px = p.x;
        const py = p.y + microFloat;
        const pz = p.z;

        const rx = px * cosY - pz * sinY;
        const rz0 = px * sinY + pz * cosY;
        const ry = py * cosX - rz0 * sinX;
        const rz = py * sinX + rz0 * cosX + currentDist;

        const safeZ = Math.max(0.8, rz);
        const scale = focal / safeZ;
        return {
          idx,
          sx: cx + rx * scale,
          sy: cy + ry * scale,
          z: rz,
          scale,
          radius: p.r * (0.72 + scale / focal * 0.95),
          depthFade: Math.max(0.24, Math.min(1, 1.38 - rz * 0.16)),
        };
      });

      // Draw active & cross-fading edges sorted back-to-front
      interface DrawEdge {
        a: number;
        b: number;
        weight: number;
        edge: TopoEdge;
        avgZ: number;
      }
      const edgesToDraw: DrawEdge[] = [];
      for (let k = 0; k < 3; k++) {
        const w = topoWeights[k];
        if (w < 0.03) continue;
        const tEdges = TOPOLOGIES[k].edges;
        for (let i = 0; i < tEdges.length; i++) {
          const e = tEdges[i];
          edgesToDraw.push({
            a: e.a,
            b: e.b,
            weight: w,
            edge: e,
            avgZ: (projected[e.a].z + projected[e.b].z) * 0.5,
          });
        }
      }
      edgesToDraw.sort((u, v) => v.avgZ - u.avgZ);

      for (let i = 0; i < edgesToDraw.length; i++) {
        const item = edgesToDraw[i];
        const pa = projected[item.a];
        const pb = projected[item.b];
        const depthAlpha = Math.min(pa.depthFade, pb.depthFade);
        const alpha = item.weight * depthAlpha * (item.edge.tone === "sky" ? 0.66 : 0.42);

        ctx.save();
        ctx.beginPath();
        if (item.edge.dashed) {
          ctx.setLineDash([4, 4]);
          if (!reducedMotion) {
            ctx.lineDashOffset = -tSec * 14;
          }
        }
        ctx.moveTo(pa.sx, pa.sy);
        ctx.lineTo(pb.sx, pb.sy);
        ctx.strokeStyle = toneColor(item.edge.tone, alpha);
        ctx.lineWidth = item.edge.tone === "sky" ? 1.45 : 1.05;
        ctx.stroke();

        // Traveling signal packet along key edges
        if (item.edge.pulseFlow && item.weight > 0.45 && !reducedMotion) {
          const prog = (tSec * 0.48 + (item.a * 0.17 + item.b * 0.11)) % 1;
          const px = pa.sx + (pb.sx - pa.sx) * prog;
          const py = pa.sy + (pb.sy - pa.sy) * prog;
          ctx.beginPath();
          ctx.arc(px, py, 2.2, 0, Math.PI * 2);
          ctx.fillStyle = toneColor(item.edge.tone === "dim" ? "cerulean" : "sky", item.weight * 0.9);
          ctx.fill();
        }
        ctx.restore();
      }

      // Draw projected nodes sorted back-to-front
      const sortedNodes = [...projected].sort((u, v) => v.z - u.z);
      for (let i = 0; i < sortedNodes.length; i++) {
        const pn = sortedNodes[i];
        const meta = targetTopo.nodes[pn.idx];
        const alpha = pn.depthFade;

        if (meta.pulse && !reducedMotion) {
          const ringT = (tSec * 0.9 + pn.idx * 0.3) % 1;
          ctx.beginPath();
          ctx.arc(pn.sx, pn.sy, pn.radius + ringT * 14, 0, Math.PI * 2);
          ctx.strokeStyle = toneColor("sky", (1 - ringT) * 0.48);
          ctx.lineWidth = 1.25;
          ctx.stroke();
        }

        ctx.beginPath();
        ctx.arc(pn.sx, pn.sy, pn.radius, 0, Math.PI * 2);
        if (meta.tone === "sky") {
          ctx.fillStyle = `rgba(0, 168, 232, ${alpha.toFixed(3)})`;
          ctx.fill();
          ctx.lineWidth = 1.5;
          ctx.strokeStyle = `rgba(255, 255, 255, ${Math.min(1, alpha + 0.15).toFixed(3)})`;
          ctx.stroke();
        } else if (meta.tone === "deep") {
          ctx.fillStyle = `rgba(0, 52, 89, ${alpha.toFixed(3)})`;
          ctx.fill();
          ctx.lineWidth = 1.5;
          ctx.strokeStyle = `rgba(0, 168, 232, ${(alpha * 0.85).toFixed(3)})`;
          ctx.stroke();
        } else if (meta.tone === "cerulean") {
          ctx.fillStyle = "#ffffff";
          ctx.fill();
          ctx.lineWidth = 1.6;
          ctx.strokeStyle = `rgba(0, 126, 167, ${alpha.toFixed(3)})`;
          ctx.stroke();
        } else {
          ctx.fillStyle = `rgba(244, 250, 254, ${(alpha * 0.85).toFixed(3)})`;
          ctx.fill();
          ctx.lineWidth = 1.1;
          ctx.strokeStyle = `rgba(0, 23, 31, ${(alpha * 0.28).toFixed(3)})`;
          ctx.stroke();
        }

        if (meta.bracket && alpha > 0.45) {
          drawBrackets(pn.sx, pn.sy, pn.radius, toneColor("sky", Math.min(0.95, alpha)));
        }

        if (meta.label && alpha > 0.42) {
          ctx.save();
          ctx.font = '600 10px "Geist Mono", "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
          const textW = ctx.measureText(meta.label).width;
          const lx = Math.max(8, Math.min(width - textW - 14, pn.sx - textW * 0.5));
          const ly = Math.max(20, Math.min(height - 32, pn.sy - pn.radius - 11));
          ctx.fillStyle = "rgba(255, 255, 255, 0.86)";
          ctx.fillRect(lx - 5, ly - 10, textW + 10, 14);
          ctx.strokeStyle = "rgba(0, 126, 167, 0.3)";
          ctx.lineWidth = 1;
          ctx.strokeRect(lx - 5, ly - 10, textW + 10, 14);
          ctx.fillStyle = meta.tone === "dim" ? "rgba(0, 23, 31, 0.56)" : "#00171f";
          ctx.textAlign = "left";
          ctx.fillText(meta.label, lx, ly);
          ctx.restore();
        }
      }

      // Subtle viewport caption tag in bottom-left
      ctx.save();
      ctx.font = '600 10px "Geist Mono", "JetBrains Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';
      ctx.fillStyle = "rgba(0, 52, 89, 0.68)";
      ctx.textAlign = "left";
      ctx.fillText(targetTopo.caption, 14, height - 12);
      ctx.restore();

      const stillInterpolating =
        !reducedMotion &&
        (Math.abs(topoWeights[activeIdx] - 1) > 0.005 ||
          Math.abs(smoothPtrX - pointerX) > 0.005 ||
          Math.abs(smoothPtrY - pointerY) > 0.005);

      if ((!reducedMotion || stillInterpolating) && isVisible && !document.hidden) {
        rafId = requestAnimationFrame(renderFrame);
      } else {
        rafId = 0;
      }
    };

    const ensureLoop = () => {
      if (!rafId && isVisible && !document.hidden) {
        lastTime = performance.now();
        rafId = requestAnimationFrame(renderFrame);
      }
    };

    redrawRef.current = () => {
      if (reducedMotion) {
        renderFrame(performance.now());
      } else {
        ensureLoop();
      }
    };

    syncCanvasSize();
    ensureLoop();

    const onPointerMove = (e: PointerEvent) => {
      const rect = container.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      pointerX = ((e.clientX - rect.left) / rect.width - 0.5) * 2;
      pointerY = ((e.clientY - rect.top) / rect.height - 0.5) * 2;
      if (reducedMotion) renderFrame(performance.now());
    };

    const onPointerLeave = () => {
      pointerX = 0;
      pointerY = 0;
      if (reducedMotion) renderFrame(performance.now());
    };

    container.addEventListener("pointermove", onPointerMove);
    container.addEventListener("pointerleave", onPointerLeave);

    const resizeObserver = new ResizeObserver(() => {
      syncCanvasSize();
      if (reducedMotion) renderFrame(performance.now());
    });
    resizeObserver.observe(container);

    const intersectionObserver = new IntersectionObserver(
      (entries) => {
        isVisible = entries[0]?.isIntersecting ?? true;
        if (isVisible && !reducedMotion) ensureLoop();
      },
      { threshold: 0.05 }
    );
    intersectionObserver.observe(container);

    const handleVisibility = () => {
      if (!document.hidden && isVisible && !reducedMotion) ensureLoop();
    };
    document.addEventListener("visibilitychange", handleVisibility);

    const handleMotionChange = (e: MediaQueryListEvent) => {
      reducedMotion = e.matches;
      if (reducedMotion && rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
        renderFrame(performance.now());
      } else if (!reducedMotion) {
        ensureLoop();
      }
    };
    motionQuery?.addEventListener?.("change", handleMotionChange);

    return () => {
      redrawRef.current = null;
      if (rafId) cancelAnimationFrame(rafId);
      container.removeEventListener("pointermove", onPointerMove);
      container.removeEventListener("pointerleave", onPointerLeave);
      resizeObserver.disconnect();
      intersectionObserver.disconnect();
      document.removeEventListener("visibilitychange", handleVisibility);
      motionQuery?.removeEventListener?.("change", handleMotionChange);
    };
  }, []);

  return (
    <div
      ref={containerRef}
      className={className}
      style={{
        position: "relative",
        width: "100%",
        height: "100%",
        minHeight: 330,
        overflow: "hidden",
        background: "linear-gradient(180deg, #f4fafe 0%, #ffffff 100%)",
      }}
    >
      <canvas
        ref={canvasRef}
        role="img"
        aria-label={`Interactive 3D MemoryMesh architecture lattice for step ${step + 1}`}
        style={{
          width: "100%",
          height: "100%",
          display: "block",
          cursor: "grab",
        }}
      />
    </div>
  );
}
