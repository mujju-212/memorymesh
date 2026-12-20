import { ArrowRight } from "lucide-react";
import { useEffect, useRef } from "react";
import { useTypewriter } from "../../hooks/useScrollEffects";

type Vec3 = [number, number, number];
type Segment = [Vec3, Vec3];
type TrustShape = "globe" | "prism" | "poly" | "wave";

export interface TrustSectionProps {
  onOpenDocs: () => void;
}

const TRUST_CARDS: Array<{ shape: TrustShape; title: string; desc: string }> = [
  {
    shape: "globe",
    title: "Local-First SQLite WAL",
    desc: "All beliefs, quotes, and code symbols live in ~/.memorymesh/memory.db using SQLite WAL + FTS5 with zero cloud requirement.",
  },
  {
    shape: "prism",
    title: "Zero Telemetry",
    desc: "No usage pings, no crash reports, and no hidden LLM API calls. Extraction and conflict resolution run deterministically on your CPU.",
  },
  {
    shape: "poly",
    title: "GDPR Forget & Undo",
    desc: "Append-only event log with per-agent 1-click Undo plus hard GDPR TOMBSTONE redaction that purges quote blobs permanently.",
  },
  {
    shape: "wave",
    title: "Optional Cloud Sync",
    desc: "Deploy your own Vercel + Supabase RLS hub whenever you want multi-machine convergence using revocable mm_tok_ tokens.",
  },
];

function buildTrustMesh(type: TrustShape): Segment[] {
  const segs: Segment[] = [];
  if (type === "globe") {
    for (let lat = -2; lat <= 2; lat++) {
      const y = lat * 0.36;
      const r = Math.sqrt(Math.max(0.05, 1 - y * y));
      for (let i = 0; i < 16; i++) {
        const a0 = (i / 16) * Math.PI * 2;
        const a1 = ((i + 1) / 16) * Math.PI * 2;
        segs.push([[Math.cos(a0) * r, y, Math.sin(a0) * r], [Math.cos(a1) * r, y, Math.sin(a1) * r]]);
      }
    }
    for (let lon = 0; lon < 6; lon++) {
      const a = (lon / 6) * Math.PI;
      for (let i = 0; i < 12; i++) {
        const p0 = (i / 12) * Math.PI * 2;
        const p1 = ((i + 1) / 12) * Math.PI * 2;
        segs.push([
          [Math.cos(p0) * Math.cos(a), Math.sin(p0), Math.cos(p0) * Math.sin(a)],
          [Math.cos(p1) * Math.cos(a), Math.sin(p1), Math.cos(p1) * Math.sin(a)],
        ]);
      }
    }
  } else if (type === "prism") {
    // Symmetric nested octahedron + equatorial ring (cohesive with globe/icosahedron/wave)
    const outer: Vec3[] = [
      [0, 1.0, 0],
      [0, -1.0, 0],
      [1.0, 0, 0],
      [-1.0, 0, 0],
      [0, 0, 1.0],
      [0, 0, -1.0],
    ];
    const eq = [2, 4, 3, 5];
    for (let i = 0; i < 4; i++) {
      const a = outer[eq[i]];
      const b = outer[eq[(i + 1) % 4]];
      segs.push([a, b]);
      segs.push([outer[0], a]);
      segs.push([outer[1], a]);
    }
    // Inner concentric octahedron for architectural depth
    const inner = outer.map(([x, y, z]): Vec3 => [x * 0.52, y * 0.52, z * 0.52]);
    for (let i = 0; i < 4; i++) {
      const a = inner[eq[i]];
      const b = inner[eq[(i + 1) % 4]];
      segs.push([a, b]);
      segs.push([inner[0], a]);
      segs.push([inner[1], a]);
    }
    // Axis struts linking outer & inner vertices
    for (let i = 0; i < outer.length; i++) {
      segs.push([outer[i], inner[i]]);
    }
  } else if (type === "poly") {
    const t = (1 + Math.sqrt(5)) / 2;
    const verts: Vec3[] = [
      [-1, t, 0], [1, t, 0], [-1, -t, 0], [1, -t, 0],
      [0, -1, t], [0, 1, t], [0, -1, -t], [0, 1, -t],
      [t, 0, -1], [t, 0, 1], [-t, 0, -1], [-t, 0, 1],
    ].map((v) => {
      const l = Math.hypot(v[0], v[1], v[2]);
      return [v[0] / l, v[1] / l, v[2] / l];
    });
    for (let i = 0; i < verts.length; i++) {
      for (let j = i + 1; j < verts.length; j++) {
        const d = Math.hypot(verts[i][0] - verts[j][0], verts[i][1] - verts[j][1], verts[i][2] - verts[j][2]);
        if (d < 1.15) segs.push([verts[i], verts[j]]);
      }
    }
  } else {
    const g = 5;
    const wp = (ix: number, iz: number): Vec3 => {
      const x = ((ix / g) * 2 - 1) * 0.95;
      const z = ((iz / g) * 2 - 1) * 0.95;
      return [x, Math.sin(x * 2.2) * Math.cos(z * 2.2) * 0.42, z];
    };
    for (let iz = 0; iz <= g; iz++) for (let ix = 0; ix < g; ix++) segs.push([wp(ix, iz), wp(ix + 1, iz)]);
    for (let ix = 0; ix <= g; ix++) for (let iz = 0; iz < g; iz++) segs.push([wp(ix, iz), wp(ix, iz + 1)]);
  }
  return segs;
}

