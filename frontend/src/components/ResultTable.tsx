import { exportToExcel } from "../lib/exportExcel";
import { pretty } from "../lib/chartEngine";
import { columnTotals, formatTotal, fmtNum } from "../lib/totals";

export default function ResultTable({
  columns,
  rows,
  query,
  shown = 100,
  moreOnServer = false,
}: {
  columns: string[];
  rows: Record<string, unknown>[];
  query?: string;
  /** How many rows to show (the "Next 100 rows" pill raises it). */
  shown?: number;
  /** More rows exist beyond those loaded (a list cut at the guardrail cap). */
  moreOnServer?: boolean;
}) {
  if (!rows || rows.length === 0) return null;
  const totals = columnTotals(columns, rows);
  // A total over a partly loaded list would mislead: show it only for the complete list.
  const showTotals = !moreOnServer && rows.length > 1 && Object.values(totals).some((v) => v !== null);
  const visible = Math.min(shown, rows.length);
  return (
    <div className="mt-3">
      <div className="mb-1.5 flex justify-end">
        <button
          onClick={() => exportToExcel({ title: "Result", columns, rows, query })}
          className="inline-flex items-center gap-1 rounded border border-line px-2 py-1 text-[11px] font-medium text-ink-muted transition hover:border-brand hover:text-brand"
          title="Download as formatted Excel"
        >
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3" />
          </svg>
          Excel
        </button>
      </div>
      <div className="overflow-x-auto rounded border border-line">
      <table className="min-w-full border-collapse text-[13px]">
        <thead>
          <tr className="bg-surface-alt">
            {columns.map((c) => (
              <th
                key={c}
                className="whitespace-nowrap border-b border-line px-3 py-2 text-left font-semibold text-ink-muted"
              >
                {pretty(c)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, visible).map((row, i) => (
            <tr key={i} className="border-b border-line/60 last:border-0 hover:bg-brand-light/40">
              {columns.map((c) => (
                <td key={c} className="whitespace-nowrap px-3 py-1.5 tabular-nums text-ink">
                  {formatCell(row[c])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
        {showTotals && (
          <tfoot>
            <tr className="border-t-2 border-line-strong bg-surface-alt font-semibold">
              {columns.map((c, i) => (
                <td key={c} className="whitespace-nowrap px-3 py-1.5 tabular-nums text-ink">
                  {totals[c] !== null ? formatTotal(totals[c] as number) : i === 0 ? "Total" : ""}
                </td>
              ))}
            </tr>
          </tfoot>
        )}
      </table>
        {(rows.length > visible || moreOnServer) && (
          <div className="bg-surface-alt px-3 py-1.5 text-[12px] text-ink-muted">
            Showing 1–{visible.toLocaleString("en-IN")} of {rows.length.toLocaleString("en-IN")}
            {moreOnServer ? "+" : ""} rows
            {showTotals && rows.length > visible ? ` (the total covers all ${rows.length.toLocaleString("en-IN")})` : ""}.
          </div>
        )}
      </div>
    </div>
  );
}

function formatCell(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "number") return fmtNum(v);
  return String(v);
}
