import { describe, expect, it } from "vitest";
import { joinChoices, togglePick } from "./choices";

describe("multi-select answers", () => {
  it("joins picks into one plain phrase", () => {
    expect(joinChoices(["Facility type"])).toBe("Facility type");
    expect(joinChoices(["Facility type", "Ownership"])).toBe("Facility type and Ownership");
    expect(joinChoices(["A", "B", "C"])).toBe("A, B and C");
    expect(joinChoices([])).toBe("");
  });
  it("toggles a pick and keeps the options' order", () => {
    const opts = ["A", "B", "C"];
    expect(togglePick([], "C", opts)).toEqual(["C"]);
    expect(togglePick(["C"], "A", opts)).toEqual(["A", "C"]);
    expect(togglePick(["A", "C"], "A", opts)).toEqual(["C"]);
  });
});
