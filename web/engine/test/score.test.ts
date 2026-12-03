import { describe, expect, it } from "vitest";
import { type Town, availableChar, layoutOf, relations, score, search, validateBlds } from "../index.js";
import { evaluate, regrowPerH, split, tierOf } from "../src/economy.js";
import { FastScore } from "../src/fastscore.js";
import { fastcheck } from "../src/layout.js";
import { type StartOpts, buildStart, makeCtx, totalScore, values } from "../src/score.js";
import { placeFree } from "../src/geometry.js";
import { DEFAULT_LAUNCH } from "../src/decode.js";
import { gd, repoJson } from "./helpers.js";

const G = gd();
// data/save.json follows the live game; the tests assert the morning (harvest 3) town of 2 Dec, pinned here.
const town = repoJson<Town>("data/fixtures/save-2dec-morning.json");
// tools/layout.py reads the launch from the raw save when data/save.json has none; the save of 2 Dec has the
// default one (the parity check passes the raw save's launch explicitly).
const launch = town.last_harvest ?? DEFAULT_LAUNCH;

describe("economy model (tools/economy.py)", () => {
  it("house ability tiers switch on at stored levels 3, 6 and 8", () => {
    expect([null, 0, 2, 3, 5, 6, 7, 8, 20].map(tierOf)).toEqual([0, 0, 0, 1, 1, 2, 2, 3, 3]);
  });

  it("regrowth: base timer, booster rounded as the game does", () => {
    expect(regrowPerH(180, 0, 0)).toBe(20);
    expect(regrowPerH(180, 0.25, 1)).toBe(25); // round(180 / 1.25) = 144 s
    expect(regrowPerH(180, 0.25, 0.5)).toBe(22.5);
    expect(regrowPerH(null, 0.25, 1)).toBe(0);
  });

  it("a tile's yield is split by take frequency, capped at each harvester's draw", () => {
    const s = split([[0, 45, 15], [1, 7.5, 7.5]], 20);
    expect(s.get(1)).toBeCloseTo(20 / 3);
    expect(s.get(0)! + s.get(1)!).toBeCloseTo(20);
    const capped = split([[0, 2, 10], [1, 100, 10]], 20);
    expect(capped.get(0)).toBe(2);
    expect(capped.get(1)).toBe(18);
  });

  it("the save's town: the numbers of economy.py report (reach model)", () => {
    const ctx = makeCtx(G, town, { launch, harvestModel: "reach" });
    const { base, tiles } = buildStart(ctx, { noReserve: true });
    const { s, r1 } = totalScore(ctx, base, tiles, base);
    const e = r1.economy;
    expect(e.hourly.kWheat).toBeCloseTo(140.0, 6);
    expect(e.hourly.kWood).toBeCloseTo(53.33, 2);
    expect(e.burst.kStone).toBe(10);
    expect(values(ctx).V.kGold).toBe(1);
    expect(s).toBeGreaterThan(120);
    expect(s).toBeLessThan(140);
    // no values: rates only
    const ks = r1.active.map(([k]) => k);
    const hk: Uint32Array[] = [];
    for (const [k, h] of r1.active) hk[k] = h;
    expect(evaluate(r1.model, ks, ks.length, hk, new Uint32Array(2), new Uint32Array(2), null).value).toBeNull();
  });

  it("with the simulated harvest the burst is what the simulated workers collect", () => {
    const ctx = makeCtx(G, town, { launch });
    const { base, tiles } = buildStart(ctx, { noReserve: true });
    const { r1 } = totalScore(ctx, base, tiles, base);
    const hv = r1.harvest!;
    expect(hv.runs).toBe(12);
    expect(r1.economy.burst.kStone).toBe(hv.collected.kStone ?? 0);
    expect(r1.metrics.v_structure).toBe(0);
    expect(r1.metrics.harvest).toMatchObject({ gold: 0 });
  });
});

describe("incremental score (FastScore)", () => {
  it("equals the full score after each of 600 random valid moves (reach model: save; scaffolds + planned; lookahead 3)", () => {
    const cases: [StartOpts, number][] = [[{}, 0], [{ scaffold: [11, 14, 15], planned: ["kForest", "kIdleLumberyard"] }, 0], [{}, 3]];
    for (const [o, look] of cases) {
      const ctx = makeCtx(G, town, { launch, lookaheadLevels: look, harvestModel: "reach" });
      const { base, start, tiles, plan } = buildStart(ctx, o);
      plan.forEach((t, k) => {
        const b = placeFree(G, start, tiles, t, 2000 + k);
        if (b) start.push(b);
      });
      const r = fastcheck(ctx, start, tiles, base, 600, 7);
      expect(r).toMatchObject({ supported: true, checked: 600, bad: 0 });
    }
    // 0.8 s on an idle machine, 12 s at a load average of 32: vitest's 5 s default timed it out under load.
  }, 120000);

  it("equals the full score with the simulated harvest (planned Gold Mine staffed + boulder, wheat-touch, scripted aim)", () => {
    const idle = town.chars.filter((c) => c.unlocked && c.state === "kIdle").map((c) => String(c.type));
    const ctx = makeCtx(G, town, { launch, aim: "scripted", wheatTouch: 25, staff: { 2000: idle[idle.length - 1] } });
    const { base, start, tiles } = buildStart(ctx, { planned: ["kGoldMine", "kBoulder"] });
    const r = fastcheck(ctx, start, tiles, base, 60, 7);
    expect(r).toMatchObject({ supported: true, checked: 60, bad: 0 });
  }, 120000);

  it("is unsupported (search falls back to the full score) for an overlapping layout", () => {
    const ctx = makeCtx(G, town, { launch });
    const { base, tiles } = buildStart(ctx);
    const L = base.map((b) => ({ ...b }));
    L[1] = { ...L[1], x: L[0].x, y: L[0].y };
    expect(new FastScore(ctx, L, tiles, base).supported).toBe(false);
  });
});

