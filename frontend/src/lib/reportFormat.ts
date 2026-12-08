// Pure helpers for the Report Builder (formatting, dates, chart data). Numbers
// come from the server; these only format and group them for display.
import { compact } from "./chartEngine";
import { fmtNum } from "./totals";

export type Unit = "count" | "rupees" | "percent";

export function displayValue(v: number, unit: Unit): string {
  if (unit === "percent") return `${v.toFixed(1)}%`;
  if (unit === "rupees") return `₹${fmtNum(Math.round(v))}`;
  return fmtNum(v);
}

export function axisValue(v: number, unit: Unit): string {
  if (unit === "percent") return `${Math.round(v)}%`;
  return (unit === "rupees" ? "₹" : "") + compact(v);
}

/** The API's end date is exclusive; the date picker shows the last day included. */
export function toInclusive(endExclusive: string): string {
  const d = new Date(`${endExclusive}T00:00:00`);
  d.setDate(d.getDate() - 1);
  return iso(d);
}

export function toExclusive(endInclusive: string): string {
  const d = new Date(`${endInclusive}T00:00:00`);
  d.setDate(d.getDate() + 1);
  return iso(d);
}

function iso(d: Date): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** Rows as (label, value) pairs: the first column labels, "value" measures. */
export function pairs(columns: string[] = [], rows: Record<string, unknown>[] = []): { label: string; value: number }[] {
  const lab = columns[0] ?? "label";
  return rows.map((r) => ({ label: String(r[lab] ?? "—"), value: Number(r.value) || 0 }));
}

/** Pie: the top five slices and the rest as "Others" (summed from the rows). */
export function pieSlices(p: { label: string; value: number }[]): { label: string; value: number }[] {
  if (p.length <= 6) return p;
  const rest = p.slice(5).reduce((s, x) => s + x.value, 0);
  return [...p.slice(0, 5), { label: "Others", value: rest }];
}

let seq = 0;
export function newKey(): string {
  seq += 1;
  return `b${Date.now().toString(36)}${seq}`;
}

export const CHART_LABEL: Record<string, string> = {
  tile: "Figure", bar: "Bar", line: "Line", area: "Area", pie: "Pie", table: "Table",
};

/** A metric name from the confirmed restatement ("You want to know the total number of …" → "Total number of …"). */
export function metricName(s: string): string {
  let t = (s || "").trim()
    .replace(/^(you|the user)\s+(want|wants|would like|are asking|asked|is asking)\s+(to\s+(know|see|find|get|understand)\s+)?((about|for)\s+)?/i, "")
    .replace(/^the\s+/i, "")
    .replace(/[?.!\s]+$/, "");
  return t ? t[0].toUpperCase() + t.slice(1) : t;
}
