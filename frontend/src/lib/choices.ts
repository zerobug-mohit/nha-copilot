/** Several picks as one plain answer: "A", "A and B", "A, B and C". */
export function joinChoices(picks: string[]): string {
  const p = picks.map((s) => s.trim()).filter(Boolean);
  if (p.length <= 1) return p[0] ?? "";
  return `${p.slice(0, -1).join(", ")} and ${p[p.length - 1]}`;
}

/** Toggle one option in a multi-select, keeping the options' own order. */
export function togglePick(picks: string[], opt: string, options: string[]): string[] {
  const next = picks.includes(opt) ? picks.filter((p) => p !== opt) : [...picks, opt];
  return options.filter((o) => next.includes(o));
}
