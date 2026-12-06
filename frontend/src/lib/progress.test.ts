import { describe, expect, it } from "vitest";
import type { StepEvent } from "../api";
import { withUpcoming } from "./progress";
import { pretty } from "./chartEngine";

const step = (id: string, status: StepEvent["status"]): StepEvent => ({ type: "step", id, label: id, status });

describe("withUpcoming", () => {
  it("shows the whole pipeline greyed out before anything runs", () => {
    const shown = withUpcoming([], true);
    expect(shown.every((s) => s.status === "pending")).toBe(true);
    expect(shown.map((s) => s.label)[0]).toBe("Check your words against the data");
    expect(shown.at(-1)?.label).toBe("Prepare the answer");
  });

  it("lists only the stages after the furthest one reached", () => {
    const shown = withUpcoming([step("ground", "done"), step("understand", "running")], true);
    expect(shown.slice(0, 2).map((s) => s.status)).toEqual(["done", "running"]);
    expect(shown.slice(2).map((s) => s.label)).toEqual([
      "Check whether anything is unclear", "Confirm with you", "Plan the analysis", "Write the query", "Check the query", "Run the query", "Prepare the answer",
    ]);
  });

  it("handles retried SQL steps and drops skipped stages", () => {
    const shown = withUpcoming([step("plan", "done"), step("sql-1", "done"), step("check-1", "error"), step("sql-2", "running")], true);
    expect(shown.filter((s) => s.status === "pending").map((s) => s.label)).toEqual(["Check the query", "Run the query", "Prepare the answer"]);
  });

  it("after a question asked late, planning comes next again", () => {
    const shown = withUpcoming([step("plan", "done"), step("sql-1", "done"), step("rescue", "done"), step("clarify-l1", "done")], true);
    expect(shown.filter((s) => s.status === "pending").map((s) => s.label)[0]).toBe("Plan the analysis");
  });

  it("shows only what actually happened once the turn ends", () => {
    const steps = [step("ground", "done"), step("run-1", "done")];
    expect(withUpcoming(steps, false)).toEqual(steps);
  });
});

describe("pretty headers", () => {
  it("reads like words", () => {
    expect(pretty("bihar_abha_count")).toBe("Bihar ABHA count");
    expect(pretty("percentage_of_total")).toBe("Percentage of total");
    expect(pretty("growth_pct")).toBe("Growth %");
  });
});
