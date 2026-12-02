import { describe, expect, it } from "vitest";
import { type Town, ownedTiles, townFromSave } from "../index.js";
import { atan2, cos, sin } from "../src/fdlibm.js";
import * as hs from "../src/harvest.js";
import { gd, repoJson } from "./helpers.js";

const G = gd();
// data/save.json follows the live game; the tests assert the morning (harvest 3) town of 2 Dec, pinned here.
const town = repoJson<Town>("data/fixtures/save-2dec-morning.json");

describe("Python behaviour the simulator relies on", () => {
  it("PyRandom is CPython's random.Random (seeding, random(), shuffle)", () => {
    const r = new hs.PyRandom(29);
    expect([r.random(), r.random(), r.random()]).toEqual([0.5481190538116991, 0.34583182333805484, 0.8448510885666276]);
    expect(new hs.PyRandom(2 ** 40 + 5).random()).toBe(0.5043802970418443);
    expect(new hs.PyRandom(7001).random()).toBe(0.11745487678440847);
    const v = Array.from({ length: 12 }, (_, i) => i);
    new hs.PyRandom(0).shuffle(v);
    expect(v).toEqual([1, 9, 8, 5, 10, 2, 3, 7, 4, 0, 11, 6]);
  });

  it("fdlibm sin/cos/atan2 give tools/fdlibm.py's bits (and atan2 is V8's)", () => {
    expect(cos(1.5707963267948966)).toBe(6.123233995736766e-17);
    expect(sin(3.141592653589793)).toBe(1.2246467991473532e-16);
    for (const [y, x] of [[0.4311, 0.9023], [0.776, -0.6307], [-1, 0.3], [1e-9, -2]]) expect(atan2(y, x)).toBe(Math.atan2(y, x));
  });

  it("aim_launches: the stratified human spread of harvest_sim.py", () => {
    expect(hs.aimLaunches([10.0, [0.0, 1.0]], 4, "human")).toEqual([
      [10.421875, [0.078459095727845, 0.996917333733128]], [10.140625, [0.02617694830787314, 0.9996573249755573]],
      [9.859375, [-0.026176948307873017, 0.9996573249755573]], [9.578125, [-0.07845909572784487, 0.996917333733128]]]);
    const s = hs.aimLaunches([10.0, [0.0, 1.0]], 12, "scripted");
    const offs = s.map(([, a]) => (Math.atan2(a[1], a[0]) * 180) / Math.PI - 90);
    expect(Math.max(...offs.map(Math.abs))).toBeLessThanOrEqual(0.5);
    expect(Math.abs(offs.reduce((p, q) => p + q, 0))).toBeLessThan(1e-6);
  });
});

describe("stock sampling", () => {
  it("a fractional stock cap is rounded stochastically, its mean kept (harvest_sim.sample_stock, Codex P2 on PR #7)", () => {
    // Villa wheat at 25/h under a home drawing 24/h regrows 0.535 units between harvests (1.87/h): truncating gave 0
    const frac = (25.0 - 24.0) / 1.87;
    const model: hs.StockParams = [[5, frac, 25.0, 0.0], [6, 3.0, 10.0, 0.0], [7, 9.0, 40.0, 20.0]];
    const draws = new hs.StockDraws(0);
    const held = Array.from({ length: 64 }, (_, k) => draws.held(model, k, new Int32Array(9)));
    // the same 64 draws harvest_sim.py's selftest makes
    expect(held.map((h) => h[5]).join("")).toBe("0100110001010010101101110110110011101100010001010101110101001101");
    expect(held.every((h) => h[6] === 3)).toBe(true);
    held.forEach((h, k) => {
      const s = hs.sampleStock(model, new hs.PyRandom(k + 1));
      for (const [i] of model) expect(h[i]).toBe(Math.max(0, Math.trunc(s.get(i)!)));
    });
    expect([...hs.sampleStock(model)]).toEqual([[5, 1], [6, 3], [7, 1]]);
  });
});

describe("harvest simulator", () => {
  const L = townFromSave(town);
  const tiles = ownedTiles(town);
  const field = new hs.Field(G, L, tiles, town);
  const crew = hs.crewFromSave(town);
  const stock = hs.stockFromSave(L, town);

  it("every worker stays out until the clock ends (the bottom is a wall), and a harvest repeats for its seed", () => {
    const r = hs.simulate(field, crew, [18.98130226135254, [0.9053872227668762, 0.42458686232566833]], stock, 3, true);
    expect(r.workers.length).toBe(crew.length);
    expect(r.workers.every((w) => w.end === "clock")).toBe(true);
    expect(r.workers[0].path!.length).toBeGreaterThan(5);
    const again = hs.simulate(field, crew, [18.98130226135254, [0.9053872227668762, 0.42458686232566833]], stock, 3);
    expect(again.bounces).toEqual(r.bounces);
    expect(r.collected.kStone ?? 0).toBeGreaterThan(0);
  });

  it("the harvest3 launch first bounces on the Consulate (the game's aim preview, 2 Dec 10:50)", () => {
    expect(hs.firstHits(field, crew, [18.98130226135254, [0.9053872227668762, 0.42458686232566833]], null, 1)).toEqual(["kConsulate#17"]);
  });
});
