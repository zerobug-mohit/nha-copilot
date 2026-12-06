import type { StepEvent } from "../api";

/** A step the pipeline has not reached yet (shown greyed out while a turn runs). */
export type ShownStep = StepEvent | (Omit<StepEvent, "status"> & { status: "pending" });

/**
 * The pipeline in order. Step ids from the backend are "<stage>" or
 * "<stage>-<attempt>" (sql-1, check-2, ...). Stages after the latest one
 * are shown as upcoming; a stage that turns out not to be needed
 * (no confirmation, a one-row answer needing no analysis) simply drops off
 * once a later stage starts or the turn ends.
 */
const STAGES: { key: string; label: string }[] = [
  { key: "ground", label: "Check your words against the data" },
  { key: "understand", label: "Understand your question" },
  { key: "reason", label: "Check whether anything is unclear" },
  { key: "clarify", label: "" }, // only when needed: never shown as upcoming
  { key: "confirm", label: "Confirm with you" },
  { key: "plan", label: "Plan the analysis" },
  { key: "sql", label: "Write the query" },
  { key: "check", label: "Check the query" },
  { key: "run", label: "Run the query" },
  { key: "rescue", label: "" }, // only when every attempt failed: works out what to ask
  { key: "analyze", label: "Prepare the answer" },
  { key: "finish", label: "" },
];

const order = (id: string) => STAGES.findIndex((s) => s.key === id.split("-")[0]);

/** Steps so far plus the upcoming stages, while the turn is still active. */
export function withUpcoming(steps: StepEvent[], active: boolean): ShownStep[] {
  if (!active) return steps;
  // The latest step, not the furthest: a failed check sends the turn back to
  // re-write the query, so "check" and "run" are upcoming again.
  const last = steps.length ? steps[steps.length - 1].id : "";
  // A question asked after confirmation ("clarify-l1") is followed by planning again.
  const reached = !last ? -1 : /^clarify-l/.test(last) ? order("confirm") : order(last);
  const upcoming: ShownStep[] = STAGES.filter((s, i) => i > reached && s.label).map((s) => ({
    type: "step",
    id: `upcoming-${s.key}`,
    label: s.label,
    status: "pending",
  }));
  return [...steps, ...upcoming];
}