describe("contract entry points", () => {
  it("score() of the save's layout: total, metric rows, a second stage only with planned buildings", () => {
    const r = score(G, town, layoutOf(town), { launch });
    expect(r.moved).toEqual([]);
    expect(r.metrics.find((m) => m.key === "wheat_h")?.value).toBeCloseTo(140.0, 0); // 140.8 before PR #7 F1/F2 (a half-drained tile counted twice)
    expect(r.scores!.human).toBe(r.total);
    expect(r.scores!.scripted).not.toBe(r.total);
    expect(r.harvest!.stage1!.buildings.length).toBeGreaterThan(0);
    expect(r.stage2).toBeNull(); // this save owns no unbuilt house blueprint to reserve
    expect(score(G, town, layoutOf(town), { launch, planned: ["kForest"] }).stage2).not.toBeNull();
    const pts = r.metrics.filter((m) => m.points).map((m) => m.key);
    expect(pts).toEqual(expect.arrayContaining(["v_production"]));
  }, 60000);

  it("relations() lists sources, the launch line and uncovered resource tiles", () => {
    const r = relations(G, town, layoutOf(town), { launch });
    const farm = r.sources.find((s) => s.type === "kIdleFarm")!;
    expect(farm.kind).toBe("ws");
    expect(farm.hits.length).toBe(6);
    expect(r.launch.path.length).toBeGreaterThan(0);
    expect(r.uncovered.length).toBeGreaterThan(0); // the boulders: no stone mine
  });

  it("search(): seeded, full budget, valid result at least as good as the start (reach model)", () => {
    const opts = { seed: 3, iters: 4000, launch, harvestModel: "reach" as const };
    const a = search(G, town, null, opts);
    const b = search(G, town, null, opts);
    expect(a.iters).toBe(4000);
    expect(a.score.total).toBe(b.score.total);
    expect(a.layout).toEqual(b.layout);
    const ctx = makeCtx(G, town, { launch });
    const { tiles } = buildStart(ctx);
    expect(validateBlds(G, a.buildings, tiles)).toEqual([]);
    expect(a.score.total).toBeGreaterThanOrEqual(score(G, town, layoutOf(town), { launch, harvestModel: "reach" }).total);
  }, 60000);

  it("search() with the simulated harvest tunes the launch and reports both aims, the exact launch and the aim", () => {
    const opts = { seed: 2, iters: 150, launch };
    const a = search(G, town, null, opts);
    const b = search(G, town, null, opts);
    expect(a.score.total).toBe(b.score.total);
    expect(a.launch).toEqual(b.launch);
    expect(a.launch!.order!.length).toBeGreaterThan(1);
    expect(a.launchExact!.player_y_world).toBe(-0.84375);
    expect(a.score.scores!.human).toBe(a.score.total);
    expect(a.aim!.offset_value.length).toBe(9);
    expect(a.aim!.text).toMatch(/^Stand at x /);
    expect(a.score.total).toBeGreaterThanOrEqual(score(G, town, layoutOf(town), { launch }).total - 1e-9);
  }, 120000);

  it("search() places planned buildings in a second phase", () => {
    const owned = new Set(town.chunks.filter((c) => c.purchased).map((c) => `${c.cx},${c.cy}`));
    const next = town.chunks.find((c) => !c.purchased && [[1, 0], [-1, 0], [0, 1], [0, -1]].some(([dx, dy]) => owned.has(`${c.cx + dx},${c.cy + dy}`)))!;
    const r = search(G, town, null, { seed: 1, iters: 1500, planIters: 500, planned: ["kForest"], launch,
      extraChunks: [[next.cx, next.cy]], harvestModel: "reach" });
    expect(r.planned.some((p) => p.id === 2000 && p.type === "kForest")).toBe(true);
    expect(r.iters).toBe(2000);
  }, 60000);
});

describe("Gold Mine staff (layout.available_char)", () => {
  it("never picks kInfluencer, which the save marks unlocked at level 0 but the game does not offer", () => {
    const c = (type: string, x: Partial<Town["chars"][number]> = {}) =>
      ({ type, unlocked: true, lvl: 0, num_battles: 0, state: "kIdle", ...x }) as Town["chars"][number];
    const t = { char_worker_order: ["kShade"], chars: [] } as unknown as Town;
    expect(availableChar(t, c("kInfluencer"))).toBe(false);
    expect(availableChar(t, c("kShade"))).toBe(true);
    expect(availableChar(t, c("kCogitator", { lvl: 2 }))).toBe(true);
    expect(availableChar(t, c("kEmbedded", { num_battles: 1 }))).toBe(true);
    expect(availableChar(t, c("kLocked", { unlocked: false, lvl: 5 }))).toBe(false);
  });
});
