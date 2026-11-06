import { useEffect, useRef } from "react";
import type { KState } from "../kaira";

const PALETTE: Record<KState, [number, number, number]> = {
  idle: [56, 189, 248],
  listening: [34, 211, 238],
  thinking: [167, 139, 250],
  speaking: [45, 212, 191],
};

interface Props {
  state: KState;
  levels: () => { mic: number; out: number };
  wakeFlash: number;
}

/** Animated voice orb: deformed glowing rings that react to state and audio level. */
export function Orb({ state, levels, wakeFlash }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const stateRef = useRef(state);
  const flashRef = useRef(0);
  stateRef.current = state;

  useEffect(() => {
    flashRef.current = wakeFlash;
  }, [wakeFlash]);

  useEffect(() => {
    const el = canvas.current!;
    const g = el.getContext("2d")!;
    let raf = 0;
    let level = 0;
    const color = [...PALETTE.idle];
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

    const draw = (now: number) => {
      const t = reduced ? 0 : now / 1000;
      const dpr = window.devicePixelRatio || 1;
      const w = el.clientWidth;
      const h = el.clientHeight;
      if (el.width !== w * dpr || el.height !== h * dpr) {
        el.width = w * dpr;
        el.height = h * dpr;
      }
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, w, h);

      const s = stateRef.current;
      const target = PALETTE[s];
      for (let i = 0; i < 3; i++) color[i] += (target[i] - color[i]) * 0.08;
      const [r, gr, b] = color.map(Math.round);
      const rgba = (a: number) => `rgba(${r},${gr},${b},${a})`;

      const lv = levels();
      const raw = s === "speaking" ? lv.out * 4 : s === "listening" ? lv.mic * 6 : 0;
      level += (Math.min(raw, 1) - level) * 0.25;

      const flashAge = (Date.now() - flashRef.current) / 1000;
      const flash = flashAge < 0.8 ? 1 - flashAge / 0.8 : 0;

      const cx = w / 2;
      const cy = h / 2;
      const base = Math.min(w, h) * 0.26;
      const breathe = s === "idle" ? Math.sin(t * 1.2) * 0.02 : 0;
      const radius = base * (1 + breathe + level * 0.18 + flash * 0.1);

      // Outer glow
      const glow = g.createRadialGradient(cx, cy, radius * 0.3, cx, cy, radius * 2.1);
      glow.addColorStop(0, rgba(0.35 + level * 0.25 + flash * 0.3));
      glow.addColorStop(0.45, rgba(0.08 + level * 0.08));
      glow.addColorStop(1, rgba(0));
      g.fillStyle = glow;
      g.fillRect(0, 0, w, h);

      // Deformed rings
      const amp = s === "idle" ? 0.03 : s === "thinking" ? 0.05 : 0.04 + level * 0.22;
      for (let ring = 0; ring < 4; ring++) {
        const rr = radius * (1 + ring * 0.11);
        g.beginPath();
        for (let i = 0; i <= 120; i++) {
          const a = (i / 120) * Math.PI * 2;
          const n =
            Math.sin(a * 3 + t * (1.3 + ring * 0.4)) * 0.5 +
            Math.sin(a * 5 - t * (1.7 + ring * 0.3) + ring) * 0.3 +
            Math.sin(a * 2 + t * 0.6 + ring * 2) * 0.2;
          const d = rr * (1 + n * amp * (1 + ring * 0.35));
          const x = cx + Math.cos(a) * d;
          const y = cy + Math.sin(a) * d;
          if (i === 0) g.moveTo(x, y);
          else g.lineTo(x, y);
        }
        g.closePath();
        g.strokeStyle = rgba(0.55 - ring * 0.12);
        g.lineWidth = ring === 0 ? 2 : 1;
        g.stroke();
      }

      // Thinking: orbiting arcs
      if (s === "thinking") {
        for (let k = 0; k < 3; k++) {
          const start = t * (1.6 + k * 0.5) + (k * Math.PI * 2) / 3;
          g.beginPath();
          g.arc(cx, cy, radius * (1.55 + k * 0.08), start, start + 0.9);
          g.strokeStyle = rgba(0.7 - k * 0.15);
          g.lineWidth = 2;
          g.lineCap = "round";
          g.stroke();
        }
      }

      // Core
      const core = g.createRadialGradient(cx - radius * 0.25, cy - radius * 0.3, radius * 0.05, cx, cy, radius);
      core.addColorStop(0, `rgba(240,253,255,${0.9})`);
      core.addColorStop(0.35, rgba(0.85));
      core.addColorStop(1, `rgba(${Math.round(r * 0.25)},${Math.round(gr * 0.3)},${Math.round(b * 0.4)},0.95)`);
      g.beginPath();
      g.arc(cx, cy, radius * 0.92, 0, Math.PI * 2);
      g.fillStyle = core;
      g.fill();

      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => cancelAnimationFrame(raf);
  }, [levels]);

  return <canvas ref={canvas} className="h-full w-full" aria-hidden="true" />;
}
