import { useState } from "react";
import type { ConfirmAnswer, Interpretation } from "../api";

const FIELDS: { key: keyof Interpretation; label: string }[] = [
  { key: "metric", label: "Metric" },
  { key: "geography", label: "Where" },
  { key: "period", label: "Period" },
  { key: "breakdown", label: "Breakdown" },
  { key: "filters", label: "Filters" },
  { key: "mappings", label: "Matched to data" },
  { key: "notes", label: "Not found" },
];

/** "Here's what I understood — is that right?" with Yes / Not quite. */
export default function ConfirmCard({
  interpretation,
  restatement,
  onAnswer,
}: {
  interpretation: Interpretation;
  restatement?: string;
  onAnswer: (answer: ConfirmAnswer, summary: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const [correction, setCorrection] = useState("");
  const rows = FIELDS.filter((f) => interpretation[f.key]);

  return (
    <div className="mt-1 rounded-lg border border-brand/30 bg-brand-light/40 p-3">
      <div className="text-[12px] font-semibold uppercase tracking-wide text-brand-dark">
        Did I understand correctly?
      </div>
      {restatement && <p className="mt-1 text-sm text-ink">{restatement}</p>}
      {rows.length > 0 && (
        <dl className="mt-2 grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-[12.5px]">
          {rows.map((f) => (
            <div key={f.key} className="contents">
              <dt className="text-ink-muted">{f.label}</dt>
              <dd className="text-ink">{interpretation[f.key]}</dd>
            </div>
          ))}
        </dl>
      )}
      {!editing ? (
        <div className="mt-3 flex gap-2">
          <button
            onClick={() => onAnswer({ confirmed: true }, "Yes, that's right")}
            className="rounded-full bg-brand px-4 py-1.5 text-[12px] font-semibold text-white transition hover:bg-brand-dark"
          >
            Yes, go ahead
          </button>
          <button
            onClick={() => setEditing(true)}
            className="rounded-full border border-line-strong bg-surface px-4 py-1.5 text-[12px] font-medium text-ink-muted transition hover:border-brand hover:text-brand"
          >
            Not quite
          </button>
        </div>
      ) : (
        <div className="mt-3 flex items-center gap-2">
          <input
            autoFocus
            value={correction}
            onChange={(e) => setCorrection(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && correction.trim())
                onAnswer({ confirmed: false, correction: correction.trim() }, correction.trim());
              if (e.key === "Escape") setEditing(false);
            }}
            placeholder="What should change? e.g. only government facilities, for May 2026"
            className="flex-1 rounded-full border border-line-strong bg-surface px-3 py-1.5 text-[12px] outline-none focus:border-brand focus:ring-2 focus:ring-brand/20"
          />
          <button
            disabled={!correction.trim()}
            onClick={() => onAnswer({ confirmed: false, correction: correction.trim() }, correction.trim())}
            className="shrink-0 rounded-full bg-brand px-4 py-1.5 text-[12px] font-semibold text-white transition hover:bg-brand-dark disabled:opacity-50"
          >
            Update
          </button>
        </div>
      )}
    </div>
  );
}
