import { afterEach, describe, expect, it } from "vitest";
import { compact } from "./chartEngine";
import { fmtNum } from "./totals";
import { setUnits } from "./units";

describe("number style (display only)", () => {
  afterEach(() => setUnits("indian"));

  it("defaults to Indian grouping and lakh/crore", () => {
    expect(fmtNum(4591910)).toBe("45,91,910");
    expect(compact(4591910)).toBe("45.9L");
    expect(compact(14_904_000)).toBe("1.5Cr");
    expect(fmtNum(22.366906474)).toBe("22.37");
  });

  it("switches to international grouping and million/billion", () => {
    setUnits("international");
    expect(fmtNum(4591910)).toBe("4,591,910");
    expect(compact(4591910)).toBe("4.6M");
    expect(compact(2_500_000_000)).toBe("2.5B");
    expect(compact(1500)).toBe("1.5k");
  });
});
