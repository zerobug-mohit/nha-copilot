import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  deleteMetric, deleteSavedReport, exportReport, fetchFixedReport, fetchReportAnalysis, fetchReportBlock,
  fetchReportCatalogue, fetchReportSummary, getSavedReport, listSavedReports, saveReportSpec,
  type BlockSpec, type MetricMeta, type ReportCatalogue,
} from "../../api";
import abdmLogo from "../../assets/logos/abdm.png";
import nhaLogo from "../../assets/logos/nha.svg";
import { newKey, toExclusive, toInclusive } from "../../lib/reportFormat";
import MetricLibrary from "./MetricLibrary";
import ReportBlock, { type BlockState } from "./ReportBlock";

type Mode = "custom" | "weekly" | "monthly";
interface Item { key: string; metric: string; chart: string }
interface Saved { title: string; mode: Mode; start: string; end: string; state: number | null; custom: Item[]; savedId?: number | null; savedSig?: string }
interface SavedRow { id: number; title: string; updated: number }
/** What a saved report keeps: a change to any of it means "not saved" again. */
const specSig = (title: string, start: string, end: string, state: number | null, items: { metric: string; chart: string }[]) =>
  JSON.stringify([title, start, end, state, items.map((i) => [i.metric, i.chart])]);
interface Summary { status: "idle" | "loading" | "ready" | "error"; summary?: string; highlights?: string[] }

const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
function addDays(s: string, n: number): string {
  const d = new Date(`${s}T00:00:00`);
  d.setDate(d.getDate() + n);
  return iso(d);
}
function monday(s: string): string {
  const d = new Date(`${s}T00:00:00`);
  d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
  return iso(d);
}
function monthRange(ym: string): [string, string] {
  const [y, m] = ym.split("-").map(Number);
  return [iso(new Date(y, m - 1, 1)), iso(new Date(y, m, 1))];
}

