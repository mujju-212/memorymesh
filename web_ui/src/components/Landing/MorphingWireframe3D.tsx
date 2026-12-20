import { useEffect, useRef } from "react";

type Vec3 = [number, number, number];
type Segment = [Vec3, Vec3, boolean?]; // [start, end, accent?]

export interface MorphingWireframe3DProps {
  activeStep: number;
}

const STEP_LABELS = [
  { tag: "01 · DUAL-LAYER INGEST", sub: "Beliefs + Repo · Drag" },
  { tag: "02 · BI-TEMPORAL ENGINE", sub: "Valid × Recorded · Drag" },
  { tag: "03 · MCP PROOF CORE", sub: "13 Core · 26 Full MCP · Drag" },
];

function subdivideEdge(a: Vec3, b: Vec3, parts: number, accent = false): Segment[] {
  const segs: Segment[] = [];
  for (let i = 0; i < parts; i++) {
    const t0 = i / parts;
    const t1 = (i + 1) / parts;
    segs.push([
      [a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0, a[2] + (b[2] - a[2]) * t0],
      [a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1, a[2] + (b[2] - a[2]) * t1],
      accent,
    ]);
  }
  return segs;
}

function rotX(p: Vec3, a: number): Vec3 {
  const c = Math.cos(a), s = Math.sin(a);
  return [p[0], p[1] * c - p[2] * s, p[1] * s + p[2] * c];
}

function rotZ(p: Vec3, a: number): Vec3 {
  const c = Math.cos(a), s = Math.sin(a);
  return [p[0] * c - p[1] * s, p[0] * s + p[1] * c, p[2]];
}

/** Step 0: Dual-Layer Hexagonal Knowledge Prism (Conversations + Codebase unified) */
function buildBiLayerHexPrism(): Segment[] {
  const segs: Segment[] = [];
  const rOuter = 1.02;
  const rInner = 0.46;
  const yTop = 0.56;
  const yBot = -0.56;
  const topHex: Vec3[] = [];
  const botHex: Vec3[] = [];
  const midHex: Vec3[] = [];

  for (let i = 0; i < 6; i++) {
    const a = (i / 6) * Math.PI * 2 + Math.PI / 6;
    topHex.push([Math.cos(a) * rOuter, yTop, Math.sin(a) * rOuter]);
    botHex.push([Math.cos(a) * rOuter, yBot, Math.sin(a) * rOuter]);
    midHex.push([Math.cos(a + Math.PI / 6) * rInner, 0, Math.sin(a + Math.PI / 6) * rInner]);
  }

  const apexTop: Vec3 = [0, 1.02, 0];
  const apexBot: Vec3 = [0, -1.02, 0];

  for (let i = 0; i < 6; i++) {
    const next = (i + 1) % 6;
    // Upper & lower hexagonal rims
    segs.push(...subdivideEdge(topHex[i], topHex[next], 2, false));
    segs.push(...subdivideEdge(botHex[i], botHex[next], 2, false));
    // Vertical provenance struts
    segs.push(...subdivideEdge(topHex[i], botHex[i], 2, false));
    // Inner convergence ring (cobalt accent)
    segs.push([midHex[i], midHex[next], true]);
    // Diagonal provenance links from upper/lower rims into core
    segs.push([topHex[i], midHex[i], true]);
    segs.push([botHex[i], midHex[i], false]);
    // Crown & nadir convergence rays
    segs.push([apexTop, topHex[i], false]);
    segs.push([apexBot, botHex[i], false]);
  }
  // Central vertical spine
  segs.push(...subdivideEdge(apexBot, apexTop, 3, true));
  return segs;
}

