import { useEffect, useRef } from "react";

/** The eight moods come from Kaira's program as one word. The other four are what this page sees by itself. */
export type Look =
  | "unwell" | "petted" | "worried" | "asking" | "happy" | "curious" | "asleep" | "awake"
  | "offline" | "listening" | "thinking" | "speaking";

const BASE = {
  r: 56, g: 200, b: 232,   // her colour
  open: 1, size: 1,        // eyes
  x: 0, y: 0,              // where she looks, from -1 to 1
  arc: 0,                  // closed eyes: 1 = happy, -1 = asleep
  dizzy: 0,
  smile: 0.6, mouth: 0,    // a curve from -1 to 1, and how far open
  brows: 0, worry: 0,      // how visible the eyebrows are, and how far their inner ends go up
  cheeks: 0.45, ears: 0,   // 1 = ears up, -1 = ears down
  tilt: 0,
};
type Pose = typeof BASE;
type Mark = "?" | "z" | "dots" | "";

const POSES: Record<Look, Partial<Pose> & { mark?: Mark }> = {
  awake: {},
  asleep: { r: 74, g: 122, b: 196, open: 0, arc: -1, smile: 0.25, ears: -0.7, cheeks: 0.15, mark: "z" },
  petted: { r: 94, g: 214, b: 226, open: 0, arc: 1, smile: 1, cheeks: 0.9, ears: -0.4 },
  happy: { r: 64, g: 222, b: 196, open: 0, arc: 1, smile: 1, mouth: 0.75, cheeks: 0.75, ears: 0.7 },
  curious: { x: 0.95, y: -0.15, size: 1.08, smile: 0.15, mouth: 0.12, ears: 0.9, tilt: 0.05, brows: 0.7, worry: 0.1 },
  asking: { r: 150, g: 148, b: 246, tilt: 0.17, smile: 0.1, mouth: 0.14, ears: 0.5, brows: 0.8, worry: 0.35, mark: "?" },
  worried: { r: 238, g: 178, b: 84, x: -0.35, y: 0.95, smile: -0.6, brows: 1, worry: 1, ears: -0.8, cheeks: 0 },
  unwell: { r: 138, g: 152, b: 178, open: 0, dizzy: 1, smile: -0.45, ears: -1, cheeks: 0, tilt: -0.07 },
  offline: { r: 112, g: 122, b: 144, open: 0, dizzy: 1, smile: -0.2, ears: -1, cheeks: 0, tilt: 0.07 },
  listening: { r: 44, g: 218, b: 240, size: 1.22, smile: 0.35, ears: 1 },
  thinking: { r: 156, g: 140, b: 246, x: 0.35, y: -0.95, smile: 0, mouth: 0.08, ears: 0.2, brows: 0.6, mark: "dots" },
  speaking: { r: 50, g: 212, b: 200, smile: 0.7, mouth: 0.3, ears: 0.4 },
};

const NAMES: Record<Look, string> = {
  awake: "awake", asleep: "asleep", petted: "enjoying it", happy: "happy", curious: "curious", asking: "waiting for your Yes",
  worried: "worried", unwell: "unwell", offline: "out of reach", listening: "listening", thinking: "thinking", speaking: "speaking",
};

const INK = "#071019";
const FRAME_MS = 1000 / 30;

interface Props {
  look: Look;
  levels: () => { mic: number; out: number };
  onTouch: () => void;
}

