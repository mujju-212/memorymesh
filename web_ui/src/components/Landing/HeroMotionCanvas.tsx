import { useEffect, useRef, useState } from "react";
import { ShieldAlert, Sparkles, Timer } from "lucide-react";

type SimScenario = "flow" | "supersede" | "quarantine";

export function HeroMotionCanvas() {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [scenario, setScenario] = useState<SimScenario>("flow");

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    let raf = 0;
    let start = performance.now();

    const drawFrame = (now: number) => {
      const t = reduced ? 1.4 : (now - start) / 1000;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = canvas.clientWidth;
      const h = canvas.clientHeight;
      if (!w || !h) return;
      if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
        canvas.width = Math.floor(w * dpr);
        canvas.height = Math.floor(h * dpr);
      }
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      // Subtle architectural guide lanes
      const colL = w * 0.17;
      const colM = w * 0.50;
      const colR = w * 0.83;
      const cy = h * 0.5;

      const drawLBrackets = (x: number, y: number, r: number, color: string, pulse = 0) => {
        const pad = r + 7 + pulse * 3;
        const arm = 6;
        ctx.strokeStyle = color;
        ctx.lineWidth = 2;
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

      // Lane headers
      ctx.font = '600 10px "JetBrains Mono", monospace';
      ctx.fillStyle = "rgba(0, 52, 89, 0.56)";
      ctx.textAlign = "center";
      ctx.fillText("1. SOURCES & AST", colL, 22);
      ctx.fillText("2. 5-GATE REPLAY", colM, 22);
      ctx.fillText("3. BELIEF STATE", colR, 22);

      const sources = [
        { y: h * 0.25, label: "requirements.txt", color: "#007ea7" },
        { y: h * 0.50, label: "app/auth/utils.py", color: "#003459" },
        { y: h * 0.75, label: scenario === "quarantine" ? "<!-- inject -->" : ".env.example", color: scenario === "quarantine" ? "#b91c1c" : "#007ea7" },
      ];

      const targets = [
        {
          y: h * 0.25,
          label: scenario === "supersede" ? "pgvector=0.3.0 [ACTIVE]" : "flask==3.0.3 [ACTIVE]",
          state: "ACTIVE",
        },
        {
          y: h * 0.50,
          label: scenario === "supersede" ? "python=3.10 [HISTORICAL]" : "impact: 41 direct",
          state: scenario === "supersede" ? "HISTORICAL" : "ACTIVE",
        },
        {
          y: h * 0.75,
          label: scenario === "quarantine" ? "UNTRUSTED [QUARANTINED]" : "JWT_SECRET_KEY [VERIFIED]",
          state: scenario === "quarantine" ? "QUARANTINED" : "ACTIVE",
        },
      ];

      // Draw connecting curves + traveling particles
      sources.forEach((src, i) => {
        const tgt = targets[i];
        const blocked = scenario === "quarantine" && i === 2;

        // Source -> Gate
        ctx.save();
        ctx.beginPath();
        ctx.setLineDash([4, 4]);
        ctx.moveTo(colL + 12, src.y);
        ctx.bezierCurveTo(colL + 60, src.y, colM - 65, cy, colM - 22, cy);
        ctx.strokeStyle = blocked ? "rgba(185, 28, 28, 0.45)" : "rgba(0, 126, 167, 0.35)";
        ctx.lineWidth = 1.5;
        ctx.stroke();

        // Gate -> Target
        ctx.beginPath();
        ctx.setLineDash(tgt.state === "HISTORICAL" || blocked ? [3, 5] : []);
        ctx.moveTo(colM + 22, cy);
        ctx.bezierCurveTo(colM + 65, cy, colR - 65, tgt.y, colR - 14, tgt.y);
        ctx.strokeStyle =
          blocked
            ? "rgba(185, 28, 28, 0.5)"
            : tgt.state === "HISTORICAL"
            ? "rgba(0, 23, 31, 0.2)"
            : "rgba(0, 168, 232, 0.55)";
        ctx.lineWidth = tgt.state === "ACTIVE" ? 2 : 1.3;
        ctx.stroke();
        ctx.restore();

        // Traveling signal dot
        const prog = ((t * 0.45 + i * 0.31) % 1);
        const px = prog < 0.5
          ? colL + (colM - colL) * (prog * 2)
          : colM + (colR - colM) * ((prog - 0.5) * 2);
        const py = prog < 0.5
          ? src.y + (cy - src.y) * Math.pow(prog * 2, 1.3)
          : cy + (tgt.y - cy) * (1 - Math.pow(1 - (prog - 0.5) * 2, 1.3));
        ctx.beginPath();
        ctx.arc(px, py, 3.6, 0, Math.PI * 2);
        ctx.fillStyle = blocked ? "#b91c1c" : tgt.state === "HISTORICAL" ? "#64748b" : "#00a8e8";
        ctx.fill();
      });

      // Center Trust & Bi-Temporal Gate
      const ringPulse = (Math.sin(t * 2.4) + 1) * 0.5;
      ctx.save();
      ctx.translate(colM, cy);
      ctx.rotate(t * 0.35);
      ctx.strokeStyle = "rgba(0, 168, 232, 0.5)";
      ctx.setLineDash([6, 6]);
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.arc(0, 0, 32, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();

      ctx.beginPath();
      ctx.arc(colM, cy, 20, 0, Math.PI * 2);
      ctx.fillStyle = "#003459";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#00a8e8";
      ctx.stroke();
      drawLBrackets(colM, cy, 20, "#00a8e8", ringPulse);

      ctx.font = '700 10px "JetBrains Mono", monospace';
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "center";
      ctx.fillText("GATE", colM, cy + 3.5);

      // Left Source Nodes
      sources.forEach((s) => {
        ctx.beginPath();
        ctx.arc(colL, s.y, 9, 0, Math.PI * 2);
        ctx.fillStyle = "#ffffff";
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = s.color;
        ctx.stroke();

        ctx.font = '500 11px "JetBrains Mono", monospace';
        ctx.fillStyle = "#00171f";
        ctx.fillText(s.label, colL, s.y + 23);
      });

      // Right Output Belief Nodes
      targets.forEach((n, idx) => {
        const isQ = n.state === "QUARANTINED";
        const isH = n.state === "HISTORICAL";
        ctx.beginPath();
        ctx.arc(colR, n.y, isH ? 8 : 11, 0, Math.PI * 2);
        ctx.fillStyle = isQ ? "#991b1b" : isH ? "#cbd5e1" : idx === 0 ? "#00a8e8" : "#003459";
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = "#ffffff";
        ctx.stroke();

        if (!isH) {
          drawLBrackets(colR, n.y, 11, isQ ? "#b91c1c" : "#00a8e8", idx === 0 ? ringPulse : 0);
        }

        ctx.font = `${isH ? "400" : "600"} 11px "JetBrains Mono", monospace`;
        ctx.fillStyle = isQ ? "#991b1b" : isH ? "rgba(0,23,31,0.45)" : "#00171f";
        ctx.fillText(n.label, colR, n.y + 26);
      });

      if (!reduced) {
        raf = requestAnimationFrame(drawFrame);
      }
    };

    raf = requestAnimationFrame(drawFrame);
    return () => cancelAnimationFrame(raf);
  }, [scenario]);

  return (
    <div className="bracket-card corner-marks hero-stage">
      <div className="hero-stage-header">
        <span className="mono" style={{ fontSize: 11, color: "var(--deep-space-blue)", fontWeight: 600 }}>
          LIVE ENGINE SIMULATION · {scenario.toUpperCase()}
        </span>
        <span className="pill-badge pill-ACTIVE">0.0% stale leakage</span>
      </div>

      <canvas
        ref={canvasRef}
        className="blueprint-grid"
        aria-label="Animated MemoryMesh architecture flow showing source scanning, 5-gate replay, and quarantine"
        style={{ width: "100%", height: 270, display: "block" }}
      />

      <div className="hero-stage-controls">
        <button
          type="button"
          className={scenario === "flow" ? "btn btn-primary" : "btn"}
          onClick={() => setScenario("flow")}
        >
          <Sparkles size={13} /> Normal Capture
        </button>
        <button
          type="button"
          className={scenario === "supersede" ? "btn btn-primary" : "btn"}
          onClick={() => setScenario("supersede")}
        >
          <Timer size={13} /> Supersede History
        </button>
        <button
          type="button"
          className={scenario === "quarantine" ? "btn btn-primary" : "btn"}
          onClick={() => setScenario("quarantine")}
        >
          <ShieldAlert size={13} /> Block Injection
        </button>
      </div>
    </div>
  );
}