/** Step 1: Concentric Bi-Temporal Chrono-Rings / Astrolabe (Valid Time × Recorded Time × Conflict Core) */
function buildTemporalAstrolabe(): Segment[] {
  const segs: Segment[] = [];
  const ringSteps = 28;

  const addRing = (radius: number, rx: number, rz: number, accent: boolean, ticks: boolean) => {
    const pts: Vec3[] = [];
    for (let i = 0; i < ringSteps; i++) {
      const a = (i / ringSteps) * Math.PI * 2;
      const p = rotZ(rotX([Math.cos(a) * radius, 0, Math.sin(a) * radius], rx), rz);
      pts.push(p);
    }
    for (let i = 0; i < ringSteps; i++) {
      segs.push([pts[i], pts[(i + 1) % ringSteps], accent]);
      if (ticks && i % 4 === 0) {
        const a = (i / ringSteps) * Math.PI * 2;
        const inner = rotZ(rotX([Math.cos(a) * (radius - 0.14), 0, Math.sin(a) * (radius - 0.14)], rx), rz);
        segs.push([inner, pts[i], true]);
      }
    }
  };

  // Three interlocking temporal planes
  addRing(1.06, 0.22, 0.0, false, true);       // Valid-time equatorial ring with ticks
  addRing(0.94, Math.PI / 2.35, 0.35, true, false); // Recorded-time meridian ring (cobalt)
  addRing(0.82, -Math.PI / 2.6, -0.55, false, false); // Authority-ladder plane

  // Suspended central conflict octahedron
  const c = 0.42;
  const core: Vec3[] = [
    [0, c, 0], [0, -c, 0],
    [c, 0, 0], [-c, 0, 0],
    [0, 0, c], [0, 0, -c],
  ];
  const eq = [2, 4, 3, 5];
  for (let i = 0; i < 4; i++) {
    const a = eq[i];
    const b = eq[(i + 1) % 4];
    segs.push([core[0], core[a], true]);
    segs.push([core[1], core[a], false]);
    segs.push([core[a], core[b], true]);
  }
  return segs;
}

/** Step 2: Multi-Agent Stella Octangula Proof Core + Orbiting MCP Satellites */
function buildMultiAgentProofCore(): Segment[] {
  const segs: Segment[] = [];
  const s = 0.68;

  // Dual interlocking tetrahedra (verified proof core)
  const tetA: Vec3[] = [
    [s, s, s], [s, -s, -s], [-s, s, -s], [-s, -s, s],
  ];
  const tetB: Vec3[] = [
    [-s, -s, -s], [-s, s, s], [s, -s, s], [s, s, -s],
  ];
  const tetEdges: [number, number][] = [
    [0, 1], [0, 2], [0, 3], [1, 2], [1, 3], [2, 3],
  ];

  for (const [i, j] of tetEdges) {
    segs.push(...subdivideEdge(tetA[i], tetA[j], 2, true));
    segs.push(...subdivideEdge(tetB[i], tetB[j], 2, false));
  }

  // 6 orbiting MCP agent nodes along cardinal axes with proof rays to origin
  const rOrbit = 1.08;
  const d = 0.14;
  const agents: Vec3[] = [
    [rOrbit, 0, 0], [-rOrbit, 0, 0],
    [0, rOrbit, 0], [0, -rOrbit, 0],
    [0, 0, rOrbit], [0, 0, -rOrbit],
  ];
  const origin: Vec3 = [0, 0, 0];

  for (const ag of agents) {
    // Proof ray from core to agent
    segs.push(...subdivideEdge(origin, ag, 2, true));
    // Small architectural diamond around each agent node
    const p1: Vec3 = [ag[0] + d, ag[1], ag[2]];
    const p2: Vec3 = [ag[0] - d, ag[1], ag[2]];
    const p3: Vec3 = [ag[0], ag[1] + d, ag[2]];
    const p4: Vec3 = [ag[0], ag[1] - d, ag[2]];
    segs.push([p1, p3, false], [p3, p2, false], [p2, p4, false], [p4, p1, false]);
  }

  // Subtle outer orbital meridian connecting the agent ring
  const ringPts = 20;
  for (let i = 0; i < ringPts; i++) {
    const a0 = (i / ringPts) * Math.PI * 2;
    const a1 = ((i + 1) / ringPts) * Math.PI * 2;
    segs.push([
      [Math.cos(a0) * rOrbit, 0, Math.sin(a0) * rOrbit],
      [Math.cos(a1) * rOrbit, 0, Math.sin(a1) * rOrbit],
      false,
    ]);
  }
  return segs;
}

function normalizeSegments(list: Segment[], targetCount: number): Segment[] {
  const out = list.slice();
  let idx = 0;
  while (out.length < targetCount) {
    const seg = out[idx % list.length];
    const mid: Vec3 = [
      (seg[0][0] + seg[1][0]) * 0.5,
      (seg[0][1] + seg[1][1]) * 0.5,
      (seg[0][2] + seg[1][2]) * 0.5,
    ];
    out[idx % list.length] = [seg[0], mid, seg[2]];
    out.push([mid, seg[1], seg[2]]);
    idx++;
  }
  return out.slice(0, targetCount);
}

