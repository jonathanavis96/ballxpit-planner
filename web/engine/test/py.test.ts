import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { pyFmtF, pyFmtG, pyHypot, pyRound, pyRoundTo } from "../src/py.js";
import { ENGINE } from "./helpers.js";

describe("Python-compatible numerics", () => {
  it("round() ties to even", () => {
    expect([0.5, 1.5, 2.5, -0.5, -1.5, -2.5, 2.4999, 2.5001].map(pyRound)).toEqual([0, 2, 2, -0, -2, -2, 2, 3]);
  });

  it("round(x, 3) ties to even on the exact binary value", () => {
    expect(pyRoundTo(0.0625, 3)).toBe(0.062); // exact tie: Python gives 0.062, toFixed 0.063
    expect(pyRoundTo(0.1875, 3)).toBe(0.188);
    expect(pyRoundTo(2.675, 2)).toBe(2.67); // 2.675 is below the tie in binary
    expect(pyRoundTo((7 - 0.3) * 1.125, 3)).toBe(7.538);
    expect(pyRoundTo((11 - 0.3) * 1.125, 3)).toBe(12.037); // 12.03749999...: not a tie
    expect(pyRoundTo((7 + 0.3) * 1.125, 3)).toBe(8.213);
  });

  it("hypot matches CPython 3.12 bit for bit (2,000 sampled pairs)", () => {
    const fx = JSON.parse(readFileSync(join(ENGINE, "test", "fixtures", "hypot.json"), "utf8")) as { pairs: [number, number, number][] };
    let bad = 0;
    for (const [a, b, h] of fx.pairs) if (pyHypot(a, b) !== h) bad++;
    expect(bad).toBe(0);
    expect(pyHypot(0.9053872227668762, 0.42458686232566833)).toBe(1.0000000134045366);
  });
});

describe("round(x, nd) against Python", () => {
  it("matches CPython on lane-ray values, exact ties and random values", () => {
    const fx = JSON.parse(readFileSync(join(ENGINE, "test", "fixtures", "round.json"), "utf8")) as { cases: [number, number, number][] };
    const bad = fx.cases.filter(([x, nd, want]) => !Object.is(pyRoundTo(x, nd), want) && pyRoundTo(x, nd) !== want);
    expect(bad.slice(0, 5)).toEqual([]);
  });
});

describe("float formatting against Python", () => {
  it("f\"{x:.Nf}\", {x:g} and {x:.3g} on 1,511 values (test/fixtures/pyfmt.json)", () => {
    const rows = JSON.parse(readFileSync(join(ENGINE, "test", "fixtures", "pyfmt.json"), "utf8")) as [number, ...string[]][];
    const bad: unknown[] = [];
    for (const [x, f0, f1, f2, f3, g, g3] of rows) {
      const got = [pyFmtF(x, 0), pyFmtF(x, 1), pyFmtF(x, 2), pyFmtF(x, 3), pyFmtG(x), pyFmtG(x, 3)];
      const want = [f0, f1, f2, f3, g, g3];
      if (got.join("|") !== want.join("|")) bad.push([x, got, want]);
    }
    expect(bad.slice(0, 5)).toEqual([]);
  });
});
