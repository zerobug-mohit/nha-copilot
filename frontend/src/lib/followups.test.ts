import { describe, expect, it } from "vitest";
import { followUps } from "./followups";

const labels = (f: ReturnType<typeof followUps>) => f.map((x) => x.label);

describe("follow-up suggestions (code, from the result's shape)", () => {
  it("single number for one state: district breakdown and trend", () => {
    const f = followUps("How many ABHA IDs were created in Bihar?", ["total_abha"], [{ total_abha: 5 }], "analyst",
      { geography: "Bihar" });
    expect(labels(f)).toEqual(["Break down by district", "Show the monthly trend"]);
    expect(f[0].question).toBe("How many ABHA IDs were created in Bihar, broken down by district");
  });

  it("viewers are never offered district detail", () => {
    const f = followUps("How many ABHA IDs were created in Bihar?", ["n"], [{ n: 5 }], "viewer", { geography: "Bihar" });
    expect(labels(f)).not.toContain("Break down by district");
  });

  it("all-India single number: state breakdown", () => {
    const f = followUps("How many doctors are registered?", ["doctors"], [{ doctors: 9 }], "viewer");
    expect(labels(f)).toEqual(["Break down by state", "Show the monthly trend"]);
  });

  it("a long state list offers top 10; a trend is not offered twice", () => {
    const rows = Array.from({ length: 30 }, (_, i) => ({ state_name: `S${i}`, n: i }));
    const f = followUps("ABHA IDs by state", ["state_name", "n"], rows, "admin");
    expect(labels(f)).toEqual(["Show the monthly trend", "Top 10 only"]);
    const t = followUps("ABHA IDs per month in 2026", ["month", "n"], [{ month: "2026-01", n: 1 }, { month: "2026-02", n: 2 }], "admin");
    expect(labels(t)).not.toContain("Show the monthly trend");
  });

  it("district questions get no district breakdown; nothing for empty results", () => {
    expect(labels(followUps("How many ABHA in Patna district?", ["n"], [{ n: 1 }], "admin", { geography: "Patna" })))
      .not.toContain("Break down by district");
    expect(followUps("anything", ["n"], [], "admin")).toEqual([]);
  });
});
