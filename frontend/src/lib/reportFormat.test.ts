import { describe, expect, it } from "vitest";
import { displayValue, pairs, pieSlices, toExclusive, toInclusive } from "./reportFormat";

describe("report formatting", () => {
  it("formats values by unit, in lakh/crore grouping", () => {
    expect(displayValue(29130393, "count")).toBe("2,91,30,393");
    expect(displayValue(81.234, "percent")).toBe("81.2%");
    expect(displayValue(2152838.4, "rupees")).toBe("₹21,52,838");
  });
  it("converts the exclusive API end date to the picker's last day and back", () => {
    expect(toInclusive("2026-07-01")).toBe("2026-06-30");
    expect(toExclusive("2026-06-30")).toBe("2026-07-01");
  });
  it("groups the pie tail into Others from the rows", () => {
    const p = pairs(["state", "value"], [1, 2, 3, 4, 5, 6, 7].map((v) => ({ state: `S${v}`, value: v })));
    const s = pieSlices(p);
    expect(s).toHaveLength(6);
    expect(s[5]).toEqual({ label: "Others", value: 13 });
    expect(s.reduce((a, x) => a + x.value, 0)).toBe(28);
  });
});
