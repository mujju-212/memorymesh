import { useEffect, useId, useRef } from "react";

interface HeroShaderBackdropProps {
  className?: string;
}

const PALETTE_STOPS = [
  { t: 0.0, r: 255, g: 255, b: 255 }, // #ffffff
  { t: 0.36, r: 244, g: 250, b: 254 }, // #f4fafe
  { t: 0.62, r: 0, g: 168, b: 232 }, // #00a8e8
  { t: 0.84, r: 0, g: 126, b: 167 }, // #007ea7
  { t: 1.0, r: 0, g: 52, b: 89 }, // #003459
] as const;

function sampleAtmosphericColor(intensity: number): [number, number, number] {
  const clamped = Math.max(0, Math.min(1, intensity));
  for (let i = 0; i < PALETTE_STOPS.length - 1; i++) {
    const a = PALETTE_STOPS[i];
    const b = PALETTE_STOPS[i + 1];
    if (clamped <= b.t) {
      const span = b.t - a.t || 1;
      const u = (clamped - a.t) / span;
      const smooth = u * u * (3 - 2 * u);
      return [
        Math.round(a.r + (b.r - a.r) * smooth),
        Math.round(a.g + (b.g - a.g) * smooth),
        Math.round(a.b + (b.b - a.b) * smooth),
      ];
    }
  }
  const last = PALETTE_STOPS[PALETTE_STOPS.length - 1];
  return [last.r, last.g, last.b];
}

const GLYPH_NODES: ReadonlyArray<{
  x: number;
  y: number;
  glyph: string;
  size: number;
  tone: string;
}> = [
  { x: 22, y: 28, glyph: "∀", size: 12, tone: "#003459" },
  { x: 86, y: 20, glyph: "t₀", size: 10, tone: "#007ea7" },
  { x: 148, y: 34, glyph: "⊢", size: 12, tone: "#003459" },
  { x: 206, y: 22, glyph: "Δ", size: 11, tone: "#00a8e8" },
  { x: 48, y: 74, glyph: "∃", size: 12, tone: "#007ea7" },
  { x: 112, y: 66, glyph: "→", size: 12, tone: "#003459" },
  { x: 178, y: 78, glyph: "≡", size: 12, tone: "#007ea7" },
  { x: 224, y: 68, glyph: "∅", size: 11, tone: "#003459" },
  { x: 18, y: 122, glyph: "t₁", size: 10, tone: "#007ea7" },
  { x: 92, y: 118, glyph: "⏳", size: 10, tone: "#003459" },
  { x: 156, y: 128, glyph: "∀", size: 11, tone: "#007ea7" },
  { x: 214, y: 114, glyph: "→", size: 11, tone: "#003459" },
];

