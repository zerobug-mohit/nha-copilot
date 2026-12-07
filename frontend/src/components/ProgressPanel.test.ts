import { describe, expect, it } from "vitest";
import type { StepEvent } from "../api";
import { NEXT_STEP_LABEL, withNextStep } from "./ProgressPanel";

const step = (id: string, status: StepEvent["status"]): StepEvent => ({ type: "step", id, label: id, status });

describe("progress list always ends on a spinner while work is happening", () => {
  it("adds a running next-step row in the gap between steps", () => {
    const out = withNextStep([step("ground", "done"), step("plan", "done")], true, false);
    expect(out.at(-1)).toMatchObject({ label: NEXT_STEP_LABEL, status: "running" });
  });
  it("no extra row when a step is already running", () => {
    const steps = [step("plan", "done"), step("sql-1", "running")];
    expect(withNextStep(steps, true, false)).toEqual(steps);
  });
  it("no extra row while waiting for the user, or once the turn is over", () => {
    const steps = [step("plan", "done")];
    expect(withNextStep(steps, true, true)).toEqual(steps);
    expect(withNextStep(steps, false, false)).toEqual(steps);
  });
  it("a stale 'waiting' step after the user answered does not hide the spinner", () => {
    const out = withNextStep([step("confirm", "waiting"), step("plan", "done")], true, false);
    expect(out.at(-1)?.status).toBe("running");
  });
});
