// Generates the Co-Pilot's identity mark: the thinking orb ("composing"), at rest,
// as a true vector (SVG). It uses the package's own geometry, density and colour
// rules, so it matches the live orb exactly. Re-run after changing the look:
//   node scripts/make-orb-mark.mjs
import { writeFileSync } from "node:fs";
import { MODE_FRAMES, STATE_TO_MODE, resolvePreset, scaleCounts, scaleRadii } from "thinking-orbs";

const SIZE = 64;          // the detailed preset (drawn at any size; it is a vector)
const T = 3;              // the balanced resting moment the avatar uses
const DOTS = 1.6;         // denser than live, so it reads as a solid shape
const DOT_SIZE = 1.1;
const TINT = { r: 0x26, g: 0x44, b: 0x88 }; // ABDM navy

let { mode, opts } = resolvePreset("composing", SIZE);
opts = scaleRadii(scaleCounts(opts, DOTS), DOT_SIZE);
const frame = MODE_FRAMES[STATE_TO_MODE.composing ?? mode](SIZE, T, opts);

// Light-theme ink: the tint fades toward white as `white` rises (the package's ramp).
const ramp = (c, w) => Math.round(c + (255 - c) * w);
const r2 = (n) => Math.round(n * 100) / 100;
const circles = frame.dots
  .map((d) => {
    const w = Math.min(1, Math.max(0, d.white));
    const a = d.a ?? 1;
    const fill = `rgb(${ramp(TINT.r, w)},${ramp(TINT.g, w)},${ramp(TINT.b, w)})`;
    return `<circle cx="${r2(d.x)}" cy="${r2(d.y)}" r="${r2(d.r)}" fill="${fill}"${a < 1 ? ` fill-opacity="${r2(a)}"` : ""}/>`;
  })
  .join("");
const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${SIZE} ${SIZE}" role="img" aria-label="NHA Analytics Co-Pilot">${circles}</svg>\n`;
writeFileSync(new URL("../src/assets/logos/copilot-mark.svg", import.meta.url), svg);
console.log(`copilot-mark.svg: ${frame.dots.length} dots, ${svg.length} bytes`);
