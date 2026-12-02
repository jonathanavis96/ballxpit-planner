import { describe, expect, it } from "vitest";
import { type Bld, type Town, inRange, ownedTiles, townFromSave, validateBlds } from "../index.js";
import { Rng } from "../src/rng.js";
import { anneal, fullScorer } from "../src/search.js";
import { gd, repoJson } from "./helpers.js";

const G = gd();
const town = repoJson<Town>("data/fixtures/save-2dec-morning.json");

describe("seeded PRNG", () => {
  it("is deterministic per seed and uniform enough", () => {
    const a = new Rng(1);
    const b = new Rng(1);
    const xs = Array.from({ length: 1000 }, () => a.random());
    expect(xs).toEqual(Array.from({ length: 1000 }, () => b.random()));
    expect(new Rng(2).random()).not.toBe(xs[0]);
    const mean = xs.reduce((s, x) => s + x, 0) / xs.length;
    expect(Math.abs(mean - 0.5)).toBeLessThan(0.05);
    const r = new Rng(9);
    const seen = new Set(Array.from({ length: 500 }, () => r.randint(-4, 4)));
    expect([...seen].sort((p, q) => p - q)).toEqual([-4, -3, -2, -1, 0, 1, 2, 3, 4]);
  });

  it("draws exactly as Python's random.Random(seed)", () => {
    // python3: r = random.Random(1); [r.getrandbits(32), r.random(), r.randint(-4, 4), r.choice([1..7]),
    // r.uniform(-6, 6), *r.sample(range(7), 2), *r.sample(range(30), 2), r.randint(0, 1000000)];
    // random.Random(5000000000).random(); random.Random(0).random()
    const r = new Rng(1);
    expect([r.nextU32(), r.random(), r.randint(-4, 4), r.choice([1, 2, 3, 4, 5, 6, 7]), r.uniform(-6, 6), ...r.sample2(7),
      ...r.sample2(30), r.randint(0, 1000000)])
      .toEqual([577090037, 0.5692038748222122, -3, 3, -4.584975555947267, 6, 3, 15, 20, 398055]);
    expect(new Rng(5000000000).random()).toBe(0.08666010167354754);
    expect(new Rng(0).random()).toBe(0.8444218515250481);
  });
});

describe("annealing search driver (scorer-independent)", () => {
  // A stand-in objective until tools/layout.py's economy-model scoring is ported: resource tiles in range of a
  // matching workstation, minus 1 per building away from home.
  const base = townFromSave(town);
  const tiles = ownedTiles(town);
  const score = (L: Bld[]) => {
    let s = 0;
    for (const w of L) {
      const ws = G.buildings[w.type].workstation;
      if (!ws || !G.buildings[w.type].flags.includes("IsIdleHarvester")) continue;
      for (const t of L) if (G.buildings[t.type].resource === ws && G.buildings[t.type].flags.includes("IsResource") && inRange(G, w, t)) s += 10;
    }
    for (let i = 0; i < L.length; i++) if (L[i].x !== base[i].x || L[i].y !== base[i].y) s -= 1;
    return s;
  };

  it("keeps every layout valid, runs its whole iteration budget and repeats per seed", () => {
    const progress: number[] = [];
    const r1 = anneal(G, base, tiles, base, (L) => fullScorer(L, score), { seed: 5, iters: 3000, progressMs: 0 }, (p) => progress.push(p.iters));
    const r2 = anneal(G, base, tiles, base, (L) => fullScorer(L, score), { seed: 5, iters: 3000 });
    expect(r1.iters).toBe(3000);
    expect(validateBlds(G, r1.layout, tiles)).toEqual([]);
    expect(r1.score).toBe(score(r1.layout));
    expect(r1.score).toBeGreaterThanOrEqual(score(base));
    expect(r2.layout).toEqual(r1.layout);
    expect(progress.at(-1)).toBe(3000);
  });

  it("stops on a time budget and on cancel", () => {
    const r = anneal(G, base, tiles, base, (L) => fullScorer(L, score), { seed: 1, seconds: 0.2 });
    expect(r.elapsedMs).toBeGreaterThanOrEqual(200);
    const signal = { aborted: true };
    expect(anneal(G, base, tiles, base, (L) => fullScorer(L, score), { seed: 1, iters: 1e6, signal }).iters).toBe(0);
  });
});