const RAW_SHAPES = [buildBiLayerHexPrism(), buildTemporalAstrolabe(), buildMultiAgentProofCore()];
const SEG_COUNT = Math.max(...RAW_SHAPES.map((s) => s.length));
const SHAPES = RAW_SHAPES.map((s) => normalizeSegments(s, SEG_COUNT));

function easeInOutCubic(t: number): number {
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
}

function rotatePoint(p: Vec3, rx: number, ry: number): Vec3 {
  const cosY = Math.cos(ry);
  const sinY = Math.sin(ry);
  const x1 = p[0] * cosY + p[2] * sinY;
  const z1 = -p[0] * sinY + p[2] * cosY;
  const cosX = Math.cos(rx);
  const sinX = Math.sin(rx);
  return [x1, p[1] * cosX - z1 * sinX, p[1] * sinX + z1 * cosX];
}

function projectPoint(p: Vec3, scale: number, cx: number, cy: number): Vec3 {
  const dist = 4.9;
  const f = (dist / Math.max(0.5, dist - p[2])) * scale;
  return [cx + p[0] * f, cy - p[1] * f, p[2]];
}

export function MorphingWireframe3D({ activeStep }: MorphingWireframe3DProps) {
  const gboxRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const redrawRef = useRef<(() => void) | null>(null);
  const morphRef = useRef<{
    currentIdx: number;
    from: Segment[];
    to: Segment[];
    progress: number;
    startTime: number;
  }>({
    currentIdx: 0,
    from: SHAPES[0].map((s) => [[...s[0]], [...s[1]], s[2]]),
    to: SHAPES[0],
    progress: 1,
    startTime: 0,
  });

  // Trigger smooth 3D morph whenever activeStep changes
  useEffect(() => {
    const targetIdx = Math.max(0, Math.min(SHAPES.length - 1, activeStep));
    const st = morphRef.current;
    if (targetIdx === st.currentIdx) return;

    const easedNow = easeInOutCubic(Math.min(1, st.progress));
    const snapshot: Segment[] = new Array(SEG_COUNT);
    for (let i = 0; i < SEG_COUNT; i++) {
      const a0 = st.from[i][0];
      const a1 = st.from[i][1];
      const b0 = st.to[i][0];
      const b1 = st.to[i][1];
      snapshot[i] = [
        [a0[0] + (b0[0] - a0[0]) * easedNow, a0[1] + (b0[1] - a0[1]) * easedNow, a0[2] + (b0[2] - a0[2]) * easedNow],
        [a1[0] + (b1[0] - a1[0]) * easedNow, a1[1] + (b1[1] - a1[1]) * easedNow, a1[2] + (b1[2] - a1[2]) * easedNow],
        st.to[i][2],
      ];
    }

    st.from = snapshot;
    st.to = SHAPES[targetIdx];
    st.currentIdx = targetIdx;
    st.progress = 0;
    st.startTime = performance.now();
    if (window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      st.progress = 1;
      redrawRef.current?.();
    }
  }, [activeStep]);

  useEffect(() => {
    const gbox = gboxRef.current;
    const canvas = canvasRef.current;
    if (!gbox || !canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;

    let width = 420;
    let height = 360;
    let visible = true;
    const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    let reducedMotion = motionQuery.matches;
    let rotY = 0.48;
    let rotX = 0.34;
    let velY = 0;
    let velX = 0;
    let hoverTargetX = 0;
    let hoverTargetY = 0;
    let hoverX = 0;
    let hoverY = 0;
    let pointerActive = false;
    let pointerScreenX = -9999;
    let pointerScreenY = -9999;
    let isDragging = false;
    let dragLastX = 0;
    let dragLastY = 0;
    let lastTime = performance.now();
    let rafId = 0;

    const resize = () => {
      const rect = gbox.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      width = rect.width >= 20 ? rect.width : 420;
      height = rect.height >= 20 ? rect.height : 360;
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      redrawRef.current?.();
    };

    const onPointerDown = (e: PointerEvent) => {
      isDragging = true;
      gbox.classList.add("dragging");
      dragLastX = e.clientX;
      dragLastY = e.clientY;
      velX = 0;
      velY = 0;
      try { gbox.setPointerCapture(e.pointerId); } catch { /* noop */ }
    };

    const onPointerMove = (e: PointerEvent) => {
      const rect = gbox.getBoundingClientRect();
      pointerActive = true;
      pointerScreenX = e.clientX - rect.left;
      pointerScreenY = e.clientY - rect.top;
      hoverTargetY = ((pointerScreenX / Math.max(1, rect.width)) * 2 - 1) * 0.32;
      hoverTargetX = -((pointerScreenY / Math.max(1, rect.height)) * 2 - 1) * 0.24;

      if (isDragging) {
        const dx = e.clientX - dragLastX;
        const dy = e.clientY - dragLastY;
        dragLastX = e.clientX;
        dragLastY = e.clientY;
        const dRY = dx * 0.0085;
        const dRX = dy * 0.0085;
        rotY += dRY;
        rotX = Math.max(-1.35, Math.min(1.35, rotX + dRX));
        velY = dRY * 18;
        velX = dRX * 18;
      }
      if (reducedMotion) redrawRef.current?.();
    };

    const endDrag = (e?: PointerEvent) => {
      if (!isDragging) return;
      isDragging = false;
      gbox.classList.remove("dragging");
      if (e) {
        try { gbox.releasePointerCapture(e.pointerId); } catch { /* noop */ }
      }
    };

    const onPointerLeave = () => {
      pointerActive = false;
      hoverTargetX = 0;
      hoverTargetY = 0;
    };

    const onKeyDown = (event: KeyboardEvent) => {
      const amount = 0.12;
      if (event.key === "ArrowLeft") rotY -= amount;
      else if (event.key === "ArrowRight") rotY += amount;
      else if (event.key === "ArrowUp") rotX = Math.max(-1.35, rotX - amount);
      else if (event.key === "ArrowDown") rotX = Math.min(1.35, rotX + amount);
      else return;
      event.preventDefault();
      if (reducedMotion) redrawRef.current?.();
      else start();
    };

    gbox.addEventListener("pointerdown", onPointerDown);
    gbox.addEventListener("pointermove", onPointerMove);
    gbox.addEventListener("pointerup", endDrag);
    gbox.addEventListener("pointercancel", endDrag);
    gbox.addEventListener("pointerleave", onPointerLeave);
    gbox.addEventListener("keydown", onKeyDown);
    window.addEventListener("resize", resize);

    const render = (now: number, forceDraw = false) => {
      rafId = 0;
      if (!visible && !forceDraw) return;
      if (visible && !document.hidden && !reducedMotion) {
        rafId = requestAnimationFrame((next) => render(next));
      }

      const dt = Math.min(0.05, (now - lastTime) / 1000);
      lastTime = now;

      const hoverLerp = Math.min(1, dt * 7.5);
      hoverX += (hoverTargetX - hoverX) * hoverLerp;
      hoverY += (hoverTargetY - hoverY) * hoverLerp;

      if (!isDragging && !reducedMotion) {
        rotY += (0.34 + velY) * dt;
        rotX = Math.max(-1.35, Math.min(1.35, rotX + velX * dt));
        const damping = Math.exp(-dt * 4.2);
        velY *= damping;
        velX *= damping;
        const idleRotX = 0.34 + Math.sin(now * 0.0005) * 0.12;
        rotX += (idleRotX - rotX) * Math.min(1, dt * 0.9);
      } else if (!isDragging) {
        velX = 0;
        velY = 0;
      }

      const effX = rotX + hoverX;
      const effY = rotY + hoverY;

      const st = morphRef.current;
      if (st.progress < 1) {
        st.progress = Math.min(1, (now - st.startTime) / 760);
      }
      const eased = easeInOutCubic(st.progress);

      ctx.clearRect(0, 0, width, height);
      const cx = width * 0.5;
      const cy = height * 0.48;
      const scale = Math.min(width, height) * 0.285;
      const repelRadius = Math.min(width, height) * 0.26;

      // Subtle radial architectural halo behind the 3D sculpture
      const halo = ctx.createRadialGradient(cx, cy, 8, cx, cy, Math.min(width, height) * 0.44);
      halo.addColorStop(0, "rgba(67, 56, 202, 0.075)");
      halo.addColorStop(1, "rgba(255, 255, 255, 0)");
      ctx.fillStyle = halo;
      ctx.fillRect(0, 0, width, height);

      const projected: Array<{
        x0: number;
        y0: number;
        x1: number;
        y1: number;
        z: number;
        prox: number;
        accent: boolean;
        idx: number;
      }> = new Array(SEG_COUNT);

      for (let i = 0; i < SEG_COUNT; i++) {
        const a0 = st.from[i][0];
        const a1 = st.from[i][1];
        const b0 = st.to[i][0];
        const b1 = st.to[i][1];
        const s0: Vec3 = [a0[0] + (b0[0] - a0[0]) * eased, a0[1] + (b0[1] - a0[1]) * eased, a0[2] + (b0[2] - a0[2]) * eased];
        const s1: Vec3 = [a1[0] + (b1[0] - a1[0]) * eased, a1[1] + (b1[1] - a1[1]) * eased, a1[2] + (b1[2] - a1[2]) * eased];

        const p0 = projectPoint(rotatePoint(s0, effX, effY), scale, cx, cy);
        const p1 = projectPoint(rotatePoint(s1, effX, effY), scale, cx, cy);
        let x0 = p0[0], y0 = p0[1], x1 = p1[0], y1 = p1[1], prox = 0;

        if (pointerActive && !isDragging) {
          const dx0 = x0 - pointerScreenX;
          const dy0 = y0 - pointerScreenY;
          const d0 = Math.hypot(dx0, dy0);
          if (d0 < repelRadius && d0 > 0.001) {
            const f0 = 1 - d0 / repelRadius;
            const push0 = f0 * f0 * 8;
            x0 += (dx0 / d0) * push0;
            y0 += (dy0 / d0) * push0;
            prox = Math.max(prox, f0);
          }
          const dx1 = x1 - pointerScreenX;
          const dy1 = y1 - pointerScreenY;
          const d1 = Math.hypot(dx1, dy1);
          if (d1 < repelRadius && d1 > 0.001) {
            const f1 = 1 - d1 / repelRadius;
            const push1 = f1 * f1 * 8;
            x1 += (dx1 / d1) * push1;
            y1 += (dy1 / d1) * push1;
            prox = Math.max(prox, f1);
          }
        }

        projected[i] = {
          x0,
          y0,
          x1,
          y1,
          z: (p0[2] + p1[2]) * 0.5,
          prox,
          accent: Boolean(st.to[i][2]),
          idx: i,
        };
      }

      projected.sort((a, b) => a.z - b.z);
      ctx.lineCap = "round";
      ctx.setLineDash([]);

      for (let i = 0; i < SEG_COUNT; i++) {
        const s = projected[i];
        const depthNorm = Math.max(0, Math.min(1, (s.z + 1.45) / 2.9));
        const alpha = Math.min(0.98, 0.34 + depthNorm * 0.64 + s.prox * 0.16);

        if (s.accent || s.prox > 0.08) {
          ctx.lineWidth = 1.45 + depthNorm * 0.65 + s.prox * 0.4;
          ctx.strokeStyle = `rgba(67, 56, 202, ${alpha.toFixed(3)})`;
        } else {
          ctx.lineWidth = 1.15 + depthNorm * 0.5;
          ctx.strokeStyle = `rgba(49, 46, 129, ${(alpha * 0.72).toFixed(3)})`;
        }

        ctx.beginPath();
        ctx.moveTo(s.x0, s.y0);
        ctx.lineTo(s.x1, s.y1);
        ctx.stroke();

        // Crisp graph vertex joints on key front-facing accent segments
        if (s.accent && depthNorm > 0.35 && s.idx % 2 === 0) {
          ctx.fillStyle = "#ffffff";
          ctx.strokeStyle = `rgba(67, 56, 202, ${Math.min(1, alpha + 0.15).toFixed(3)})`;
          ctx.lineWidth = 1.4;
          ctx.beginPath();
          ctx.arc(s.x1, s.y1, 2.7, 0, Math.PI * 2);
          ctx.fill();
          ctx.stroke();
        }
      }
    };

    const start = () => {
      if (visible && !document.hidden && !reducedMotion && !rafId) {
        lastTime = performance.now();
        rafId = requestAnimationFrame((now) => render(now));
      }
    };
    const redraw = () => {
      if (reducedMotion) morphRef.current.progress = 1;
      render(performance.now(), true);
    };
    redrawRef.current = redraw;

    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => resize()) : null;
    ro?.observe(gbox);

    const io = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      if (visible) {
        lastTime = performance.now();
        if (reducedMotion) redraw();
        else start();
      } else if (rafId) {
        cancelAnimationFrame(rafId);
        rafId = 0;
      }
    }, { threshold: 0.05 });

    const onVisibilityChange = () => {
      if (document.hidden && rafId) { cancelAnimationFrame(rafId); rafId = 0; }
      else start();
    };
    const onMotionChange = (event: MediaQueryListEvent) => {
      reducedMotion = event.matches;
      if (reducedMotion) {
        if (rafId) { cancelAnimationFrame(rafId); rafId = 0; }
        morphRef.current.progress = 1;
        redraw();
      } else start();
    };
    motionQuery.addEventListener("change", onMotionChange);
    document.addEventListener("visibilitychange", onVisibilityChange);
    resize();
    // Always paint initial frame synchronously so the canvas is never blank before scroll/IO
    render(performance.now(), true);
    io.observe(gbox);

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      redrawRef.current = null;
      motionQuery.removeEventListener("change", onMotionChange);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      io.disconnect();
      ro?.disconnect();
      window.removeEventListener("resize", resize);
      gbox.removeEventListener("pointerdown", onPointerDown);
      gbox.removeEventListener("pointermove", onPointerMove);
      gbox.removeEventListener("pointerup", endDrag);
      gbox.removeEventListener("pointercancel", endDrag);
      gbox.removeEventListener("pointerleave", onPointerLeave);
      gbox.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  const stepMeta = STEP_LABELS[Math.max(0, Math.min(STEP_LABELS.length - 1, activeStep))];
  const callouts =
    activeStep === 1
      ? [
          { text: "valid_from · 2026-03-14", pos: "tl", tone: "active" },
          { text: "as_of · 2026-02-01", pos: "tr", tone: "hist" },
          { text: "DISPUTED · abstain=true", pos: "bl", tone: "warn" },
          { text: "Event #104 · IMMUTABLE", pos: "br", tone: "neutral" },
        ]
      : activeStep === 2
      ? [
          { text: "get_context()", pos: "tl", tone: "active" },
          { text: "Claude Code · Cursor", pos: "tr", tone: "neutral" },
          { text: "SHA-256 · VERIFIED", pos: "bl", tone: "active" },
          { text: "26 MCP tools", pos: "br", tone: "hist" },
        ]
      : [
          { text: "payments-api.py", pos: "tl", tone: "neutral" },
          { text: "PR #418 · VERIFIED", pos: "tr", tone: "active" },
          { text: "PostgreSQL 17 · ACTIVE", pos: "bl", tone: "active" },
          { text: "SQLite · HISTORICAL", pos: "br", tone: "hist" },
        ];

  return (
    <div className="mm-gframe" aria-label="Interactive 3D MemoryMesh geometry">
      <svg className="mm-crosshair tl" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>
      <svg className="mm-crosshair tr" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>
      <svg className="mm-crosshair bl" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>
      <svg className="mm-crosshair br" width="9" height="9" viewBox="0 0 9 9" fill="none" aria-hidden="true">
        <path d="M4.5 0V9M0 4.5H9" stroke="currentColor" strokeWidth="1" />
      </svg>

      <div
        className="mm-gbox"
        ref={gboxRef}
        role="img"
        tabIndex={0}
        aria-label="Interactive morphing MemoryMesh 3D geometry. Drag to rotate, or use arrow keys."
      >
        <canvas
          ref={canvasRef}
          width={420}
          height={360}
          style={{ position: "absolute", inset: 0, width: "100%", height: "100%", display: "block" }}
          aria-hidden="true"
        />
        {callouts.map((c) => (
          <span key={c.text} className={`mono mm-gbox-pill pos-${c.pos} tone-${c.tone}`} aria-hidden="true">
            {c.text}
          </span>
        ))}
      </div>

      <div className="mm-gframe-foot mono">
        <span className="mm-gframe-tag">{stepMeta.tag}</span>
        <span className="mm-gframe-sub">{stepMeta.sub}</span>
      </div>
    </div>
  );
}
