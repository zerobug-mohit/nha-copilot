import { useState } from "react";

/**
 * "Save as metric" under a chat answer: keeps the answer's checked query (the
 * server takes it from the query log, never from the browser) as one of the
 * user's metrics for the Report Builder.
 */
export default function SaveMetric({
  suggestName,
  meaning,
  onSave,
  onOpenReports,
}: {
  suggestName: string;
  meaning?: string;
  onSave: (name: string, description: string) => Promise<void>;
  onOpenReports?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [name, setName] = useState(suggestName.slice(0, 80));
  const [desc, setDesc] = useState("");
  const [state, setState] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const [error, setError] = useState("");

  async function save() {
    if (!name.trim()) return;
    setState("saving");
    setError("");
    try {
      await onSave(name.trim(), desc.trim());
      setState("saved");
      setOpen(false);
    } catch (e: any) {
      setError(String(e?.message || e));
      setState("error");
    }
  }

  if (state === "saved") {
    return (
      <p className="mt-2 text-[12px] text-ink-muted">
        Saved to My metrics.{" "}
        {onOpenReports && (
          <button type="button" onClick={onOpenReports} className="font-medium text-brand underline-offset-2 hover:underline">
            Open Report Builder
          </button>
        )}
      </p>
    );
  }
  if (!open) {
    return (
      <button type="button" onClick={() => setOpen(true)} title="Keep this answer as a metric you can add to reports"
        className="mt-2 inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[12px] font-medium text-ink-muted transition hover:bg-surface-alt hover:text-brand">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden>
          <path d="M6 3h12v18l-6-4-6 4z" />
        </svg>
        Save as metric
      </button>
    );
  }
  const field = "w-full rounded-lg border border-line-strong bg-surface px-2.5 py-1.5 text-[13px] text-ink outline-none placeholder:text-ink-faint focus:border-brand focus:ring-2 focus:ring-brand/15";
  return (
    <div className="mt-2 rounded-xl border border-line bg-surface-alt/60 p-3">
      <p className="text-[12.5px] font-medium text-ink">Save as metric</p>
      {meaning && <p className="mt-0.5 text-[12px] text-ink-muted">{meaning}</p>}
      <label className="mt-2 block text-[12px] text-ink-muted">
        Name
        <input autoFocus value={name} maxLength={80} onChange={(e) => setName(e.target.value)} className={`${field} mt-0.5`}
          onKeyDown={(e) => { if (e.key === "Enter") void save(); if (e.key === "Escape") setOpen(false); }} />
      </label>
      <label className="mt-2 block text-[12px] text-ink-muted">
        What it measures <span className="text-ink-faint">(optional, shown on reports)</span>
        <textarea value={desc} maxLength={400} rows={2} onChange={(e) => setDesc(e.target.value)} className={`${field} mt-0.5 resize-none`} />
      </label>
      <p className="mt-1.5 text-[11.5px] text-ink-faint">
        It follows a report's dates only when its date filter can be moved exactly; otherwise it stays on this
        answer's period and the report says so.
      </p>
      {state === "error" && <p className="mt-1.5 text-[12px] text-warn">{error || "Could not save. Please try again."}</p>}
      <div className="mt-2 flex justify-end gap-2">
        <button type="button" onClick={() => setOpen(false)} className="rounded-full border border-line px-3 py-1 text-[12px] text-ink-muted hover:bg-surface">
          Cancel
        </button>
        <button type="button" onClick={save} disabled={!name.trim() || state === "saving"}
          className="rounded-full bg-brand px-3 py-1 text-[12px] font-semibold text-white hover:bg-brand-dark disabled:opacity-50">
          {state === "saving" ? "Saving…" : "Save"}
        </button>
      </div>
    </div>
  );
}
