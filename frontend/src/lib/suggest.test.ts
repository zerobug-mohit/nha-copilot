import { describe, expect, it } from "vitest";
import { applySuggestion, suggest } from "./suggest";

const P = {
  states: ["Andhra Pradesh", "Arunachal Pradesh", "Bihar", "Kerala"],
  districts: [
    { name: "Patna", state: "Bihar" },
    { name: "Hamirpur", state: "Himachal Pradesh" },
    { name: "Hamirpur", state: "Uttar Pradesh" },
  ],
};

describe("question box suggestions", () => {
  it("completes a state from its start", () => {
    const s = suggest("How many ABHA IDs in Bih", P);
    expect(s.map((x) => x.label)).toEqual(["Bihar"]);
    expect(applySuggestion("How many ABHA IDs in Bih", s[0])).toBe("How many ABHA IDs in Bihar ");
  });
  it("matches two words and names districts with their state", () => {
    expect(suggest("ABHA in Andhra Pr", P).map((x) => x.label)).toEqual(["Andhra Pradesh"]);
    const h = suggest("ABHA in Hami", P);
    expect(h.map((x) => x.label)).toEqual(["Hamirpur (Himachal Pradesh)", "Hamirpur (Uttar Pradesh)"]);
    expect(h[1].insert).toBe("Hamirpur district of Uttar Pradesh");
  });
  it("suggests measures", () => {
    expect(suggest("How many Scan", P).map((x) => x.label)).toEqual(["Scan & Share transactions", "Scan & Pay transactions"]);
  });
  it("stays quiet for short words, a finished word, or a complete name", () => {
    expect(suggest("in Bi", P)).toEqual([]);
    expect(suggest("in Bihar ", P)).toEqual([]);
    expect(suggest("in Bihar", P)).toEqual([]);
  });
  it("viewers (no districts) get states only", () => {
    expect(suggest("in Pat", { states: P.states, districts: [] })).toEqual([]);
  });
});
