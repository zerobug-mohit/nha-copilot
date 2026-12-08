import { useMemo, useState } from "react";
import type { MetricMeta, ReportCatalogue } from "../../api";

const SHAPE: Record<string, string> = { value: "Figure", trend: "Trend", mix: "Mix", ranking: "Ranking", list: "Table" };

/** How a saved metric relates to the report's dates and place, in a few words. */
export function savedNote(m: MetricMeta): string {
  const place = m.built_for?.place && m.built_for.place !== "All India" ? ` · ${m.built_for.place}` : "";
  if (m.redatable) return `follows report dates${place}`;
  return `${m.built_for?.period ? `fixed: ${m.built_for.period}` : "all data"}${place}`;
}

/** The metric library: the user's saved metrics, then catalogue categories; drag one onto the report or tap +. */
export default function MetricLibrary({
  catalogue,
  inReport,
  onAdd,
  onDeleteMetric,
  onBuildMetric,
}: {
  catalogue: ReportCatalogue;
  inReport: Set<string>;
  onAdd: (metricId: string) => void;
  onDeleteMetric?: (metricId: string) => Promise<void>;
  onBuildMetric?: () => void;
}) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [confirmDel, setConfirmDel] = useState<string | null>(null);
  const match = (m: MetricMeta, cat: string) => {
    const s = q.trim().toLowerCase();
    return !s || `${m.title} ${cat} ${m.explainer}`.toLowerCase().includes(s);
  };
  const cats = useMemo(() => {
    return catalogue.categories
      .map((c) => ({ ...c, metrics: c.metrics.filter((m) => match(m, c.name)) }))
      .filter((c) => c.metrics.length > 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [catalogue, q]);
  const mine = (catalogue.my_metrics ?? []).filter((m) => match(m, "My metrics"));
  const mineOpen = q.trim() !== "" || open["__mine"] !== false;

  const item = (m: MetricMeta, sub: string, extra?: React.ReactNode) => (
    <li key={m.id} draggable
      onDragStart={(e) => {
        e.dataTransfer.setData("text/x-metric", m.id);
        e.dataTransfer.effectAllowed = "copy";
      }}
      className="group flex cursor-grab items-center gap-2 rounded-lg border border-line bg-surface px-2.5 py-2 text-[13px] transition hover:border-brand/50 active:cursor-grabbing"
      title={m.explainer}>
      <span className="min-w-0 flex-1">
        <span className="block truncate text-ink">{m.title}</span>
        <span className="block truncate text-[11.5px] text-ink-faint">
          {SHAPE[m.shape] ?? "Ranking"}{sub}{inReport.has(m.id) ? " · on report" : ""}
        </span>
      </span>
      {extra}
      <button type="button" onClick={() => onAdd(m.id)} aria-label={`Add ${m.title}`}
        className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-line-strong text-ink-muted transition hover:border-brand hover:bg-brand hover:text-white">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"><path d="M12 5v14M5 12h14" /></svg>
      </button>
    </li>
  );

  return (
    <div className="flex h-full flex-col">
      <div className="px-3 pb-2 pt-3">
        <h2 className="text-[13px] font-semibold text-ink">Metrics</h2>
        <p className="mb-2 text-[12px] text-ink-muted">Drag onto the report, or tap +.</p>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search metrics" aria-label="Search metrics"
          className="w-full rounded-lg border border-line-strong bg-surface px-3 py-1.5 text-[13px] outline-none placeholder:text-ink-faint focus:border-brand focus:ring-2 focus:ring-brand/15" />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        <div className="mb-1">
          <button type="button" onClick={() => setOpen((o) => ({ ...o, __mine: !mineOpen }))} aria-expanded={mineOpen}
            className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1.5 text-left text-[12px] font-semibold uppercase tracking-wide text-ink-faint hover:text-ink">
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3"
              className={`transition-transform ${mineOpen ? "rotate-90" : ""}`} aria-hidden><path d="M9 6l6 6-6 6" /></svg>
            My metrics
            <span className="ml-auto font-normal normal-case tracking-normal">{mine.length}</span>
          </button>
          {mineOpen && (
            <ul className="space-y-1 pb-1">
              {mine.map((m) => item(m, ` · ${savedNote(m)}`, onDeleteMetric && (
                confirmDel === m.id ? (
                  <span className="flex shrink-0 items-center gap-1 text-[11.5px]">
                    <button type="button" onClick={() => { setConfirmDel(null); void onDeleteMetric(m.id); }}
                      className="rounded px-1.5 py-0.5 font-medium text-danger hover:bg-surface-alt">Delete</button>
                    <button type="button" onClick={() => setConfirmDel(null)} className="rounded px-1.5 py-0.5 text-ink-muted hover:bg-surface-alt">Keep</button>
                  </span>
                ) : (
                  <button type="button" onClick={() => setConfirmDel(m.id)} aria-label={`Delete ${m.title}`} title="Delete this saved metric"
                    className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-ink-faint opacity-60 transition hover:bg-surface-alt hover:text-danger group-hover:opacity-100">
                    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" /></svg>
                  </button>
                )
              )))}
              {mine.length === 0 && !q.trim() && (
                <li className="rounded-lg border border-dashed border-line-strong px-2.5 py-2 text-[12px] text-ink-muted">
                  Ask a question in Chat, then choose <span className="font-medium text-ink">Save as metric</span> under the answer.
                </li>
              )}
              {onBuildMetric && !q.trim() && (
                <li>
                  <button type="button" onClick={onBuildMetric}
                    className="w-full rounded-lg px-2.5 py-1.5 text-left text-[12.5px] font-medium text-brand hover:bg-surface">
                    + Build a metric in Chat
                  </button>
                </li>
              )}
            </ul>
          )}
        </div>
        {cats.map((c) => {
          const isOpen = q.trim() !== "" || open[c.name] !== false;
          return (
            <div key={c.name} className="mb-1">
              <button type="button" onClick={() => setOpen((o) => ({ ...o, [c.name]: !isOpen }))} aria-expanded={isOpen}
                className="flex w-full items-center gap-1.5 rounded-md px-1.5 py-1.5 text-left text-[12px] font-semibold uppercase tracking-wide text-ink-faint hover:text-ink">
                <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3"
                  className={`transition-transform ${isOpen ? "rotate-90" : ""}`} aria-hidden><path d="M9 6l6 6-6 6" /></svg>
                {c.name}
                <span className="ml-auto font-normal normal-case tracking-normal">{c.metrics.length}</span>
              </button>
              {isOpen && (
                <ul className="space-y-1 pb-1">
                  {c.metrics.map((m) => item(m, !m.period_bound ? " · current" : ""))}
                </ul>
              )}
            </div>
          );
        })}
        {cats.length === 0 && mine.length === 0 && <p className="px-2 py-4 text-[13px] text-ink-faint">No metric matches “{q}”.</p>}
      </div>
    </div>
  );
}
