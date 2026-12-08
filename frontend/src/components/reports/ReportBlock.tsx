import type { ReportBlockData } from "../../api";
import { CHART_LABEL } from "../../lib/reportFormat";
import BlockChart from "./BlockChart";

export interface BlockState {
  status: "loading" | "ready" | "error";
  data?: ReportBlockData;
  error?: string;
  analysis?: { status: "waiting" | "loading" | "ready" | "error"; text?: string; source?: "model" | "code" };
}

function Headline({ data }: { data: ReportBlockData }) {
  const f = data.facts ?? {};
  const dir = f.direction as string | undefined;
  return (
    <div className="py-1">
      {f.label && <div className="text-[13px] font-medium text-ink-muted">{f.label}</div>}
      <div className="text-[30px] font-semibold leading-tight tracking-[-0.01em] text-brand tabular-nums">
        {f.value_display ?? "—"}
      </div>
      {f.previous_display && (
        <div className="mt-0.5 text-[13px] text-ink-muted">
          <span className={dir === "up" ? "text-good-text" : dir === "down" ? "text-warn" : ""}>
            {dir === "up" ? "▲" : dir === "down" ? "▼" : "■"} {f.change_pct_display ?? f.change_display}
          </span>{" "}
          vs {f.previous_period} ({f.previous_display})
        </div>
      )}
    </div>
  );
}

const iconBtn =
  "flex h-7 w-7 items-center justify-center rounded-md text-ink-faint transition hover:bg-surface-alt hover:text-ink disabled:opacity-30";

/** One metric on the report: figure or chart, what it measures, the analysis and any data notes. */
export default function ReportBlock({
  index,
  total,
  title,
  chart,
  charts,
  state,
  onChart,
  onMove,
  onRemove,
  onRetry,
  onDragStart,
  removable = true,
}: {
  removable?: boolean;
  index: number;
  total: number;
  title: string;
  chart: string;
  charts: string[];
  state: BlockState;
  onChart: (c: string) => void;
  onMove: (dir: -1 | 1) => void;
  onRemove: () => void;
  onRetry: () => void;
  onDragStart: (e: React.DragEvent) => void;
}) {
  const d = state.data;
  const notes = [d?.coverage?.note, d?.comparison_note, d?.metric.top_n ? `Top ${d.metric.top_n} shown.` : ""].filter(Boolean);
  return (
    <section className="group rounded-xl border border-line bg-surface p-4 transition hover:border-line-strong sm:p-5"
      aria-label={title}>
      <header className="flex items-start gap-2">
        <button type="button" draggable onDragStart={onDragStart} title="Drag to reorder"
          className="mt-0.5 hidden cursor-grab text-ink-faint hover:text-ink sm:block" aria-label="Drag to reorder">
          <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden>
            {[5, 12, 19].flatMap((y) => [9, 15].map((x) => <circle key={`${x}${y}`} cx={x} cy={y} r="1.6" />))}
          </svg>
        </button>
        <div className="min-w-0 flex-1">
          <h3 className="text-[15px] font-semibold text-ink">
            <span className="mr-1.5 text-ink-faint tabular-nums">{index + 1}.</span>
            {title}
            {d?.metric.custom && (
              <span className="ml-2 rounded-full bg-surface-alt px-2 py-0.5 align-middle text-[11px] font-medium text-ink-muted">Saved metric</span>
            )}
          </h3>
          <p className="text-[12.5px] text-ink-muted">
            {d ? `${d.period_label} · ${d.place ?? "All India"}` : "Loading…"}
          </p>
        </div>
        <div className="flex items-center gap-0.5">
          <button type="button" className={iconBtn} disabled={index === 0} onClick={() => onMove(-1)} aria-label="Move up">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M6 15l6-6 6 6" /></svg>
          </button>
          <button type="button" className={iconBtn} disabled={index === total - 1} onClick={() => onMove(1)} aria-label="Move down">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round"><path d="M6 9l6 6 6-6" /></svg>
          </button>
          {removable && (
            <button type="button" className={iconBtn} onClick={onRemove} aria-label="Remove from report">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round"><path d="M6 6l12 12M18 6L6 18" /></svg>
            </button>
          )}
        </div>
      </header>

      {charts.length > 1 && (
        <div className="mt-3 flex w-fit rounded-lg bg-surface-alt p-0.5" role="group" aria-label="Chart type">
          {charts.map((c) => (
            <button key={c} type="button" onClick={() => onChart(c)} aria-pressed={chart === c}
              className={`rounded-md px-2.5 py-0.5 text-[12.5px] transition ${chart === c ? "bg-surface font-medium text-brand shadow-soft" : "text-ink-muted hover:text-ink"}`}>
              {CHART_LABEL[c] ?? c}
            </button>
          ))}
        </div>
      )}

      <div className="mt-3">
        {state.status === "loading" && <div className="h-24 animate-pulse rounded-lg bg-surface-alt" />}
        {state.status === "error" && (
          <div className="rounded-lg border border-warn-border bg-warn-bg px-3 py-2 text-[13px] text-warn">
            {state.error}{" "}
            <button type="button" onClick={onRetry} className="font-medium underline underline-offset-2">Try again</button>
          </div>
        )}
        {state.status === "ready" && d && (d.error ? (
          <div className="rounded-lg border border-gold-border bg-gold-bg px-3 py-2 text-[13px] text-ink">{d.error}</div>
        ) : d.metric.shape === "value" ? <Headline data={d} /> : <BlockChart block={d} chart={chart} />)}
      </div>

      {d && !d.error && (
        <div className="mt-3 space-y-2 text-[13.5px] leading-relaxed">
          <p className="text-ink-muted"><span className="font-medium text-ink">What this measures. </span>{d.metric.explainer}</p>
          <div>
            <span className="font-medium text-ink">Analysis. </span>
            {state.analysis?.status === "ready" ? (
              <span className="text-ink">{state.analysis.text}</span>
            ) : state.analysis?.status === "error" ? (
              <span className="text-ink-faint">Could not write the analysis.</span>
            ) : (
              <span className="shimmer-text">{state.analysis?.status === "loading" ? "Writing the analysis…" : "Queued…"}</span>
            )}
          </div>
          {notes.map((n) => (
            <p key={n} className="text-[12.5px] italic text-ink-faint">{n}</p>
          ))}
        </div>
      )}
    </section>
  );
}
