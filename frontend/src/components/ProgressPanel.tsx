import { useState } from "react";
import type { StepEvent } from "../api";

/** Merge a step event into the list: same id updates in place, new id appends. */
export function mergeStep(steps: StepEvent[], ev: StepEvent): StepEvent[] {
  const i = steps.findIndex((s) => s.id === ev.id);
  if (i === -1) return [...steps, ev];
  const next = steps.slice();
  next[i] = { ...steps[i], ...ev };
  return next;
}

function StatusIcon({ status }: { status: StepEvent["status"] }) {
  if (status === "running")
    return (
      <span className="mt-0.5 inline-block h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-brand/25 border-t-brand" />
    );
  if (status === "error")
    return (
      <svg className="mt-0.5 shrink-0 text-warn" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round">
        <path d="M12 8v5M12 16.5v.5" />
        <circle cx="12" cy="12" r="9.5" />
      </svg>
    );
  if (status === "waiting")
    return <span className="mt-1 inline-block h-2.5 w-2.5 shrink-0 rounded-full bg-gold" />;
  return (
    <svg className="mt-0.5 shrink-0 text-good-border" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3" strokeLinecap="round" strokeLinejoin="round">
      <path d="M5 12.5l4.5 4.5L19 7.5" />
    </svg>
  );
}

/** Shown while the turn is working but no step has reported "running" yet. */
export const NEXT_STEP_LABEL = "Working on the next step";

/**
 * The steps to show: the real ones, plus a running "next step" row whenever the
 * turn is active, not waiting for the user, and no step is running. Covers the
 * short gaps between steps (and the wait while work done during the confirm
 * card finishes), so the list always ends on a spinner while work is happening.
 */
export function withNextStep(steps: StepEvent[], active: boolean, paused: boolean): StepEvent[] {
  const running = steps.some((s) => s.status === "running");
  if (!active || paused || running || !steps.length) return steps;
  return [...steps, { type: "step", id: "__next", label: NEXT_STEP_LABEL, status: "running" }];
}

/**
 * Live view of what the co-pilot is doing. Collapsed by default — also while
 * the turn runs — showing only the current step on one line; the user can
 * expand it to see the steps so far (done and running — never the ones ahead,
 * which made the wait feel longer). It never opens or closes on its own.
 */
export default function ProgressPanel({
  steps,
  active,
  paused = false,
}: {
  steps: StepEvent[];
  active: boolean;
  /** The turn is waiting for the user (a question or the confirm card). */
  paused?: boolean;
}) {
  const [open, setOpen] = useState(false);
  if (!steps.length) return null;

  const shown = withNextStep(steps, active, paused);
  const running = [...shown].reverse().find((s) => s.status === "running");
  const latest = steps[steps.length - 1];
  const summary = active
    ? (paused ? "Waiting for your input" : running?.label ?? latest?.label ?? "Working…")
    : `Worked through ${steps.length} step${steps.length === 1 ? "" : "s"}`;
  const detail = active && !paused && running?.detail ? running.detail : "";
  // With a single step the list would only repeat the header line: nothing to expand yet.
  const canExpand = steps.length > 1;
  const expanded = open && canExpand;

  return (
    <div className="mb-2 rounded-[10px] border border-line bg-surface">
      <button
        onClick={() => canExpand && setOpen((o) => !o)}
        disabled={!canExpand}
        className={`flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] font-medium text-ink-muted ${
          canExpand ? "hover:text-ink" : "cursor-default"
        }`}
        aria-expanded={canExpand ? expanded : undefined}
      >
        {canExpand && (
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" className={`shrink-0 transition-transform ${expanded ? "rotate-90" : ""}`}>
            <path d="M9 6l6 6-6 6" />
          </svg>
        )}
        {active && paused && <span className="inline-block h-2.5 w-2.5 shrink-0 rounded-full bg-gold" />}
        <span className="min-w-0 truncate">
          <span className={active && running && !paused ? "shimmer-text" : ""}>{summary}</span>
          {detail && !expanded && <span className="ml-1.5 font-normal text-ink-muted/80">· {detail}</span>}
        </span>
      </button>
      {expanded && (
        <ol className="space-y-1.5 border-t border-line px-3 py-2.5">
          {shown.map((s) => (
            <li key={s.id} className="flex gap-2 text-[12.5px] animate-in">
              <StatusIcon status={s.status} />
              <div className="min-w-0">
                <div
                  className={
                    s.status === "running" ? "shimmer-text font-medium text-ink"
                    : "text-ink"
                  }
                >
                  {s.label}
                </div>
                {s.detail && <div className="text-[11.5px] text-ink-muted">{s.detail}</div>}
                {s.items && s.items.length > 0 && (
                  <ol className="mt-1 list-decimal space-y-0.5 pl-4 text-[11.5px] text-ink-muted">
                    {s.items.map((it, i) => (
                      <li key={i}>{it}</li>
                    ))}
                  </ol>
                )}
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}