/** Report Builder (experimental): build a report from catalogue metrics, or open the fixed weekly / monthly one. */
export default function ReportBuilder({ token, username, onBuildMetric }: {
  token: string; username: string; onBuildMetric?: () => void;
}) {
  const storeKey = `nha.report.${username}`;
  const [cat, setCat] = useState<ReportCatalogue | null>(null);
  const [loadError, setLoadError] = useState("");
  const [title, setTitle] = useState("ABDM Report");
  const [mode, setMode] = useState<Mode>("custom");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState(""); // exclusive
  const [stateCode, setStateCode] = useState<number | null>(null);
  const [custom, setCustom] = useState<Item[]>([]);
  const [fixed, setFixed] = useState<Item[]>([]);
  const [states, setStates] = useState<Record<string, BlockState>>({});
  const [summary, setSummary] = useState<Summary>({ status: "idle" });
  const [exporting, setExporting] = useState<"" | "pdf" | "docx">("");
  const [exportError, setExportError] = useState("");
  const [showLibrary, setShowLibrary] = useState(false);
  const [dropAt, setDropAt] = useState<number | null>(null);
  // Saved reports (the spec only: numbers are always recomputed)
  const [savedId, setSavedId] = useState<number | null>(null);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "error">("idle");
  const [savedSig, setSavedSig] = useState("");
  const [saveError, setSaveError] = useState("");
  const [menu, setMenu] = useState(false);
  const [savedList, setSavedList] = useState<SavedRow[] | null>(null);
  const [confirmDel, setConfirmDel] = useState<number | null>(null);
  const menuRef = useRef<HTMLDivElement>(null);
  const items = mode === "custom" ? custom : fixed;
  const setItems = mode === "custom" ? setCustom : setFixed;
  const metaById = useMemo(() => {
    const m: Record<string, MetricMeta> = {};
    cat?.categories.forEach((c) => c.metrics.forEach((x) => (m[x.id] = x)));
    cat?.my_metrics?.forEach((x) => (m[x.id] = x));
    return m;
  }, [cat]);

  // ---- load the catalogue and the saved report --------------------------------------------------
  useEffect(() => {
    fetchReportCatalogue(token).then((c) => {
      setCat(c);
      let saved: Saved | null = null;
      try { saved = JSON.parse(localStorage.getItem(storeKey) || "null"); } catch { /* ignore */ }
      setTitle(saved?.title ?? "ABDM Report");
      setStart(saved?.start ?? c.default_period.start);
      setEnd(saved?.end ?? c.default_period.end);
      setStateCode(saved?.state ?? null);
      setCustom(saved?.custom ?? []);
      setSavedId(saved?.savedId ?? null);
      setSavedSig(saved?.savedSig ?? "");
      if (saved?.mode && saved.mode !== "custom") void openFixed(saved.mode, saved.start, saved.end, c);
    }).catch((e) => setLoadError(String(e.message || e)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  useEffect(() => {
    if (!cat || !start) return;
    const s: Saved = { title, mode, start, end, state: stateCode, custom, savedId, savedSig };
    localStorage.setItem(storeKey, JSON.stringify(s));
  }, [cat, title, mode, start, end, stateCode, custom, storeKey, savedId, savedSig]);

  // close the My reports menu on an outside click
  useEffect(() => {
    if (!menu) return;
    const close = (e: MouseEvent) => { if (!menuRef.current?.contains(e.target as Node)) { setMenu(false); setConfirmDel(null); } };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [menu]);

  // ---- compute blocks; analyses one at a time (the local model takes one request at a time) ------
  const sig = (it: Item) => `${it.metric}|${start}|${end}|${stateCode ?? ""}`;
  const spec = useCallback((it: Item): BlockSpec => ({ metric: it.metric, start, end, state_code: stateCode, chart: it.chart }),
    [start, end, stateCode]);
  const queue = useRef<{ key: string; spec: BlockSpec }[]>([]);
  const running = useRef(false);
  const loaded = useRef<Record<string, string>>({});

  const pump = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    while (queue.current.length) {
      const job = queue.current.shift()!;
      setStates((s) => ({ ...s, [job.key]: { ...s[job.key], analysis: { status: "loading" } } }));
      try {
        const a = await fetchReportAnalysis(token, job.spec);
        setStates((s) => ({ ...s, [job.key]: { ...s[job.key], analysis: { status: "ready", text: a.text, source: a.source } } }));
      } catch {
        setStates((s) => ({ ...s, [job.key]: { ...s[job.key], analysis: { status: "error" } } }));
      }
    }
    running.current = false;
  }, [token]);

  const load = useCallback((it: Item) => {
    const sp = spec(it);
    loaded.current[it.key] = sig(it);
    setStates((s) => ({ ...s, [it.key]: { status: "loading", analysis: { status: "waiting" } } }));
    fetchReportBlock(token, sp).then((data) => {
      if (loaded.current[it.key] !== `${sp.metric}|${sp.start}|${sp.end}|${sp.state_code ?? ""}`) return;
      setStates((s) => ({ ...s, [it.key]: { status: "ready", data, analysis: data.error ? undefined : { status: "waiting" } } }));
      if (!data.error) {
        queue.current = queue.current.filter((q) => q.key !== it.key);
        queue.current.push({ key: it.key, spec: sp });
        void pump();
      }
    }).catch((e) => setStates((s) => ({ ...s, [it.key]: { status: "error", error: String(e.message || e) } })));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spec, token, pump]);

  useEffect(() => {
    if (!cat || !start || !end) return;
    items.forEach((it) => { if (loaded.current[it.key] !== sig(it)) load(it); });
    setSummary({ status: "idle" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [items, start, end, stateCode, cat]);

  // ---- editing ------------------------------------------------------------------------------------
  function add(metricId: string, at?: number) {
    const m = metaById[metricId];
    if (!m || mode !== "custom") return;
    const it = { key: newKey(), metric: metricId, chart: m.charts[0] };
    setCustom((xs) => { const n = xs.slice(); n.splice(at ?? n.length, 0, it); return n; });
    setShowLibrary(false);
  }
  function move(from: number, to: number) {
    setItems((xs) => {
      if (to < 0 || to >= xs.length || from === to) return xs;
      const n = xs.slice();
      const [x] = n.splice(from, 1);
      n.splice(to, 0, x);
      return n;
    });
  }
  function onDrop(e: React.DragEvent, at: number) {
    e.preventDefault();
    setDropAt(null);
    const metric = e.dataTransfer.getData("text/x-metric");
    const key = e.dataTransfer.getData("text/x-block");
    if (metric) add(metric, at);
    else if (key) {
      const from = items.findIndex((x) => x.key === key);
      if (from >= 0) move(from, at > from ? at - 1 : at);
    }
  }

  // ---- modes and periods --------------------------------------------------------------------------
  async function openFixed(kind: "weekly" | "monthly", s?: string, en?: string, c = cat) {
    if (!c) return;
    const period = kind === "weekly" ? c.periods.weekly : c.periods.monthly;
    const r = await fetchFixedReport(token, kind, s ?? period.start, en ?? period.end);
    setMode(kind);
    setStart(r.start);
    setEnd(r.end);
    setTitle(r.title);
    setFixed(r.blocks.map((b) => ({ key: newKey(), metric: b.metric, chart: b.chart })));
  }
  function switchMode(m: Mode) {
    if (m === mode) return;
    if (m === "custom") { setMode("custom"); setTitle((t) => (/^ABDM (Weekly|Monthly) Report$/.test(t) ? "ABDM Report" : t)); }
    else void openFixed(m);
  }

  // ---- my metrics and saved reports ------------------------------------------------------------
  async function removeMetric(id: string) {
    await deleteMetric(token, id).catch(() => undefined);
    setCat((c) => (c ? { ...c, my_metrics: c.my_metrics.filter((m) => m.id !== id) } : c));
    items.filter((it) => it.metric === id).forEach((it) => load(it)); // its blocks now say it was deleted
  }
  async function saveReport() {
    setSaveState("saving");
    setSaveError("");
    try {
      const r = await saveReportSpec(token, {
        id: savedId, title, start, end, state_code: stateCode,
        blocks: custom.map((it) => ({ metric: it.metric, chart: it.chart })),
      });
      setSavedId(r.id);
      setSavedSig(specSig(title, start, end, stateCode, custom));
      setSaveState("idle");
      setSavedList(null);
    } catch (e: any) {
      setSaveError(String(e.message || e));
      setSaveState("error");
    }
  }
  async function openMenu() {
    setMenu((m) => !m);
    setConfirmDel(null);
    try { setSavedList((await listSavedReports(token)).reports); } catch { setSavedList([]); }
  }
  async function openSaved(id: number) {
    setMenu(false);
    try {
      const r = await getSavedReport(token, id);
      setMode("custom");
      setTitle(r.spec.title);
      setStart(r.spec.start);
      setEnd(r.spec.end);
      setStateCode(r.spec.state_code ?? null);
      const its = r.spec.blocks.map((b) => ({ key: newKey(), metric: b.metric, chart: b.chart ?? metaById[b.metric]?.charts[0] ?? "table" }));
      setCustom(its);
      setSavedId(r.id);
      setSavedSig(specSig(r.spec.title, r.spec.start, r.spec.end, r.spec.state_code ?? null, its));
      setSummary({ status: "idle" });
      setSaveState("idle");
    } catch (e: any) {
      setSaveError(String(e.message || e));
      setSaveState("error");
    }
  }
  async function removeSaved(id: number) {
    setConfirmDel(null);
    await deleteSavedReport(token, id).catch(() => undefined);
    setSavedList((xs) => (xs ?? []).filter((x) => x.id !== id));
    if (savedId === id) setSavedId(null);
  }
  function newReport() {
    setMenu(false);
    setMode("custom");
    setTitle("ABDM Report");
    setCustom([]);
    setSavedId(null);
    setSavedSig("");
    setSummary({ status: "idle" });
    setSaveState("idle");
  }

  async function doExport(fmt: "pdf" | "docx") {
    setExporting(fmt);
    setExportError("");
    try {
      await exportReport(token, fmt, title, items.map(spec), true);
    } catch (e: any) {
      setExportError(String(e.message || e));
    } finally {
      setExporting("");
    }
  }
  async function writeSummary() {
    setSummary({ status: "loading" });
    try {
      const s = await fetchReportSummary(token, items.map(spec));
      setSummary({ status: "ready", summary: s.summary, highlights: s.highlights });
    } catch {
      setSummary({ status: "error" });
    }
  }

  if (loadError) return <p className="p-6 text-[14px] text-danger">Could not load the Report Builder: {loadError}</p>;
  if (!cat) return <div className="p-6"><div className="h-40 animate-pulse rounded-xl bg-surface-alt" /></div>;

  const inReport = new Set(items.map((i) => i.metric));
  const place = stateCode == null ? "All India" : cat.states.find((s) => s.code === stateCode)?.name ?? "All India";
  const lastDay = end ? toInclusive(end) : "";
  const field = "rounded-lg border border-line-strong bg-surface px-2.5 py-1.5 text-[13px] text-ink outline-none focus:border-brand focus:ring-2 focus:ring-brand/15";

  return (
    <div className="flex h-full min-h-0">
      {mode === "custom" && (
        <aside className={`${showLibrary ? "fixed inset-0 z-30 block bg-surface" : "hidden"} w-full shrink-0 border-r border-line bg-surface-alt/50 lg:static lg:block lg:w-72`}>
          {showLibrary && (
            <button type="button" onClick={() => setShowLibrary(false)} className="absolute right-3 top-3 z-10 rounded-md px-2 py-1 text-[13px] text-brand lg:hidden">
              Done
            </button>
          )}
          <MetricLibrary catalogue={cat} inReport={inReport} onAdd={(id) => add(id)}
            onDeleteMetric={removeMetric} onBuildMetric={onBuildMetric} />
        </aside>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        {/* Controls */}
        <div className="flex flex-wrap items-center gap-2 border-b border-line bg-surface px-3 py-2.5 sm:px-5">
          <div className="flex rounded-[10px] bg-surface-alt p-[3px]" role="tablist" aria-label="Report type">
            {(["custom", "weekly", "monthly"] as Mode[]).map((m) => (
              <button key={m} type="button" role="tab" aria-selected={mode === m} onClick={() => switchMode(m)}
                className={`rounded-lg px-3 py-1 text-[13px] font-medium capitalize transition ${mode === m ? "bg-surface text-brand shadow-soft" : "text-ink-muted hover:text-ink"}`}>
                {m}
              </button>
            ))}
          </div>
          {mode === "custom" && (
            <>
              <input type="date" className={field} value={start} min={cat.data_window.from} max={cat.data_window.to}
                onChange={(e) => e.target.value && e.target.value < end && setStart(e.target.value)} aria-label="From" />
              <span className="text-[13px] text-ink-faint">to</span>
              <input type="date" className={field} value={lastDay} min={start} max={cat.data_window.to}
                onChange={(e) => e.target.value && e.target.value >= start && setEnd(toExclusive(e.target.value))} aria-label="To" />
            </>
          )}
          {mode === "weekly" && (
            <input type="date" className={field} value={start} max={cat.data_window.to} aria-label="Week starting"
              title="Pick any day: the week runs Monday to Sunday"
              onChange={(e) => { if (!e.target.value) return; const s = monday(e.target.value); void openFixed("weekly", s, addDays(s, 7)); }} />
          )}
          {mode === "monthly" && (
            <input type="month" className={field} value={start.slice(0, 7)} max={cat.data_window.to.slice(0, 7)} aria-label="Month"
              onChange={(e) => { if (!e.target.value) return; const [s, en] = monthRange(e.target.value); void openFixed("monthly", s, en); }} />
          )}
          <select className={`${field} max-w-[12rem]`} value={stateCode ?? ""} aria-label="State"
            onChange={(e) => setStateCode(e.target.value ? Number(e.target.value) : null)}>
            <option value="">All India</option>
            {cat.states.map((s) => <option key={s.code} value={s.code}>{s.name}</option>)}
          </select>
          <div className="ml-auto flex items-center gap-2">
            {mode === "custom" && (
              <button type="button" onClick={() => setShowLibrary(true)} className="rounded-lg border border-line-strong px-3 py-1.5 text-[13px] font-medium text-ink-muted lg:hidden">
                + Metrics
              </button>
            )}
            <div className="relative" ref={menuRef}>
              <button type="button" onClick={openMenu} aria-expanded={menu} aria-haspopup="menu"
                className="flex items-center gap-1 rounded-lg border border-line-strong px-3 py-1.5 text-[13px] font-medium text-ink-muted transition hover:border-brand hover:text-brand">
                My reports
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.6" aria-hidden><path d="M6 9l6 6 6-6" /></svg>
              </button>
              {menu && (
                <div role="menu" className="absolute right-0 top-full z-20 mt-1 w-72 rounded-xl border border-line bg-surface p-1.5 shadow-pop">
                  <button type="button" role="menuitem" onClick={newReport}
                    className="w-full rounded-lg px-2.5 py-1.5 text-left text-[13px] font-medium text-brand hover:bg-surface-alt">
                    + New blank report
                  </button>
                  <div className="my-1 h-px bg-line" />
                  {savedList === null && <p className="px-2.5 py-2 text-[12.5px] text-ink-faint">Loading…</p>}
                  {savedList?.length === 0 && <p className="px-2.5 py-2 text-[12.5px] text-ink-faint">No saved reports yet. Build one, then choose Save.</p>}
                  <ul className="max-h-72 overflow-y-auto">
                    {savedList?.map((r) => (
                      <li key={r.id} className="group flex items-center gap-1 rounded-lg hover:bg-surface-alt">
                        <button type="button" role="menuitem" onClick={() => openSaved(r.id)} className="min-w-0 flex-1 px-2.5 py-1.5 text-left">
                          <span className="block truncate text-[13px] text-ink">{r.title}{r.id === savedId ? " (open)" : ""}</span>
                          <span className="block text-[11.5px] text-ink-faint">
                            Saved {new Date(r.updated * 1000).toLocaleString("en-IN", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" })}
                          </span>
                        </button>
                        {confirmDel === r.id ? (
                          <span className="flex shrink-0 items-center gap-1 pr-1 text-[11.5px]">
                            <button type="button" onClick={() => removeSaved(r.id)} className="rounded px-1.5 py-0.5 font-medium text-danger hover:bg-surface">Delete</button>
                            <button type="button" onClick={() => setConfirmDel(null)} className="rounded px-1.5 py-0.5 text-ink-muted hover:bg-surface">Keep</button>
                          </span>
                        ) : (
                          <button type="button" onClick={() => setConfirmDel(r.id)} aria-label={`Delete ${r.title}`}
                            className="mr-1 flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-ink-faint opacity-60 hover:bg-surface hover:text-danger group-hover:opacity-100">
                            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3" /></svg>
                          </button>
                        )}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
            {mode === "custom" && (
              <button type="button" onClick={saveReport} disabled={!custom.length || saveState === "saving"}
                title={savedId ? "Save changes to this report" : "Save this report to My reports"}
                className="rounded-lg border border-line-strong px-3 py-1.5 text-[13px] font-medium text-ink-muted transition hover:border-brand hover:text-brand disabled:opacity-40">
                {saveState === "saving" ? "Saving…" : savedSig === specSig(title, start, end, stateCode, custom) ? "Saved" : "Save"}
              </button>
            )}
            <button type="button" disabled={!items.length || !!exporting} onClick={() => doExport("docx")}
              className="rounded-lg border border-line-strong px-3 py-1.5 text-[13px] font-medium text-ink-muted transition hover:border-brand hover:text-brand disabled:opacity-40">
              {exporting === "docx" ? "Preparing…" : "Export Word"}
            </button>
            <button type="button" disabled={!items.length || !!exporting} onClick={() => doExport("pdf")}
              className="rounded-lg bg-brand px-3.5 py-1.5 text-[13px] font-semibold text-white transition hover:bg-brand-dark disabled:opacity-40">
              {exporting === "pdf" ? "Preparing…" : "Export PDF"}
            </button>
          </div>
          {exportError && <p className="w-full text-[12.5px] text-danger">{exportError}</p>}
          {saveState === "error" && <p className="w-full text-[12.5px] text-danger">{saveError || "Could not save the report."}</p>}
        </div>

        {/* The document */}
        <div className="min-h-0 flex-1 overflow-y-auto bg-surface-alt/60 px-3 py-5 sm:px-6">
          <div className="mx-auto max-w-3xl rounded-2xl border border-line bg-surface shadow-soft">
            <div className="border-b border-line px-5 pb-5 pt-6 sm:px-8">
              <div className="flex items-center gap-3">
                <img src={nhaLogo} alt="National Health Authority" className="h-8 w-auto" />
                <span className="h-7 w-px bg-line" aria-hidden />
                <img src={abdmLogo} alt="Ayushman Bharat Digital Mission" className="h-9 w-auto" />
              </div>
              <input value={title} onChange={(e) => setTitle(e.target.value.slice(0, 120))} aria-label="Report title"
                className="mt-5 w-full rounded-md bg-transparent text-[24px] font-semibold tracking-[-0.01em] text-ink outline-none hover:bg-surface-alt/60 focus:bg-surface-alt/60 sm:text-[28px]" />
              <p className="mt-1 text-[14px] text-ink-muted">
                {start && end ? `${new Date(`${start}T00:00:00`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" })} – ${new Date(`${lastDay}T00:00:00`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" })}` : ""} · {place}
              </p>
              {mode !== "custom" && (
                <p className="mt-2 text-[12.5px] text-ink-faint">
                  The {mode} report has a fixed set of metrics; chart types can change. Switch to Custom to build your own.
                </p>
              )}
            </div>

            {items.length > 0 && (
              <div className="border-b border-line px-5 py-4 sm:px-8">
                <div className="flex items-center gap-2">
                  <h2 className="text-[15px] font-semibold text-brand">Executive summary</h2>
                  <button type="button" onClick={writeSummary} disabled={summary.status === "loading"}
                    className="ml-auto rounded-lg border border-line-strong px-2.5 py-1 text-[12.5px] font-medium text-ink-muted transition hover:border-brand hover:text-brand disabled:opacity-50">
                    {summary.status === "loading" ? "Writing…" : summary.status === "ready" ? "Rewrite" : "Write summary"}
                  </button>
                </div>
                {summary.status === "ready" && (
                  <div className="mt-2 text-[14px] leading-relaxed text-ink">
                    {summary.summary && <p>{summary.summary}</p>}
                    {!!summary.highlights?.length && (
                      <ul className="mt-2 list-disc space-y-1 pl-5 text-ink-muted marker:text-brand">
                        {summary.highlights.map((h) => <li key={h}>{h}</li>)}
                      </ul>
                    )}
                  </div>
                )}
                {summary.status === "idle" && <p className="mt-1 text-[13px] text-ink-faint">Written from the metrics below when you ask; also added to exports.</p>}
                {summary.status === "error" && <p className="mt-1 text-[13px] text-warn">Could not write the summary. Try again.</p>}
              </div>
            )}

            <div className="space-y-3 p-3 sm:p-5"
              onDragOver={(e) => { e.preventDefault(); if (dropAt === null) setDropAt(items.length); }}
              onDragLeave={(e) => { if (!e.currentTarget.contains(e.relatedTarget as Node)) setDropAt(null); }}
              onDrop={(e) => onDrop(e, dropAt ?? items.length)}>
              {items.map((it, i) => (
                <div key={it.key} onDragOver={(e) => { e.preventDefault(); e.stopPropagation(); setDropAt(i); }}
                  onDrop={(e) => { e.stopPropagation(); onDrop(e, i); }}>
                  {dropAt === i && <div className="mb-3 h-1 rounded-full bg-brand/60" aria-hidden />}
                  <ReportBlock index={i} total={items.length} chart={it.chart}
                    title={metaById[it.metric]?.title ?? states[it.key]?.data?.metric.title ?? it.metric}
                    charts={states[it.key]?.data?.metric.charts ?? metaById[it.metric]?.charts ?? [it.chart]}
                    state={states[it.key] ?? { status: "loading" }}
                    onChart={(c) => setItems((xs) => xs.map((x) => (x.key === it.key ? { ...x, chart: c } : x)))}
                    onMove={(d) => move(i, i + d)}
                    onRemove={() => mode === "custom" && setCustom((xs) => xs.filter((x) => x.key !== it.key))}
                    onRetry={() => load(it)}
                    removable={mode === "custom"}
                    onDragStart={(e) => { e.dataTransfer.setData("text/x-block", it.key); e.dataTransfer.effectAllowed = "move"; }} />
                </div>
              ))}
              {dropAt === items.length && items.length > 0 && <div className="h-1 rounded-full bg-brand/60" aria-hidden />}
              {items.length === 0 && (
                <div className={`rounded-xl border-2 border-dashed px-6 py-14 text-center transition ${dropAt !== null ? "border-brand bg-brand-light/40" : "border-line-strong"}`}>
                  <p className="text-[15px] font-medium text-ink">Drag metrics here to build the report</p>
                  <p className="mt-1 text-[13px] text-ink-muted">Or tap + in the metric list. Each one comes with a chart, what it measures and an analysis.</p>
                  <div className="mt-4 flex flex-wrap justify-center gap-2">
                    <button type="button" onClick={() => switchMode("monthly")} className="rounded-full border border-line-strong px-3 py-1 text-[13px] text-ink-muted hover:border-brand hover:text-brand">Open the monthly report</button>
                    <button type="button" onClick={() => switchMode("weekly")} className="rounded-full border border-line-strong px-3 py-1 text-[13px] text-ink-muted hover:border-brand hover:text-brand">Open the weekly report</button>
                  </div>
                </div>
              )}
            </div>
            <p className="border-t border-line px-5 py-3 text-[12px] text-ink-faint sm:px-8">
              AI-generated analysis may contain inaccuracies. Please verify the results before taking actions. All figures are computed from ABDM data.
            </p>
          </div>
        </div>
      </div>
    </div>
  );
}
