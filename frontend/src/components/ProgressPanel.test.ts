import { describe, expect, it } from "vitest";
import { orbStateFor } from "./ProgressPanel";

describe("orbStateFor", () => {
  it("maps each step to its orb animation", () => {
    expect(orbStateFor("ground", false)).toBe("searching");
    expect(orbStateFor("reason", false)).toBe("solving");
    expect(orbStateFor("plan-r1", false)).toBe("shaping");
    expect(orbStateFor("sql-2", false)).toBe("composing");
    expect(orbStateFor("check-1-r1", false)).toBe("connecting");
    expect(orbStateFor("run-3", false)).toBe("working");
    expect(orbStateFor("rescue", false)).toBe("solving");
    expect(orbStateFor(undefined, false)).toBe("working");
  });

  it("listens while waiting for the user", () => {
    expect(orbStateFor("sql-1", true)).toBe("listening");
    expect(orbStateFor("clarify-l1", false)).toBe("listening");
  });
});
