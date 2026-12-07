import { useEffect, useState } from "react";
import { fetchCompare, type Compare } from "../api";
import { pretty } from "../lib/chartEngine";
import { fmtNum } from "../lib/totals";
import { useUnits } from "../lib/units";

/** The single number of an answer, large — when the answer is one number. */
export function singleNumber(columns: string[], rows: Record<string, unknown>[]): { label: string; value: number } | null {
  if (rows.length !== 1 || columns.length !== 1) return null;
  const v = rows[0][columns[0]];
  const n = typeof v === "number" ? v : typeof v === "string" && /^-?\d+(\.\d+)?$/.test(v.trim()) ? Number(v) : NaN;
  return Number.isFinite(n) ? { label: pretty(columns[0]), value: n } : null;
}

/**
 * One-number answer as a tile. The "vs previous period" line loads AFTER the
 * answer is shown and appears only when the server finds the comparison
 * certainly like-for-like (app/chat/compare.py); otherwise just the number.
 */
export default function HeadlineTile({
  label,
  value,
  queryId,
  token,
}: {
  label: string;
  value: number;
  queryId?: string;
  token?: string;
}) {
  useUnits();
  const [cmp, setCmp] = useState<Compare | null>(null);
  useEffect(() => {
    if (!queryId || !token) return;
    let live = true;
    fetchCompare(token, queryId).then((c) => live && setCmp(c)).catch(() => {});
    return () => {
      live = false;
    };
  }, [queryId, token]);

  const up = (cmp?.change_pct ?? 0) > 0;
  return (
    <div className="mt-2.5 rounded-lg border border-line bg-surface-alt/60 px-4 py-3">
      <div className="text-[11px] font-medium uppercase tracking-wide text-ink-muted">{label}</div>
      <div className="mt-0.5 text-2xl font-semibold tabular-nums text-ink">{fmtNum(value)}</div>
      {cmp?.available && (
        <div className="mt-1 text-[12px] text-ink-muted animate-in">
          {cmp.change_pct === null || cmp.change_pct === undefined ? (
            <>vs {cmp.previous_label}: {fmtNum(cmp.previous_value ?? 0)}</>
          ) : (
            <>
              <span className={`font-semibold ${up ? "text-good-text" : cmp.change_pct < 0 ? "text-warn" : "text-ink"}`}>
                {up ? "▲" : cmp.change_pct < 0 ? "▼" : "■"} {Math.abs(cmp.change_pct)}%
              </span>{" "}
              vs {cmp.previous_label} ({fmtNum(cmp.previous_value ?? 0)})
            </>
          )}
        </div>
      )}
    </div>
  );
}
