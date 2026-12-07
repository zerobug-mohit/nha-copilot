import { describe, expect, it } from "vitest";
import { compact } from "./chartEngine";
import { fmtNum } from "./totals";

describe("number style: lakh / crore everywhere (display only)", () => {
  it("Indian grouping in tables, tiles and tooltips", () => {
    expect(fmtNum(4591910)).toBe("45,91,910");
    expect(fmtNum(22.366906474)).toBe("22.37");
  });
  it("lakh / crore in chart labels", () => {
    expect(compact(4591910)).toBe("45.9L");
    expect(compact(14_904_000)).toBe("1.5Cr");
    expect(compact(1500)).toBe("1.5k");
  });
});
