import { useEffect, useRef } from "react";

const LAYERS = [
  { id: "wm0", dx: 0, dy: 0, dash: "1.4 2.4", width: 1.15, opacity: 0.85 },
  { id: "wm1", dx: 4.5, dy: -2.2, dash: "1.3 2.3", width: 1.05, opacity: 0.60 },
  { id: "wm2", dx: 9.0, dy: -4.4, dash: "1.2 2.2", width: 0.96, opacity: 0.42 },
  { id: "wm3", dx: 13.5, dy: -6.6, dash: "1.1 2.1", width: 0.88, opacity: 0.28 },
  { id: "wm4", dx: 18.0, dy: -8.8, dash: "1.0 2.0", width: 0.80, opacity: 0.17 },
];

export function FooterWordmark() {
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const layerRefs = useRef<Array<SVGGElement | null>>([]);

  useEffect(() => {
    const wrap = wrapRef.current;
    if (!wrap) return;

    let tx = 0;
    let ty = 0;
    let curX = 0;
    let curY = 0;
    let visible = true;
    let lastTime = performance.now();
    let rafId = 0;

    const onMove = (e: PointerEvent) => {
      const r = wrap.getBoundingClientRect();
      tx = (e.clientX - r.left) / Math.max(1, r.width) * 2 - 1;
      ty = (e.clientY - r.top) / Math.max(1, r.height) * 2 - 1;
    };

    const onLeave = () => {
      tx = 0;
      ty = 0;
    };

    wrap.addEventListener("pointermove", onMove);
    wrap.addEventListener("pointerleave", onLeave);

    const io = new IntersectionObserver(
      (entries) => {
        visible = entries[0]?.isIntersecting ?? true;
        if (visible) lastTime = performance.now();
      },
      { threshold: 0.05 }
    );
    io.observe(wrap);

    const tick = (now: number) => {
      rafId = requestAnimationFrame(tick);
      if (!visible) return;
      const dt = Math.min(0.05, (now - lastTime) / 1000);
      lastTime = now;

      const lerp = Math.min(1, dt * 8);
      curX += (tx - curX) * lerp;
      curY += (ty - curY) * lerp;

      LAYERS.forEach((layer, i) => {
        const g = layerRefs.current[i];
        if (!g) return;
        const ox = layer.dx + curX * i * 7.5;
        const oy = layer.dy + curY * i * 5.0;
        g.style.transform = `translate(${ox.toFixed(2)}px, ${oy.toFixed(2)}px)`;
      });
    };

    rafId = requestAnimationFrame(tick);

    return () => {
      cancelAnimationFrame(rafId);
      io.disconnect();
      wrap.removeEventListener("pointermove", onMove);
      wrap.removeEventListener("pointerleave", onLeave);
    };
  }, []);

  return (
    <div className="mm-ft-wordmark-wrap" ref={wrapRef} aria-hidden="true">
      <svg className="mm-ft-mark" viewBox="-12 -22 1140 168" focusable="false">
        {LAYERS.map((layer, idx) => (
          <g
            key={layer.id}
            ref={(el) => { layerRefs.current[idx] = el; }}
            className={`mm-wm mm-${layer.id}`}
            style={{ opacity: layer.opacity }}
          >
            <text
              x="558"
              y="116"
              textAnchor="middle"
              fontFamily="var(--font-mono), ui-monospace, monospace"
              fontSize="136"
              fontWeight="800"
              letterSpacing="6"
              fill="none"
              stroke="currentColor"
              strokeWidth={layer.width}
              strokeDasharray={layer.dash}
            >
              MEMORYMESH
            </text>
          </g>
        ))}
      </svg>
    </div>
  );
}