/** Kaira. She gets a look and draws it, and knows no rules. */
export function Face({ look, levels, onTouch }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const current = useRef(look);
  const redraw = useRef<() => void>(() => {});
  const lastTouch = useRef(0);
  current.current = look;

  useEffect(() => redraw.current(), [look]);

  useEffect(() => {
    const el = canvas.current!;
    const less = window.matchMedia("(prefers-reduced-motion: reduce)");
    const life = new Life();
    let raf = 0;
    let last = 0;

    const paint = (now: number, still: boolean) => {
      const dpr = window.devicePixelRatio || 1;
      const [w, h] = [Math.round(el.clientWidth * dpr), Math.round(el.clientHeight * dpr)];
      if (el.width !== w || el.height !== h) [el.width, el.height] = [w, h];
      if (w && h) life.draw(el.getContext("2d")!, w, h, current.current, still ? { mic: 0, out: 0 } : levels(), now / 1000, still);
    };
    // The browser stops these calls while the page is in the background.
    const loop = (now: number) => {
      raf = requestAnimationFrame(loop);
      if (now - last < FRAME_MS - 4) return;
      last = now;
      paint(now, false);
    };
    const start = () => {
      cancelAnimationFrame(raf);
      redraw.current = less.matches ? () => paint(0, true) : () => {};
      if (less.matches) paint(0, true);   // she only changes her look, and doesn't move
      else raf = requestAnimationFrame(loop);
    };
    start();
    less.addEventListener("change", start);
    const resized = new ResizeObserver(() => redraw.current());
    resized.observe(el);
    return () => {
      cancelAnimationFrame(raf);
      less.removeEventListener("change", start);
      resized.disconnect();
    };
  }, [levels]);

  const touch = () => {
    if (Date.now() - lastTouch.current < 1000) return;
    lastTouch.current = Date.now();
    onTouch();
  };

  return (
    <button
      type="button"
      className="h-full w-full touch-none select-none rounded-3xl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-cyan-300/60"
      aria-label={`Kaira is ${NAMES[look]}. Pet her`}
      onClick={touch}
      onMouseDown={(e) => e.preventDefault()}   // keeps the focus where it was, so Space still talks
      onPointerMove={(e) => e.buttons && touch()}
    >
      <canvas ref={canvas} className="pointer-events-none h-full w-full" data-look={look} aria-hidden="true" />
    </button>
  );
}

/** What is between two looks: she eases from one to the next, blinks, breathes and looks around. */
class Life {
  private pose: Pose = { ...BASE };
  private shown: Look | null = null;
  private since = 0;
  private time = 0;
  private loud = 0;
  private blinkAt = 2;
  private gaze = { x: 0, y: 0, until: 0 };

  draw(c: CanvasRenderingContext2D, w: number, h: number, look: Look, levels: { mic: number; out: number }, t: number, still: boolean): void {
    if (look !== this.shown) this.since = t;
    const step = still || this.shown === null ? 1 : 1 - Math.exp(-Math.min(t - this.time, 0.2) * 11);
    this.shown = look;
    this.time = t;
    const { mark = "", ...target } = POSES[look];
    const want: Pose = { ...BASE, ...target };

    const age = t - this.since;
    let breath = 0;
    let hop = 0;
    let wobble = 0;
    const loud = look === "speaking" ? levels.out * 4.5 : look === "listening" ? levels.mic * 7 : 0;
    this.loud += (Math.min(loud, 1) - this.loud) * 0.4;
    if (!still) {
      breath = Math.sin(t * (look === "asleep" ? 1.1 : 1.9)) * (look === "asleep" ? 0.035 : 0.012);
      if (look === "awake" || look === "happy") {
        if (t > this.gaze.until) {
          const away = Math.random() < 0.45;
          this.gaze = { x: away ? Math.random() * 1.6 - 0.8 : 0, y: away ? Math.random() * 0.8 - 0.4 : 0, until: t + 1.5 + Math.random() * 3.5 };
        }
        want.x = this.gaze.x;
        want.y = this.gaze.y;
      }
      if (look === "happy") hop = Math.abs(Math.sin(t * 4.2)) * 0.09 * Math.max(0.25, 1 - age / 4);
      if (look === "petted") want.tilt = Math.sin(t * 11) * 0.085;
      if (look === "curious") want.y += Math.sin(t * 0.9) * 0.2;
      if (look === "unwell" || look === "offline") want.tilt += Math.sin(t * 1.3) * 0.04;
      if (look === "speaking") want.mouth = this.loud;   // between two words it closes to a smile
      if (look === "listening") wobble = 0.01 + this.loud * 0.085;
    }
    for (const k of Object.keys(want) as (keyof Pose)[]) this.pose[k] += (want[k] - this.pose[k]) * (k === "mouth" ? Math.min(1, step * 2) : step);

    let blink = 1;
    if (!still) {
      if (t > this.blinkAt + 0.16) this.blinkAt = t + 1.8 + Math.random() * 4.5;
      if (t > this.blinkAt) blink = Math.abs((t - this.blinkAt) / 0.08 - 1);
    }
    paint(c, w, h, this.pose, { breath, hop, wobble, blink, loud: this.loud, t, mark, markAge: still ? 9 : age, still });
  }
}