export function HeroShaderBackdrop({ className }: HeroShaderBackdropProps = {}) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const uid = useId().replace(/:/g, "");
  const patternId = `mm-glyph-pattern-${uid}`;
  const maskGradId = `mm-glyph-rad-${uid}`;
  const maskId = `mm-glyph-mask-${uid}`;

  useEffect(() => {
    const container = containerRef.current;
    const canvas = canvasRef.current;
    if (!container || !canvas) return;

    const ctx = canvas.getContext("2d", { alpha: true });
    if (!ctx) return;

    // Low-res scalar field buffer upscaled smoothly for organic shader-like mist.
    const fieldW = 144;
    const fieldH = 88;
    const offscreen = document.createElement("canvas");
    offscreen.width = fieldW;
    offscreen.height = fieldH;
    const offCtx = offscreen.getContext("2d");
    if (!offCtx) return;
    const imageData = offCtx.createImageData(fieldW, fieldH);
    const pixels = imageData.data;

    const motionQuery = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    let reducedMotion = motionQuery?.matches ?? false;
    let isVisible = true;
    let width = Math.max(1, container.clientWidth);
    let height = Math.max(1, container.clientHeight);
    let rafId = 0;
    const startTime = performance.now();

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

    const renderFrame = (now: number) => {
      const t = reducedMotion ? 2.6 : (now - startTime) * 0.00055;

      // Compute domain-warped harmonic interference across the low-res field.
      for (let py = 0; py < fieldH; py++) {
        const ny = py / (fieldH - 1);
        const cy = ny - 0.48;
        for (let px = 0; px < fieldW; px++) {
          const nx = px / (fieldW - 1);
          const cx = nx - 0.5;

          const warpX =
            Math.sin(ny * 4.2 + t * 1.15) * 0.18 +
            Math.cos(nx * 3.1 - t * 0.85) * 0.14;
          const warpY =
            Math.cos(nx * 4.6 - t * 1.05) * 0.17 +
            Math.sin(ny * 3.5 + t * 0.9) * 0.12;

          const wx = nx + warpX;
          const wy = ny + warpY;

          const w1 = Math.sin(wx * 5.2 + wy * 3.4 + t * 1.3);
          const w2 = Math.cos(wx * 3.8 - wy * 5.6 - t * 0.95);
          const w3 = Math.sin((wx + wy) * 6.4 - t * 1.45);
          const harmonic = (w1 * 0.44 + w2 * 0.34 + w3 * 0.22 + 1) * 0.5;

          // Keep center band bright and airy for typography legibility, deepen wings & upper horizon.
          const radialDist = Math.sqrt(cx * cx * 1.15 + cy * cy * 1.45);
          const centerHalo = Math.exp(-((cx * cx) / 0.14 + (cy * cy) / 0.09));
          const outerFade = Math.max(0, 1 - Math.pow(Math.min(1, radialDist * 1.36), 2.1));

          const ridge = Math.pow(Math.max(0, harmonic - 0.22) / 0.78, 1.35);
          const fieldVal = ridge * outerFade * (1 - centerHalo * 0.62);

          const [r, g, b] = sampleAtmosphericColor(fieldVal * 0.88);
          const alpha = Math.round(Math.min(255, (0.28 + fieldVal * 0.72) * outerFade * 235));

          const idx = (py * fieldW + px) * 4;
          pixels[idx] = r;
          pixels[idx + 1] = g;
          pixels[idx + 2] = b;
          pixels[idx + 3] = alpha;
        }
      }

      offCtx.putImageData(imageData, 0, 0);

      ctx.clearRect(0, 0, width, height);

      // Luminous base ground
      const baseGrad = ctx.createLinearGradient(0, 0, 0, height);
      baseGrad.addColorStop(0, "#f4fafe");
      baseGrad.addColorStop(0.55, "#ffffff");
      baseGrad.addColorStop(1, "#ffffff");
      ctx.fillStyle = baseGrad;
      ctx.fillRect(0, 0, width, height);

      ctx.save();
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.globalAlpha = 0.68;
      ctx.drawImage(offscreen, 0, 0, width, height);
      ctx.restore();

      // Delicate harmonic contour ribbons over the fluid field
      ctx.save();
      ctx.lineWidth = 1;
      for (let band = 0; band < 4; band++) {
        const yBase = height * (0.2 + band * 0.2);
        const phase = t * (0.75 + band * 0.18) + band * 1.4;
        const grad = ctx.createLinearGradient(0, yBase, width, yBase);
        grad.addColorStop(0, "rgba(255, 255, 255, 0)");
        grad.addColorStop(0.22, band % 2 === 0 ? "rgba(0, 168, 232, 0.22)" : "rgba(0, 126, 167, 0.16)");
        grad.addColorStop(0.5, "rgba(0, 52, 89, 0.08)");
        grad.addColorStop(0.78, band % 2 === 0 ? "rgba(0, 126, 167, 0.2)" : "rgba(0, 168, 232, 0.24)");
        grad.addColorStop(1, "rgba(255, 255, 255, 0)");

        ctx.strokeStyle = grad;
        ctx.setLineDash(band % 2 === 0 ? [5, 7] : []);
        ctx.beginPath();
        const steps = 36;
        for (let i = 0; i <= steps; i++) {
          const u = i / steps;
          const x = u * width;
          const wave =
            Math.sin(u * Math.PI * 2.4 + phase) * (16 + band * 4) +
            Math.cos(u * Math.PI * 4.1 - phase * 0.7) * 8;
          const y = yBase + wave;
          if (i === 0) ctx.moveTo(x, y);
          else ctx.lineTo(x, y);
        }
        ctx.stroke();
      }
      ctx.restore();

      // Radial & edge vignette dissolve into crisp #ffffff
      const edgeFade = ctx.createRadialGradient(
        width * 0.5,
        height * 0.46,
        Math.min(width, height) * 0.18,
        width * 0.5,
        height * 0.48,
        Math.max(width, height) * 0.68
      );
      edgeFade.addColorStop(0, "rgba(255, 255, 255, 0)");
      edgeFade.addColorStop(0.68, "rgba(255, 255, 255, 0.35)");
      edgeFade.addColorStop(1, "rgba(255, 255, 255, 0.96)");
      ctx.fillStyle = edgeFade;
      ctx.fillRect(0, 0, width, height);

      const bottomFade = ctx.createLinearGradient(0, height * 0.72, 0, height);
      bottomFade.addColorStop(0, "rgba(255, 255, 255, 0)");
      bottomFade.addColorStop(1, "#ffffff");
      ctx.fillStyle = bottomFade;
      ctx.fillRect(0, height * 0.72, width, height * 0.28);

      if (!reducedMotion && isVisible && !document.hidden) {
        rafId = requestAnimationFrame(renderFrame);
      } else {
        rafId = 0;
      }
    };

    const startLoop = () => {
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(renderFrame);
    };

    syncCanvasSize();
    startLoop();

    const resizeObserver = new ResizeObserver(() => {
      syncCanvasSize();
      if (reducedMotion) {
        renderFrame(performance.now());
      }
    });
    resizeObserver.observe(container);

    const intersectionObserver = new IntersectionObserver(
      (entries) => {
        const entry = entries[0];
        isVisible = entry ? entry.isIntersecting : true;
        if (isVisible && !reducedMotion && !rafId) {
          startLoop();
        }
      },
      { threshold: 0.02 }
    );
    intersectionObserver.observe(container);

    const handleVisibility = () => {
      if (!document.hidden && isVisible && !reducedMotion && !rafId) {
        startLoop();
      }
    };
    document.addEventListener("visibilitychange", handleVisibility);

    const handleMotionChange = (e: MediaQueryListEvent) => {
      reducedMotion = e.matches;
      if (reducedMotion) {
        if (rafId) {
          cancelAnimationFrame(rafId);
          rafId = 0;
        }
        renderFrame(performance.now());
      } else if (isVisible && !rafId) {
        startLoop();
      }
    };
    motionQuery?.addEventListener?.("change", handleMotionChange);

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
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
      aria-hidden="true"
      style={{
        position: "absolute",
        inset: 0,
        overflow: "hidden",
        pointerEvents: "none",
        zIndex: 0,
      }}
    >
      <canvas
        ref={canvasRef}
        style={{
          position: "absolute",
          inset: 0,
          width: "100%",
          height: "100%",
          display: "block",
        }}
      />
      <svg
        width="100%"
        height="100%"
        xmlns="http://www.w3.org/2000/svg"
        style={{
          position: "absolute",
          inset: 0,
          width: "100%",
          height: "100%",
          display: "block",
          opacity: 0.11,
        }}
      >
        <defs>
          <pattern id={patternId} width="248" height="148" patternUnits="userSpaceOnUse">
            <path
              d="M 8 0 V 16 M 0 8 H 16"
              stroke="#007ea7"
              strokeWidth="0.75"
              strokeOpacity="0.45"
              fill="none"
            />
            {GLYPH_NODES.map((item, idx) => (
              <text
                key={idx}
                x={item.x}
                y={item.y}
                fill={item.tone}
                fontSize={item.size}
                fontFamily='var(--font-mono, "Geist Mono", ui-monospace, SFMono-Regular, Menlo, monospace)'
                fontWeight="500"
              >
                {item.glyph}
              </text>
            ))}
          </pattern>
          <radialGradient id={maskGradId} cx="50%" cy="46%" r="58%">
            <stop offset="0%" stopColor="#ffffff" stopOpacity="0.95" />
            <stop offset="68%" stopColor="#ffffff" stopOpacity="0.7" />
            <stop offset="100%" stopColor="#ffffff" stopOpacity="0" />
          </radialGradient>
          <mask id={maskId}>
            <rect width="100%" height="100%" fill={`url(#${maskGradId})`} />
          </mask>
        </defs>
        <rect width="100%" height="100%" fill={`url(#${patternId})`} mask={`url(#${maskId})`} />
      </svg>
    </div>
  );
}
