import type { Places } from "../api";

/**
 * Word completion for the question box: places (states; districts for analyst
 * and above) and the data's measures, matched against the word(s) being typed.
 * All in the browser from a list loaded once — no request per keystroke, and
 * nothing about how answers are made changes. A district whose name exists in
 * two states is written with its state; the tool may still confirm which one.
 */
export interface Suggestion {
  label: string; // what the chip shows
  insert: string; // what replaces the partly typed word(s)
  start: number; // where the replaced text starts in the input
}

// Business words for what the data measures (as officials say them).
export const MEASURES = [
  "ABHA IDs created",
  "Scan & Share transactions",
  "Scan & Pay transactions",
  "health records linked",
  "facilities registered",
  "health professionals registered",
  "doctors registered",
  "active facility-bridge links",
  "bridges",
];

const MIN = 3;
const MAX = 5;

export function suggest(input: string, places: Places): Suggestion[] {
  const m = /(?:^|\s)([^\s]+(?:\s+[^\s]+)?)$/.exec(input);
  if (!m || /\s$/.test(input)) return [];
  const tail = m[1];
  const words = tail.split(/\s+/);
  // Try the last two words ("andhra pr"), then the last one ("andh").
  const tries = words.length === 2 ? [tail, words[1]] : [tail];
  const dupes = new Set<string>();
  const seen = new Set<string>();
  for (const d of places.districts) (seen.has(d.name) ? dupes : seen).add(d.name);
  for (const t of tries) {
    const lc = t.toLowerCase();
    if (lc.length < MIN) continue;
    const start = input.length - t.length;
    const out: Suggestion[] = [];
    const push = (label: string, insert: string) => {
      if (out.length < MAX && !out.some((o) => o.label === label) && insert.toLowerCase() !== lc) {
        out.push({ label, insert, start });
      }
    };
    for (const s of places.states) if (s.toLowerCase().startsWith(lc)) push(s, s);
    for (const d of places.districts) {
      if (d.name.toLowerCase().startsWith(lc)) {
        push(`${d.name} (${d.state})`, dupes.has(d.name) ? `${d.name} district of ${d.state}` : d.name);
      }
    }
    for (const x of MEASURES) {
      if (x.toLowerCase().startsWith(lc) || x.toLowerCase().split(/\s+/).some((w) => w.startsWith(lc) && lc.length >= 4)) {
        push(x, x);
      }
    }
    if (out.length) return out;
  }
  return [];
}

export function applySuggestion(input: string, s: Suggestion): string {
  return input.slice(0, s.start) + s.insert + " ";
}