interface Moment {
  breath: number; hop: number; wobble: number; blink: number; loud: number; t: number; mark: Mark; markAge: number; still: boolean;
}

function paint(c: CanvasRenderingContext2D, w: number, h: number, p: Pose, m: Moment): void {
  const R = Math.min(w / 2.9, h / 2.95);
  const color = (light: number, alpha = 1) => {
    const mix = (v: number) => Math.round(light > 0 ? v + (255 - v) * light : v * (1 + light));
    return `rgba(${mix(p.r)},${mix(p.g)},${mix(p.b)},${alpha})`;
  };
  c.setTransform(1, 0, 0, 1, 0, 0);
  c.clearRect(0, 0, w, h);
  c.lineCap = c.lineJoin = "round";
  c.translate(w / 2, h / 2 + R * 0.14);

  const glow = c.createRadialGradient(0, 0, R * 0.7, 0, 0, R * 1.33);
  glow.addColorStop(0, color(0, 0.3 + m.loud * 0.25));
  glow.addColorStop(1, color(0, 0));
  c.fillStyle = glow;
  c.fillRect(-w, -h, 2 * w, 2 * h);

  c.save();
  c.translate(0, -m.hop * R);
  c.rotate(p.tilt);
  c.scale(R * (1 - m.breath * 0.5), R * (1 + m.breath));   // from here on her body is about 1 in size

  for (const side of [-1, 1]) {
    c.save();
    c.translate(side * 0.6, -0.68);
    c.rotate(side * (0.42 - p.ears * 0.22));
    c.scale(1, 1 + p.ears * 0.16);
    ellipse(c, 0, -0.16, 0.25, 0.36, color(-0.22));
    ellipse(c, 0, -0.13, 0.13, 0.22, color(0.25, 0.75));
    c.restore();
  }

  const skin = c.createRadialGradient(-0.3, -0.45, 0.05, 0, 0.05, 1.15);
  skin.addColorStop(0, color(0.6));
  skin.addColorStop(0.45, color(0.08));
  skin.addColorStop(1, color(-0.45));
  c.beginPath();
  for (let i = 0; i <= 90; i++) {
    const a = (i / 90) * Math.PI * 2;
    const [x, y] = [Math.cos(a), Math.sin(a)];
    const edge = 1 + m.wobble * (Math.sin(a * 5 + m.t * 7) * 0.6 + Math.sin(a * 3 - m.t * 5) * 0.4);
    c.lineTo(Math.sign(x) * Math.abs(x) ** 0.86 * 1.04 * edge, Math.sign(y) * Math.abs(y) ** 0.86 * 0.93 * edge);
  }
  c.closePath();
  c.fillStyle = skin;
  c.fill();

  const [dx, dy] = [p.x * 0.11, p.y * 0.1];
  for (const side of [-1, 1]) {
    ellipse(c, side * 0.62 + dx * 0.4, 0.2 + dy * 0.4, 0.15, 0.09, `rgba(255,92,138,${p.cheeks * 0.8})`);
    eye(c, side * 0.36 + dx, -0.1 + dy, side, p, m);
  }

  // Her mouth: a curve, or open
  c.save();
  c.translate(dx * 0.7, 0.33 + dy * 0.6);
  if (p.mouth > 0.05) {
    const [mw, mh] = [0.1 + p.mouth * 0.07 + Math.max(p.smile, 0) * 0.03, 0.02 + p.mouth * 0.17];
    c.beginPath();
    c.ellipse(0, 0, mw, mh * (p.smile > 0.8 ? 0.35 : 1), 0, Math.PI, 0);
    c.ellipse(0, 0, mw, mh, 0, 0, Math.PI);
    c.fillStyle = INK;
    c.fill();
    c.clip();
    ellipse(c, 0, mh * 0.95, mw * 0.7, mh * 0.6, "rgba(255,110,140,0.9)");
  } else {
    c.beginPath();
    c.moveTo(-0.15, -p.smile * 0.03);
    c.quadraticCurveTo(0, p.smile * 0.2, 0.15, -p.smile * 0.03);
    c.strokeStyle = INK;
    c.lineWidth = 0.045;
    c.stroke();
  }
  c.restore();
  c.restore();

  signs(c, R, m, color);
}

