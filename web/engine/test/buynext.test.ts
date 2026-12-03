import { describe, expect, it } from "vitest";
import { buyableChunks, buyNext, bundleFor, type BuyRow, chunkPrice, pocketSpans, ranked, RELAYOUT_ITERS, trappedAt } from "../src/buynext.js";
import { inRange } from "../src/geometry.js";
import { nextCost } from "../src/upgrades.js";
import type { Town } from "../index.js";
import { gd, repoJson } from "./helpers.js";

// tools/buy_next.py's rules that do not need a simulation (the full result is checked against Python by
// tools/parity_check.py buynext).
const grid = (owned: number) => ({ chunks: Array.from({ length: 25 }, (_, i) => ({ cx: i % 5, cy: Math.floor(i / 5), purchased: i < owned, stone_road_tiles: 0 })) });

describe("land", () => {
  it("costs (purchased chunks + 1) x 100 gold, from the save in hand (BaseGridMgr.GetExpansionCost)", () => {
    // 2 Dec: the director quoted 500 for chunk (1,2) from a plan made when 4 were owned; the game charged 600 with 5
    expect(chunkPrice(grid(4))).toBe(500);
    expect(chunkPrice(grid(5))).toBe(600);
    expect(chunkPrice(grid(6))).toBe(700);
  });
  it("is sold next to owned land, inside the 5 x 5 grid", () => {
    const t = { chunks: [{ cx: 0, cy: 0, purchased: true, stone_road_tiles: 0 }, { cx: 1, cy: 0, purchased: false, stone_road_tiles: 0 }] } as unknown as Town;
    expect(buyableChunks(t)).toEqual([[1, 0], [0, 1]]);
    const fx = repoJson<Town>("data/fixtures/save-2dec-1531.json");
    for (const c of buyableChunks(fx)) expect(fx.chunks.find((x) => x.cx === c[0] && x.cy === c[1])?.purchased ?? false).toBe(false);
  });
});

describe("pocket spans (harvest_sim.pocket_spans)", () => {
  it("finds the longest stretch a worker's bounces stay inside the box", () => {
    // worker 0 wanders, then bounces inside a 1 x 1 square from t = 2 to t = 9; worker 1 never bounces
    const at: [number, number, number, number, number][] = [
      [0, 0, 1, 0, 0], [1, 0, 2, 10, 0], [2, 0, 3, 20, 5],
      [3, 0, 4, 20.5, 5.5], [5, 0, 3, 20.2, 5.1], [9, 0, 4, 20.9, 5.9], [10, 0, 5, 30, 30],
    ];
    const sp = pocketSpans(at, 2);
    expect(sp[0][0]).toBe(7);
    expect(sp[0][1]).toBe(2);
    expect(sp[0][3]).toEqual([3, 4]);
    expect(sp[1]).toEqual([0, 0, 0, []]);
  });
});

describe("ranking (Codex, PR #13)", () => {
  const row = (key: string, extra: Partial<BuyRow> = {}): BuyRow =>
    ({ key, kind: "land", type: null, name: "Land", cost: { kGold: 600 }, unlock: false, gain_h: 10, payback_h: 60, ...extra });
  it("never ranks land whose every option traps a worker (its bare row comes back scored, with skip set)", () => {
    const trapped = row("land:3,0", { skip: "every option on that land traps a worker in a pocket" });
    expect(ranked([trapped, row("land:0,1")]).map((r) => r.key)).toEqual(["land:0,1"]);
  });
});

