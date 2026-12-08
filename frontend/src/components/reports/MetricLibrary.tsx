import { useMemo, useState } from "react";
import type { ReportCatalogue } from "../../api";

/** The metric library: categories of catalogue metrics; drag one onto the report or tap +. */
export default function MetricLibrary({
  catalogue,
  inReport,
  onAdd,
}: {
  catalogue: ReportCatalogue;
  inReport: Set<string>;
  onAdd: (metricId: string) => void;
}) {
  const [q, setQ] = useState("");
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const cats = useMemo(() => {
    const s = q.trim().toLowerCase();
    return catalogue.categories
      .map((c) => ({ ...c, metrics: c.metrics.filter((m) => !s || `${m.title} ${c.name} ${m.explainer}`.toLowerCase().includes(s)) }))
      .filter((c) => c.metrics.length > 0);
  }, [catalogue, q]);

  return (
    <div className="flex h-full flex-col">
      <div className="px-3 pb-2 pt-3">
        <h2 className="text-[13px] font-semibold text-ink">Metrics</h2>
        <p className="mb-2 text-[12px] text-ink-muted">Drag onto the report, or tap +.</p>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search metrics" aria-label="Search metrics"
          className="w-full rounded-lg border border-line-strong bg-surface px-3 py-1.5 text-[13px] outline-none placeholder:text-ink-faint focus:border-brand focus:ring-2 focus:ring-brand/15" />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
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
                  {c.metrics.map((m) => {
                    const used = inReport.has(m.id);
                    return (
                      <li key={m.id} draggable
                        onDragStart={(e) => {
                          e.dataTransfer.setData("text/x-metric", m.id);
                          e.dataTransfer.effectAllowed = "copy";
                        }}
                        className="group flex cursor-grab items-center gap-2 rounded-lg border border-line bg-surface px-2.5 py-2 text-[13px] transition hover:border-brand/50 active:cursor-grabbing"
                        title={m.explainer}>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-ink">{m.title}</span>
                          <span className="block text-[11.5px] text-ink-faint">
                            {m.shape === "value" ? "Figure" : m.shape === "trend" ? "Trend" : m.shape === "mix" ? "Mix" : "Ranking"}
                            {!m.period_bound ? " · current" : ""}
                            {used ? " · on report" : ""}
                          </span>
                        </span>
                        <button type="button" onClick={() => onAdd(m.id)} aria-label={`Add ${m.title}`}
                          className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-line-strong text-ink-muted transition hover:border-brand hover:bg-brand hover:text-white">
                          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"><path d="M12 5v14M5 12h14" /></svg>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </div>
          );
        })}
        {cats.length === 0 && <p className="px-2 py-4 text-[13px] text-ink-faint">No metric matches “{q}”.</p>}
      </div>
    </div>
  );
}
