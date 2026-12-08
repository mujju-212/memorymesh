import { useEffect, useRef } from "react";

type Vec3 = [number, number, number];
type Segment = [Vec3, Vec3];

export interface MorphingWireframe3DProps {
  activeStep: number;
}

function subdivideEdge(a: Vec3, b: Vec3, parts: number): Segment[] {
  const segs: Segment[] = [];
  for (let i = 0; i < parts; i++) {
    const t0 = i / parts;
    const t1 = (i + 1) / parts;
    segs.push([
      [a[0] + (b[0] - a[0]) * t0, a[1] + (b[1] - a[1]) * t0, a[2] + (b[2] - a[2]) * t0],
      [a[0] + (b[0] - a[0]) * t1, a[1] + (b[1] - a[1]) * t1, a[2] + (b[2] - a[2]) * t1],
    ]);
  }
  return segs;
}

/** Step 0: 3D Hollow-Tunnel Cube (Unified Memory + Polyglot Code Graph) */
function buildHollowTunnelCube(): Segment[] {
  const segs: Segment[] = [];
  const s = 0.94;
  const h = 0.44;
  const outer: Vec3[] = [
    [-s, -s, -s], [s, -s, -s], [s, s, -s], [-s, s, -s],
    [-s, -s, s], [s, -s, s], [s, s, s], [-s, s, s],
  ];
  const inner: Vec3[] = [
    [-h, -h, -s], [h, -h, -s], [h, h, -s], [-h, h, -s],
    [-h, -h, s], [h, -h, s], [h, h, s], [-h, h, s],
  ];
  const pairs: [number, number][] = [
    [0, 1], [1, 2], [2, 3], [3, 0],
    [4, 5], [5, 6], [6, 7], [7, 4],
    [0, 4], [1, 5], [2, 6], [3, 7],
  ];
  for (const [i, j] of pairs) segs.push(...subdivideEdge(outer[i], outer[j], 4));
  for (const [i, j] of pairs) segs.push(...subdivideEdge(inner[i], inner[j], 3));
  for (let i = 0; i < 8; i++) segs.push(...subdivideEdge(outer[i], inner[i], 2));
  return segs;
}

/** Step 1: 3D Hyperboloid Lattice (Bi-Temporal Strands & Conflict Ladder) */
function buildHyperboloidLattice(): Segment[] {
  const segs: Segment[] = [];
  const rings = 24;
  const r = 0.86;
  const yTop = 0.98;
  const yBot = -0.98;
  const twist = 6;
  const topPts: Vec3[] = [];
  const botPts: Vec3[] = [];
  for (let i = 0; i < rings; i++) {
    const a = (i / rings) * Math.PI * 2;
    topPts.push([Math.cos(a) * r, yTop, Math.sin(a) * r]);
    botPts.push([Math.cos(a) * r, yBot, Math.sin(a) * r]);
  }
  for (let i = 0; i < rings; i++) {
    const next = (i + 1) % rings;
    segs.push([topPts[i], topPts[next]]);
    segs.push([botPts[i], botPts[next]]);
  }
  for (let i = 0; i < rings; i++) {
    segs.push([botPts[i], topPts[(i + twist) % rings]]);
    segs.push([botPts[i], topPts[(i - twist + rings) % rings]]);
  }
  return segs;
}

/** Step 2: 3D Undulating Saddle Grid (Multi-Hop Traversal & Blast Radius) */
function buildSaddleGrid(): Segment[] {
  const segs: Segment[] = [];
  const gridN = 7;
  const span = 1.06;
  const k = 0.56;
  const pt = (ix: number, iz: number): Vec3 => {
    const x = ((ix / gridN) * 2 - 1) * span;
    const z = ((iz / gridN) * 2 - 1) * span;
    return [x, k * (x * x - z * z), z];
  };
  for (let iz = 0; iz <= gridN; iz++) {
    for (let ix = 0; ix < gridN; ix++) segs.push([pt(ix, iz), pt(ix + 1, iz)]);
  }
  for (let ix = 0; ix <= gridN; ix++) {
    for (let iz = 0; iz < gridN; iz++) segs.push([pt(ix, iz), pt(ix, iz + 1)]);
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
    out[idx % list.length] = [seg[0], mid];
    out.push([mid, seg[1]]);
    idx++;
  }
  return out.slice(0, targetCount);
}