describe("buy next on the fixture save (human aim, 1 harvest/h)", () => {
  const G = gd();
  const town = repoJson<Town>("data/fixtures/save-2dec-1531.json");
  const opts = { aim: "human" as const, harvestsPerHour: 1, steps: 0, goldPerRun: 500 };
  // about 2 minutes, synchronous: run while the file is collected, not in beforeAll (a hook that blocks the worker that
  // long makes vitest's own "onTaskUpdate" call time out and fail the run, though every test passes)
  const out = buyNext(G, town, opts);

  it("counts a row's trapped harvests at the launch it is scored at, even when that is the town's (Codex, PR #13)", () => {
    // the Farm used to keep 2 from its re-tuned launch while the town's launch it took traps a worker in 5 of 12
    const checked = out.rows.filter((r) => r.trapped !== null && r.trapped !== undefined);
    expect(checked.length).toBeGreaterThan(0);
    for (const r of checked) {
      const res = out.results![r.key];
      expect([r.launch![0], r.launch![1][0], r.launch![1][1]]).toEqual([res.launch.x, res.launch.aim[0], res.launch.aim[1]]);
      const tr = trappedAt(G, town, opts, res.town, res.launch);
      expect({ key: r.key, trapped: r.trapped }).toEqual({ key: r.key, trapped: tr });
      expect(tr).toBeLessThanOrEqual(out.base.trapped);
    }
  });

  it("measures every gain against the town re-laid out with no purchase, reported once (PR #13 round 2)", () => {
    const rl = out.relayout!;
    expect(rl.iters).toBe(RELAYOUT_ITERS);
    if (rl.used) {
      expect(out.base.value).toBe(rl.value);
      expect(rl.value!).toBeGreaterThan(out.now.value);
      expect(rl.trapped === 0 || rl.trapped! < rl.now_trapped).toBe(true);
      expect(rl.dead!).toBeLessThanOrEqual(rl.now_dead);
    }
    for (const r of out.rows) expect(Math.abs(r.value! - out.base.value - r.gain_h!)).toBeLessThan(1e-9);
  });

  it("returns the re-laid town as the base, so a row's before / after shows only its purchase (Codex, PR #13 round 2)", () => {
    // baseResult.town used to be the town as it stands while every row was scored on the re-layout: the web app's
    // mini-map then drew the re-layout's moves as caused by each purchase
    const rl = out.relayout!;
    expect(rl.used).toBe(true);
    const base = out.baseResult!;
    const at = new Map(base.town.buildings.map((b) => [b.id, [b.x, b.y, b.rotation ?? 0]]));
    expect(rl.moves!.length).toBeGreaterThan(0);
    for (const m of rl.moves!) expect(at.get(m.id)).toEqual(m.to);
    expect(out.baseTown).toBe(base.town);
    expect(out.nowTown).not.toBe(base.town);
    const ups = out.rows.filter((r) => r.kind === "upgrade" && out.results![r.key]);
    expect(ups.length).toBeGreaterThan(0);
    for (const r of ups) {
      const moved = out.results![r.key].town.buildings.filter((b) => {
        const a = at.get(b.id);
        return !a || a[0] !== b.x || a[1] !== b.y || a[2] !== (b.rotation ?? 0);
      }).map((b) => b.id);
      expect({ key: r.key, moved }).toEqual({ key: r.key, moved: [] });
    }
  });

  it("lists what the model cannot value apart, with cost, affordability and card text; unlocks stay first (PR #13 round 2)", () => {
    expect(out.unvalued.length).toBeGreaterThan(0);
    for (const r of out.unvalued) {
      expect(Array.isArray(r.text)).toBe(true);
      expect(r.afford_now).toBeTypeOf("boolean");
      expect(["kGoldMine", "kIdleFarm", "kIdleLumberyard"]).not.toContain(r.type);
    }
    expect([...out.rows, ...out.unranked].some((r) => r.unvalued)).toBe(false);
    const nu = out.rows.filter((r) => r.unlock).length;
    expect(out.rows.slice(0, nu).every((r) => r.unlock)).toBe(true);
  });

  it("takes the gold a run pays from the Gold per run setting (Codex, PR #13)", () => {
    expect(out.run_gold_h).toBe(500);
    expect(out.income_h.kGold).toBe(out.base.rates.kGold + 500);
  });
});

describe("harvester bundles (PR #13 round 2)", () => {
  it("costs and simulates a saturated harvester's upgrade with a new tile in its range as one purchase", () => {
    const G = gd();
    const town = repoJson<Town>("data/fixtures/save-2dec-1531.json");
    const lum = town.buildings.find((b) => b.type === "kIdleLumberyard")!;
    // the fixture's Lumberyard has no room in range: clear the stat buildings and idols near it
    const near = (b: Town["buildings"][number]) => Math.min(...b.cells.map(([x, y]) => Math.max(Math.abs(x - lum.x), Math.abs(y - lum.y)))) <= 4;
    const statLike = new Set(["kGraveyardIdol", "kConsulate", "kBattlefieldIdol", "kWheelwright", "kDesertIdol", "kMatchMaker", "kJeweler"]);
    town.buildings = town.buildings.filter((b) => !(b.state === "kNormal" && statLike.has(String(b.type)) && near(b)));
    const x = bundleFor(G, town, { aim: "human", harvestsPerHour: 1 }, lum.id, 1)!;
    expect(x).not.toBeNull();
    const want: Record<string, number> = { ...nextCost(G.buildings.kIdleLumberyard, lum.upgrade_lvl as number) };
    for (const [r, a] of Object.entries(G.buildings.kForest.build_cost ?? {})) if (a) want[r] = (want[r] ?? 0) + a;
    expect(x[0].cost).toEqual(want);
    expect(x[0].places!.length).toBe(1);
    const [id, fx, fy, rot] = x[0].places![0];
    expect(inRange(G, { id: lum.id, type: "kIdleLumberyard", x: lum.x, y: lum.y, rot: lum.rotation ?? 0, lvl: (lum.upgrade_lvl as number) + 1, state: "kNormal", planned: false },
      { id, type: "kForest", x: fx, y: fy, rot, lvl: 0, state: "kNormal", planned: false })).toBe(true);
  }, 300_000);
});
