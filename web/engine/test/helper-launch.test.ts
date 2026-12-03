// layout.helper_launch: the helper (scripted aim) gets its own best launch near the one the layout was tuned for, and
// is never scored below a person aiming by hand. The numbers are tools/layout.py's on the same fixtures (same options as
// `cli.ts aim --save FIXTURE --no-reserve`: Gold Mines without a worker in the save staffed by assign_staff), printed by
// `python3 tools/helper_launch_fixture.py` (run it again when the score changes; it fails if the helper is below by hand).
import { describe, expect, it } from "vitest";
import type { Town } from "../index.js";
import { aimView } from "../src/layout.js";
import { gd, repoJson } from "./helpers.js";

const G = gd();
const CASES: [string, number, number, number][] = [
  // fixture, by hand, helper at its own launch (layout.py), helper at the by-hand launch
  ["save-2dec-1531", -126.20469965026962, -106.65923353972295, -127.21931830066012],
  ["save-2dec-pre-harvest4", -38.87195139380037, 308.274734059313, -2730.2959885697524],
];

describe("helper launch (layout.helper_launch)", () => {
  for (const [f, hand, helper, given] of CASES) {
    it(`${f}: the helper's own launch scores ${helper.toFixed(1)}, not below by hand ${hand.toFixed(1)}`, () => {
      const town = repoJson<Town>(`data/fixtures/${f}.json`);
      const r = aimView(G, town, {}, { noReserve: true });
      expect(r.scores.human).toBe(hand);
      expect(r.helper.given).toBe(given);
      expect(r.helper.score).toBe(helper);
      expect(r.helper.score).toBeGreaterThanOrEqual(r.scores.human);
      expect(r.helper.launchExact.x_world).toBe(r.helper.launch.x);
    }, 30000);
  }
});

describe("harvests per hour from the save (layout.harvest_cadence)", () => {
  it("uses the save's lifetime average, as layout.py does without an older save", async () => {
    const { harvestCadence } = await import("../index.js");
    const t = repoJson<Town>("data/fixtures/save-2dec-1531.json");
    const c = harvestCadence(t);
    expect(c.from).toBe("lifetime");
    expect(c.rate).toBeCloseTo(21 / (48843.98828125 / 3600), 12);
    expect(c.source).toBe("this save's lifetime average: 21 harvests in 13.6 h of play");
    const older = repoJson<Town>("data/fixtures/save-2dec-morning.json");
    const r = harvestCadence(t, [{ town: older, label: "morning" }]);
    expect(r.from).toBe("history");
    expect(r.rate).toBeCloseTo(3 / ((48843.98828125 - 34885.6953125) / 3600), 12);
    expect(harvestCadence({ ...t, num_harvests: 2 }).rate).toBe(0.5);
  });
});
