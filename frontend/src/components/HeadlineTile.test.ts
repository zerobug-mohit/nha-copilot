import { describe, expect, it } from "vitest";
import { singleNumber } from "./HeadlineTile";

describe("headline tile: only for a one-number answer", () => {
  it("one row, one numeric column", () => {
    expect(singleNumber(["total_abha_created"], [{ total_abha_created: 4591910 }])).toEqual({
      label: "Total ABHA created", value: 4591910 });
    expect(singleNumber(["n"], [{ n: "45300" }])?.value).toBe(45300);
  });
  it("anything else keeps the table or chart", () => {
    expect(singleNumber(["state", "n"], [{ state: "Bihar", n: 1 }])).toBeNull();
    expect(singleNumber(["n"], [{ n: 1 }, { n: 2 }])).toBeNull();
    expect(singleNumber(["name"], [{ name: "AIIMS" }])).toBeNull();
    expect(singleNumber(["n"], [{ n: null }])).toBeNull();
  });
});
