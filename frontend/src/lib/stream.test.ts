import { describe, expect, it } from "vitest";
import { parseSseBlock, type StepEvent } from "../api";
import { mergeStep } from "../components/ProgressPanel";

describe("parseSseBlock", () => {
  it("parses an event with JSON data", () => {
    const e = parseSseBlock('event: step\ndata: {"type":"step","id":"plan","label":"Planning","status":"running"}');
    expect(e?.event).toBe("step");
    expect((e?.data as StepEvent).id).toBe("plan");
  });

  it("ignores keep-alive comments", () => {
    expect(parseSseBlock(": ping")).toBeNull();
  });

  it("keeps unicode (Hindi) intact", () => {
    const e = parseSseBlock('event: result\ndata: {"answer":"बिहार में 50"}');
    expect((e?.data as { answer: string }).answer).toBe("बिहार में 50");
  });

  it("returns null for malformed data", () => {
    expect(parseSseBlock("event: step\ndata: {not json")).toBeNull();
  });
});

describe("mergeStep", () => {
  const run: StepEvent = { type: "step", id: "sql-1", label: "Writing SQL", status: "running" };
  it("appends new steps and updates existing ones in place", () => {
    let steps = mergeStep([], run);
    steps = mergeStep(steps, { type: "step", id: "check-1", label: "Checking", status: "running" });
    steps = mergeStep(steps, { ...run, label: "Wrote SQL", status: "done" });
    expect(steps.map((s) => s.id)).toEqual(["sql-1", "check-1"]);
    expect(steps[0]).toMatchObject({ label: "Wrote SQL", status: "done" });
  });
});