const RAW_SHAPES = [buildHollowTunnelCube(), buildHyperboloidLattice(), buildSaddleGrid()];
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
  const dist = 4.8;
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
    from: SHAPES[0].map((s) => [[...s[0]], [...s[1]]]),
    to: SHAPES[0],
    progress: 1,
    startTime: 0,
  });

  // Trigger morph whenever activeStep changes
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

    let width = 380;
    let height = 380;
    let visible = false;
    const motionQuery = window.matchMedia("(prefers-reduced-motion: reduce)");
    let reducedMotion = motionQuery.matches;
    let rotY = 0.42;
    let rotX = 0.42;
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
      width = Math.max(120, rect.width);
      height = Math.max(120, rect.height);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (reducedMotion && visible) redrawRef.current?.();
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
      hoverTargetY = ((pointerScreenX / Math.max(1, rect.width)) * 2 - 1) * 0.34;
      hoverTargetX = -((pointerScreenY / Math.max(1, rect.height)) * 2 - 1) * 0.28;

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
        rotY += (0.40 + velY) * dt;
        rotX = Math.max(-1.35, Math.min(1.35, rotX + velX * dt));
        const damping = Math.exp(-dt * 4.2);
        velY *= damping;
        velX *= damping;
        const idleRotX = 0.42 + Math.sin(now * 0.00045) * 0.14;
        rotX += (idleRotX - rotX) * Math.min(1, dt * 0.9);
      } else if (!isDragging) {
        velX = 0;
        velY = 0;
      }

      const effX = rotX + hoverX;
      const effY = rotY + hoverY;

      const st = morphRef.current;
      if (st.progress < 1) {
        st.progress = Math.min(1, (now - st.startTime) / 720);
      }
      const eased = easeInOutCubic(st.progress);

      ctx.clearRect(0, 0, width, height);
      const cx = width * 0.5;
      const cy = height * 0.5;
      const scale = Math.min(width, height) * 0.255;
      const repelRadius = Math.min(width, height) * 0.28;

      const projected: Array<{ x0: number; y0: number; x1: number; y1: number; z: number; prox: number }> = new Array(SEG_COUNT);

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
            const push0 = f0 * f0 * 9;
            x0 += (dx0 / d0) * push0;
            y0 += (dy0 / d0) * push0;
            prox = Math.max(prox, f0);
          }
          const dx1 = x1 - pointerScreenX;
          const dy1 = y1 - pointerScreenY;
          const d1 = Math.hypot(dx1, dy1);
          if (d1 < repelRadius && d1 > 0.001) {
            const f1 = 1 - d1 / repelRadius;
            const push1 = f1 * f1 * 9;
            x1 += (dx1 / d1) * push1;
            y1 += (dy1 / d1) * push1;
            prox = Math.max(prox, f1);
          }
        }

        projected[i] = { x0, y0, x1, y1, z: (p0[2] + p1[2]) * 0.5, prox };
      }

      projected.sort((a, b) => a.z - b.z);
      ctx.lineCap = "butt";
      ctx.setLineDash([4, 3.5]);

      for (let i = 0; i < SEG_COUNT; i++) {
        const s = projected[i];
        const depthNorm = Math.max(0, Math.min(1, (s.z + 1.55) / 3.1));
        const alpha = Math.min(1, 0.28 + depthNorm * 0.66 + s.prox * 0.24);
        ctx.lineWidth = 1.25 + s.prox * 0.45;
        if (s.prox > 0.05) {
          // Shift from Deep Space Blue (#003459) toward Fresh Sky (#00a8e8) near cursor
          const g = Math.round(52 + s.prox * 116);
          const b = Math.round(89 + s.prox * 143);
          ctx.strokeStyle = `rgba(0, ${g}, ${b}, ${alpha.toFixed(3)})`;
        } else {
          ctx.strokeStyle = `rgba(0, 52, 89, ${alpha.toFixed(3)})`;
        }
        ctx.beginPath();
        ctx.moveTo(s.x0, s.y0);
        ctx.lineTo(s.x1, s.y1);
        ctx.stroke();
      }
    };

    const start = () => {
      if (visible && !document.hidden && !reducedMotion && !rafId) {
        lastTime = performance.now();
        rafId = requestAnimationFrame((now) => render(now));
      }
    };
    const redraw = () => {
      if (!visible) return;
      if (reducedMotion) morphRef.current.progress = 1;
      render(performance.now(), true);
    };
    redrawRef.current = redraw;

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
    io.observe(gbox);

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

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      redrawRef.current = null;
      motionQuery.removeEventListener("change", onMotionChange);
      document.removeEventListener("visibilitychange", onVisibilityChange);
      io.disconnect();
      window.removeEventListener("resize", resize);
      gbox.removeEventListener("pointerdown", onPointerDown);
      gbox.removeEventListener("pointermove", onPointerMove);
      gbox.removeEventListener("pointerup", endDrag);
      gbox.removeEventListener("pointercancel", endDrag);
      gbox.removeEventListener("pointerleave", onPointerLeave);
      gbox.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  return (
    <div className="mm-gframe" aria-label="Interactive 3D morphing wireframe">
      <i className="mm-c tl"><svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true"><path d="M.75.75V19.25H19.25" fill="none" stroke="currentColor" /></svg></i>
      <i className="mm-c bl"><svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true"><path d="M.75.75V19.25H19.25" fill="none" stroke="currentColor" /></svg></i>
      <i className="mm-c tr"><svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true"><path d="M.75.75V19.25H19.25" fill="none" stroke="currentColor" /></svg></i>
      <i className="mm-c br"><svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true"><path d="M.75.75V19.25H19.25" fill="none" stroke="currentColor" /></svg></i>
      <div
        className="mm-gbox"
        ref={gboxRef}
        role="img"
        tabIndex={0}
        aria-label="Interactive morphing memory graph. Drag to rotate, or use arrow keys."
      >
        <canvas ref={canvasRef} aria-hidden="true" />
      </div>
    </div>
  );
}
