import { useEffect, useRef, useState } from "react";
import { MODE_FRAMES, STATE_TO_MODE, resolvePreset, scaleCounts, scaleRadii, type ModeFrame } from "thinking-orbs";
import copilotMark from "../assets/logos/copilot-mark.svg";

// The identity mark's recipe (scripts/make-orb-mark.mjs): the "composing" orb on
// the detailed 64 px geometry, denser dots, ABDM navy, resting moment t = 3 s.
const GEOM = 64;
const T_REST = 3;
const TINT = { r: 0x26, g: 0x44, b: 0x88 };
const { speed: SPEED, opts: PRESET } = resolvePreset("composing", GEOM);
const OPTS = scaleRadii(scaleCounts(PRESET, 1.6), 1.1);
const FRAME = MODE_FRAMES[STATE_TO_MODE.composing] as ModeFrame;

function reducedMotion(): boolean {
  return typeof window !== "undefined" && !!window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
}

/**
 * The Co-Pilot's identity mark, alive: the same orb as copilot-mark.svg, drawn
 * crisply at any size and slowly turning. It starts on the static mark's exact
 * frame, pauses when hidden or off screen, and shows the still vector mark when
 * the visitor prefers reduced motion.
 */
export default function OrbMark({ size = 96, className = "", label = "NHA Analytics Co-Pilot" }: {
  size?: number;
  className?: string;
  label?: string;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const [still] = useState(reducedMotion);

  useEffect(() => {
    const canvas = ref.current;
    if (still || !canvas) return;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.round(size * dpr);
    canvas.height = Math.round(size * dpr);
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    const scale = (size / GEOM) * dpr;
    const ramp = (c: number, w: number) => Math.round(c + (255 - c) * w);

    const paint = (t: number) => {
      ctx.setTransform(scale, 0, 0, scale, 0, 0);
      ctx.clearRect(0, 0, GEOM, GEOM);
      for (const d of FRAME(GEOM, t, OPTS).dots) {
        const w = Math.min(1, Math.max(0, d.white));
        ctx.fillStyle = `rgba(${ramp(TINT.r, w)},${ramp(TINT.g, w)},${ramp(TINT.b, w)},${d.a ?? 1})`;
        ctx.beginPath();
        ctx.arc(d.x, d.y, d.r, 0, Math.PI * 2);
        ctx.fill();
      }
    };

    // Time runs only while the mark is visible, so it always resumes where it paused.
    let shown = 0; // seconds of animation shown so far
    let last = 0;
    let raf = 0;
    const loop = (now: number) => {
      if (last) shown += (now - last) / 1000;
      last = now;
      paint(T_REST + shown * SPEED);
      raf = requestAnimationFrame(loop);
    };
    const start = () => {
      if (raf) return;
      last = 0;
      raf = requestAnimationFrame(loop);
    };
    const stop = () => {
      cancelAnimationFrame(raf);
      raf = 0;
    };
    paint(T_REST);

    let onScreen = true;
    const io = typeof IntersectionObserver !== "undefined"
      ? new IntersectionObserver(([e]) => {
          onScreen = e.isIntersecting;
          if (onScreen && document.visibilityState !== "hidden") start();
          else stop();
        })
      : null;
    io?.observe(canvas);
    const onVis = () => (document.visibilityState === "hidden" ? stop() : onScreen && start());
    document.addEventListener("visibilitychange", onVis);
    if (!io) start();
    return () => {
      stop();
      io?.disconnect();
      document.removeEventListener("visibilitychange", onVis);
    };
  }, [size, still]);

  if (still) {
    return <img src={copilotMark} alt={label} width={size} height={size} className={className} draggable={false} />;
  }
  return <canvas ref={ref} role="img" aria-label={label} style={{ width: size, height: size }} className={className} />;
}
