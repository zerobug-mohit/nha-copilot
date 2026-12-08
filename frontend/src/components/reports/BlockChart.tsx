import {
  Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, LabelList, Line, LineChart, Pie, PieChart,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
} from "recharts";
import type { ReportBlockData } from "../../api";
import { axisValue, displayValue, pairs, pieSlices, type Unit } from "../../lib/reportFormat";

const NAVY = "#264488";
const SERIES = ["#264488", "#3a7bd5", "#1baf7a", "#eda100", "#e34948", "#6b7280"];
const AXIS = "#6b7280";
const GRID = "#e5e7eb";
const MAX_BARS = 12;

function Tip({ active, payload, unit }: any) {
  if (!active || !payload?.length) return null;
  const p = payload[0];
  return (
    <div className="rounded-lg border border-line bg-surface px-3 py-2 text-[12px] shadow-pop">
      <div className="font-medium text-ink">{p.payload.label}</div>
      <div className="tabular-nums text-ink-muted">{displayValue(Number(p.value), unit)}</div>
    </div>
  );
}

/** One block's chart, drawn from the server's rows (bar, line, area, pie or table). */
function cell(v: unknown): string {
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "number") return v.toLocaleString("en-IN", { maximumFractionDigits: 2 });
  return String(v);
}

/** A saved metric's result as it came back: every column, nothing derived (no totals or shares). */
function PlainTable({ block }: { block: ReportBlockData }) {
  const cols = block.columns ?? [];
  const rows = block.rows ?? [];
  if (!rows.length) return <p className="py-6 text-center text-[13px] text-ink-faint">No data for this period.</p>;
  return (
    <div className="max-h-80 overflow-auto rounded-lg border border-line">
      <table className="min-w-full text-[13px]">
        <thead className="sticky top-0 bg-surface-alt text-left text-ink-muted">
          <tr>{cols.map((c) => <th key={c} className="whitespace-nowrap px-3 py-2 font-medium">{c.replace(/_/g, " ").replace(/^./, (x) => x.toUpperCase())}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-t border-line/70">
              {cols.map((c) => (
                <td key={c} className={`px-3 py-1.5 text-ink ${typeof r[c] === "number" ? "text-right tabular-nums" : ""}`}>{cell(r[c])}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function BlockChart({ block, chart }: { block: ReportBlockData; chart: string }) {
  const unit = block.metric.unit as Unit;
  if (block.metric.shape === "list") return <PlainTable block={block} />;
  const data = pairs(block.columns, block.rows);
  if (!data.length) return <p className="py-6 text-center text-[13px] text-ink-faint">No data for this period.</p>;
  const isTrend = block.metric.shape === "trend";
  const additive = block.metric.additive !== false; // a total of averages or rates means nothing

  if (chart === "table") {
    const total = data.reduce((s, x) => s + x.value, 0);
    const shares = !isTrend && additive && !block.metric.top_n && total > 0;
    return (
      <div className="max-h-80 overflow-auto rounded-lg border border-line">
        <table className="min-w-full text-[13px]">
          <thead className="sticky top-0 bg-surface-alt text-left text-ink-muted">
            <tr>
              <th className="px-3 py-2 font-medium">{block.metric.label_name ?? (block.columns?.[0] ?? "").replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase())}</th>
              <th className="px-3 py-2 text-right font-medium">{block.metric.measure || "Value"}</th>
              {shares && <th className="px-3 py-2 text-right font-medium">Share</th>}
            </tr>
          </thead>
          <tbody>
            {data.map((r, i) => (
              <tr key={i} className="border-t border-line/70">
                <td className="px-3 py-1.5 text-ink">{r.label}</td>
                <td className="px-3 py-1.5 text-right tabular-nums text-ink">{displayValue(r.value, unit)}</td>
                {shares && <td className="px-3 py-1.5 text-right tabular-nums text-ink-muted">{((r.value / total) * 100).toFixed(1)}%</td>}
              </tr>
            ))}
            {!isTrend && additive && !block.metric.top_n && data.length > 1 && (
              <tr className="border-t-2 border-line-strong font-semibold">
                <td className="px-3 py-1.5">Total</td>
                <td className="px-3 py-1.5 text-right tabular-nums">{displayValue(total, unit)}</td>
                {shares && <td className="px-3 py-1.5 text-right">100%</td>}
              </tr>
            )}
          </tbody>
        </table>
      </div>
    );
  }

  if (chart === "pie") {
    const slices = pieSlices(data);
    const total = slices.reduce((s, x) => s + x.value, 0) || 1;
    return (
      <div className="flex flex-col items-center gap-3 sm:flex-row">
        <div className="h-56 w-full sm:w-1/2">
          <ResponsiveContainer>
            <PieChart>
              <Tooltip content={<Tip unit={unit} />} />
              <Pie data={slices} dataKey="value" nameKey="label" innerRadius="45%" outerRadius="85%" paddingAngle={1.5}
                isAnimationActive={false}>
                {slices.map((_, i) => <Cell key={i} fill={SERIES[i % SERIES.length]} stroke="#fff" strokeWidth={2} />)}
              </Pie>
            </PieChart>
          </ResponsiveContainer>
        </div>
        <ul className="w-full space-y-1.5 text-[13px] sm:w-1/2">
          {slices.map((s, i) => (
            <li key={s.label} className="flex items-center gap-2">
              <span className="h-2.5 w-2.5 shrink-0 rounded-full" style={{ background: SERIES[i % SERIES.length] }} />
              <span className="min-w-0 flex-1 truncate text-ink">{s.label}</span>
              <span className="tabular-nums text-ink-muted">{displayValue(s.value, unit)}</span>
              <span className="w-12 text-right tabular-nums text-ink-faint">{((s.value / total) * 100).toFixed(1)}%</span>
            </li>
          ))}
        </ul>
      </div>
    );
  }

  if (isTrend && (chart === "line" || chart === "area" || chart === "bar")) {
    const short = data.map((d) => ({ ...d, tick: d.label.replace("Week of ", "") }));
    const common = (
      <>
        <CartesianGrid stroke={GRID} vertical={false} />
        <XAxis dataKey="tick" tick={{ fontSize: 11, fill: AXIS }} interval="preserveStartEnd" minTickGap={18} />
        <YAxis tick={{ fontSize: 11, fill: AXIS }} tickFormatter={(v) => axisValue(v, unit)} width={52} />
        <Tooltip content={<Tip unit={unit} />} />
      </>
    );
    return (
      <div className="h-60 w-full">
        <ResponsiveContainer>
          {chart === "bar" ? (
            <BarChart data={short} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
              {common}
              <Bar dataKey="value" fill={NAVY} radius={[3, 3, 0, 0]} isAnimationActive={false} />
            </BarChart>
          ) : chart === "area" ? (
            <AreaChart data={short} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
              {common}
              <Area dataKey="value" stroke={NAVY} fill={NAVY} fillOpacity={0.12} strokeWidth={2} isAnimationActive={false} />
            </AreaChart>
          ) : (
            <LineChart data={short} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
              {common}
              <Line dataKey="value" stroke={NAVY} strokeWidth={2} dot={{ r: 2 }} isAnimationActive={false} />
            </LineChart>
          )}
        </ResponsiveContainer>
      </div>
    );
  }

  // Horizontal bars for rankings and mixes: the top items (the table view shows all).
  const top = data.slice(0, MAX_BARS);
  return (
    <div style={{ height: Math.max(160, top.length * 26 + 30) }} className="w-full">
      <ResponsiveContainer>
        <BarChart data={top} layout="vertical" margin={{ top: 0, right: 56, bottom: 0, left: 4 }} barCategoryGap="22%">
          <CartesianGrid stroke={GRID} horizontal={false} />
          <XAxis type="number" tick={{ fontSize: 11, fill: AXIS }} tickFormatter={(v) => axisValue(v, unit)} />
          <YAxis type="category" dataKey="label" width={150} tick={{ fontSize: 11, fill: AXIS }}
            tickFormatter={(s: string) => (s.length > 24 ? `${s.slice(0, 23)}…` : s)} />
          <Tooltip content={<Tip unit={unit} />} cursor={{ fill: "rgba(38,68,136,0.06)" }} />
          <Bar dataKey="value" fill={NAVY} radius={[0, 4, 4, 0]} isAnimationActive={false}>
            <LabelList dataKey="value" position="right" formatter={(v: any) => axisValue(Number(v), unit)}
              style={{ fontSize: 11, fill: AXIS }} />
          </Bar>
        </BarChart>
      </ResponsiveContainer>
      {data.length > MAX_BARS && (
        <p className="mt-1 text-[12px] text-ink-faint">Top {MAX_BARS} of {data.length} shown; switch to Table for all.</p>
      )}
    </div>
  );
}