export function TrustSection({ onOpenDocs }: TrustSectionProps) {
  const title = useTypewriter("Run it on your machine, or sync across laptops.");
  const sectionRef = useRef<HTMLElement | null>(null);
  const canvasRefs = useRef<Array<HTMLCanvasElement | null>>([]);
  const cardRefs = useRef<Array<HTMLElement | null>>([]);

  useEffect(() => {
    const sec = sectionRef.current;
    if (!sec) return;

    const items = TRUST_CARDS.map((card, idx) => {
      const c = canvasRefs.current[idx];
      if (!c) return null;
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      c.width = Math.round(132 * dpr);
      c.height = Math.round(132 * dpr);
      const tctx = c.getContext("2d");
      if (!tctx) return null;
      tctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      return {
        ctx: tctx,
        segs: buildTrustMesh(card.shape),
        hovered: false,
        rotY: idx * 0.6,
        tiltX: 0,
        tiltY: 0,
        targetX: 0,
        targetY: 0,
        glow: 0,
      };
    });

    const cleanups: Array<() => void> = [];
    cardRefs.current.forEach((el, idx) => {
      const item = items[idx];
      if (!el || !item) return;
      const onMove = (e: PointerEvent) => {
        const r = el.getBoundingClientRect();
        item.hovered = true;
        item.targetY = ((e.clientX - r.left) / Math.max(1, r.width) * 2 - 1) * 0.55;
        item.targetX = -((e.clientY - r.top) / Math.max(1, r.height) * 2 - 1) * 0.45;
      };
      const onLeave = () => {
        item.hovered = false;
        item.targetX = 0;
        item.targetY = 0;
      };
      el.addEventListener("pointermove", onMove);
      el.addEventListener("pointerleave", onLeave);
      cleanups.push(() => {
        el.removeEventListener("pointermove", onMove);
        el.removeEventListener("pointerleave", onLeave);
      });
    });

    let visible = true;
    let lastTime = performance.now();
    let rafId = 0;

    const io = new IntersectionObserver(
      (entries) => {
        visible = entries[0]?.isIntersecting ?? true;
        if (visible) lastTime = performance.now();
      },
      { threshold: 0.05 }
    );
    io.observe(sec);

    const render = (now: number) => {
      rafId = requestAnimationFrame(render);
      if (!visible) return;
      const dt = Math.min(0.05, (now - lastTime) / 1000);
      lastTime = now;

      for (const item of items) {
        if (!item) continue;
        item.tiltX += (item.targetX - item.tiltX) * Math.min(1, dt * 8);
        item.tiltY += (item.targetY - item.tiltY) * Math.min(1, dt * 8);
        item.glow += ((item.hovered ? 1 : 0) - item.glow) * Math.min(1, dt * 8);
        item.rotY += dt * (item.hovered ? 1.1 : 0.45);

        const rx = 0.42 + item.tiltX;
        const ry = item.rotY + item.tiltY;
        const cosY = Math.cos(ry), sinY = Math.sin(ry);
        const cosX = Math.cos(rx), sinX = Math.sin(rx);

        const c = item.ctx;
        c.clearRect(0, 0, 132, 132);
        c.lineWidth = 1.0 + item.glow * 0.35;
        c.setLineDash([]);
        c.lineCap = "round";

        const rCol = Math.round(55 + item.glow * 24);
        const gCol = Math.round(48 + item.glow * 22);
        const bCol = Math.round(163 + item.glow * 66);

        for (const [a, b] of item.segs) {
          const ax1 = a[0] * cosY + a[2] * sinY;
          const az1 = -a[0] * sinY + a[2] * cosY;
          const ay2 = a[1] * cosX - az1 * sinX;
          const az2 = a[1] * sinX + az1 * cosX;
          const fa = (4.8 / Math.max(0.5, 4.8 - az2)) * 39;

          const bx1 = b[0] * cosY + b[2] * sinY;
          const bz1 = -b[0] * sinY + b[2] * cosY;
          const by2 = b[1] * cosX - bz1 * sinX;
          const bz2 = b[1] * sinX + bz1 * cosX;
          const fb = (4.8 / Math.max(0.5, 4.8 - bz2)) * 39;

          const d = Math.max(0, Math.min(1, ((az2 + bz2) * 0.5 + 1.1) / 2.2));
          c.strokeStyle = `rgba(${rCol}, ${gCol}, ${bCol}, ${(0.22 + d * 0.68 + item.glow * 0.12).toFixed(2)})`;
          c.beginPath();
          c.moveTo(66 + ax1 * fa, 66 - ay2 * fa);
          c.lineTo(66 + bx1 * fb, 66 - by2 * fb);
          c.stroke();
        }
      }
    };

    rafId = requestAnimationFrame(render);
    return () => {
      cancelAnimationFrame(rafId);
      io.disconnect();
      cleanups.forEach((fn) => fn());
    };
  }, []);

  return (
    <section id="trust" ref={sectionRef} className="mm-section">
      <div className="mm-container">
        <div className="mm-eyebrow">Trust &amp; privacy</div>
        <div className="mm-sec-head">
          <div>
            <h2 ref={title.ref} className="mm-sec-title">
              {title.text}
            </h2>
            <p className="mm-sec-sub">
              MemoryMesh runs locally by default. Your code and conversations stay on disk unless you opt into cloud sync.
            </p>
          </div>
          <button type="button" className="mm-btn-ghost" onClick={onOpenDocs}>
            Security &amp; privacy docs <ArrowRight size={13} />
          </button>
        </div>

        <div className="mm-trust-grid">
          {TRUST_CARDS.map((card, i) => (
            <article
              key={card.title}
              ref={(el) => { cardRefs.current[i] = el; }}
              className="mm-trust-card mm-blur-reveal"
            >
              <div className="mm-trust-canvas-box">
                <canvas ref={(el) => { canvasRefs.current[i] = el; }} width={132} height={132} />
              </div>
              <div className="mm-trust-copy">
                <h3>{card.title}</h3>
                <p>{card.desc}</p>
              </div>
            </article>
          ))}
        </div>

        <div className="mm-soc2-bar mm-blur-reveal">
          <span className="mm-soc2-left">SHA-256 Content-Addressed Quotes · Append-Only Event Log</span>
          <button type="button" className="mm-soc2-right" onClick={onOpenDocs}>
            Deterministic Replay & Provenance Docs ↗
          </button>
        </div>
      </div>
    </section>
  );
}