function eye(c: CanvasRenderingContext2D, x: number, y: number, side: number, p: Pose, m: Moment): void {
  const [rx, ry] = [0.14 * p.size, 0.185 * p.size * p.open * m.blink];
  c.save();
  c.translate(x, y);
  c.strokeStyle = INK;
  c.lineWidth = 0.05;
  if (p.dizzy > 0.5) {
    c.beginPath();
    for (let i = 0; i <= 40; i++) {
      const a = (i / 40) * Math.PI * 4.6 + (m.still ? 0 : m.t * 2.2);
      c.lineTo(Math.cos(a * side) * 0.155 * (i / 40), Math.sin(a * side) * 0.155 * (i / 40));
    }
    c.lineWidth = 0.036;
    c.stroke();
  } else if (ry < 0.035) {   // closed
    const bend = p.arc * (1 - p.open) * 0.17;
    c.beginPath();
    c.moveTo(-0.14, bend * 0.4);
    c.quadraticCurveTo(0, -bend, 0.14, bend * 0.4);
    c.stroke();
  } else {
    ellipse(c, 0, 0, rx, ry, INK);
    c.beginPath();
    c.ellipse(0, 0, rx, ry, 0, 0, Math.PI * 2);
    c.clip();
    ellipse(c, -0.045 + p.x * 0.025, -0.07 * p.size + p.y * 0.02, 0.05, 0.055, "rgba(255,255,255,0.95)");
    ellipse(c, 0.05 + p.x * 0.02, 0.07 + p.y * 0.02, 0.024, 0.026, "rgba(255,255,255,0.6)");
  }
  c.restore();
  if (p.brows > 0.05) {
    c.beginPath();
    c.moveTo(x + side * 0.15, y - 0.27 + p.worry * 0.045);
    c.lineTo(x - side * 0.1, y - 0.27 - p.worry * 0.09);
    c.strokeStyle = `rgba(7,16,25,${p.brows * 0.85})`;
    c.lineWidth = 0.045;
    c.stroke();
  }
}

/** The small signs next to her head. */
function signs(c: CanvasRenderingContext2D, R: number, m: Moment, color: (light: number, alpha?: number) => string): void {
  const seen = Math.min(1, m.markAge * 3);
  if (m.mark === "dots") {
    for (let i = 0; i < 3; i++) {
      const on = m.still ? 0.9 : 0.35 + 0.6 * Math.max(0, Math.sin(m.t * 5 - i * 0.9));
      ellipse(c, R * (0.98 + i * 0.17), -R * (0.86 + i * 0.13), R * (0.045 + i * 0.012), R * (0.045 + i * 0.012), color(0.45, on * seen));
    }
    return;
  }
  const letter = (text: string, x: number, y: number, size: number, alpha: number) => {
    c.font = `700 ${R * size}px "Space Grotesk", system-ui, sans-serif`;
    c.textAlign = "center";
    c.fillStyle = color(0.45, alpha);
    c.fillText(text, R * x, R * y);
  };
  if (m.mark === "?") letter("?", 1.27, -0.62 + (m.still ? 0 : Math.sin(m.t * 2.4) * 0.03), 0.52, seen);
  if (m.mark === "z") {
    for (let i = 0; i < 3; i++) {
      const way = m.still ? 0.2 + i * 0.3 : (m.t * 0.28 + i / 3) % 1;
      letter("z", 0.82 + way * 0.38, -0.58 - way * 0.55, 0.16 + way * 0.16, seen * Math.sin(Math.min(way * 1.05, 1) * Math.PI));
    }
  }
}

function ellipse(c: CanvasRenderingContext2D, x: number, y: number, rx: number, ry: number, fill: string): void {
  c.beginPath();
  c.ellipse(x, y, rx, Math.max(ry, 0.001), 0, 0, Math.PI * 2);
  c.fillStyle = fill;
  c.fill();
}
