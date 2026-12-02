import { describe, expect, it } from "vitest";
import { type Town, ownedTiles, townFromSave } from "../index.js";
import * as hs from "../src/harvest.js";
import { gd, repoJson } from "./helpers.js";

// Buildings that complete during a harvest (harvest_sim.selftest_complete; BuildingInst.AddUpgradePts): the town as
// written before harvest 5 (2 Dec 15:54) at the launch harvest 5 used. The gold numbers are Python's
// (tools/harvest_sim.py selftest), which checks them against the splitmix roll sequence itself.
const G = gd();
const town = repoJson<Town>("data/fixtures/save-2dec-pre-harvest5.json");
const H5: hs.LaunchXY = [24.28359603881836, [0.29433849453926086, 0.9557012915611267]];

describe("scaffolds and upgrades that complete during a harvest", () => {
  const tiles = ownedTiles(town);
  const base = townFromSave(town);
  const ix = new Map(base.map((b, i) => [b.id, i]));
  const gm = ix.get(41)!;
  const rk = ix.get(42)!;
  const stock = hs.stockFromSave(base, town);
  const harvest = (L: typeof base, need: number | null = null, stage: boolean[] | null = null) => {
    const f = new hs.Field(G, L, tiles, town, stage);
    if (need !== null) f.bpNeed[gm] = need;
    const [ce, sm] = hs.townBonuses(G, L, stage);
    const P = hs.pack(f, hs.crewFromSave(town), stock, ce, sm);
    return { f, P, r: hs.run(P, H5[0], H5[1][0], H5[1][1], 0) };
  };
  const withGm = (state: string) => base.map((b, i) => (i === gm ? { ...b, state } : b));

  it("the Road Keeper is kCobbler; its scaffold needs 5 points when the asset says 0 (GetUpgradeTgt)", () => {
    const f = new hs.Field(G, base, tiles, town);
    expect([f.bpState[rk], f.bpNeed[rk], f.rk1[rk]]).toEqual([1, 1, 0.1]);
    const built = base.map((b, i) => (i === rk ? { ...b, state: "kNormal" } : b));
    expect(hs.townBonuses(G, built)[1]).toBe(1.1);
  });

  it("a staffed Gold Mine scaffold mines from the hit after it completes; an upgrade mines at its new level", () => {
    const built = harvest(base).r;
    expect([built.bounces[gm], built.gold]).toEqual([166, 156]);
    const scaf = harvest(withGm("kScaffold"), 1).r;
    expect([scaf.bounces[gm], scaf.bp[gm], scaf.gold]).toEqual([166, 1, 155]);
    const upg = harvest(withGm("kUpgrading"), 1);
    expect(upg.f.effect1[gm]?.[1]).toBe(3);
    expect([upg.r.bounces[gm], upg.r.gold]).toEqual([166, 181]);
    expect(harvest(withGm("kUpgrading"), 10 ** 6).r.gold).toBe(156);
  });

  it("a Road Keeper completing in the lane speeds up the workers launched after it", () => {
    const L = base.map((b, i) => (i === rk ? { ...b, x: 22, y: 1, rot: 2 } : b));
    const stage = L.map((b, i) => !b.planned && i !== gm);
    const { P, r } = harvest(L, null, stage);
    expect(r.bp[rk]).toBe(1);
    const P0 = { ...P, rk1: new Float64Array(P.n) };
    const r0 = hs.run(P0, H5[0], H5[1][0], H5[1][1], 0);
    expect(Array.from(r0.bounces)).not.toEqual(Array.from(r.bounces));
  });
});

describe("harvest 6 (2 Dec 16:27): the Guild Hall pocket, at the launch the game recorded", () => {
  const t6 = repoJson<Town>("data/fixtures/save-2dec-pre-harvest6.json");
  const L = townFromSave(t6);
  const f = new hs.Field(G, L, ownedTiles(t6), t6);
  const [ce, sm] = hs.townBonuses(G, L);
  const P = hs.pack(f, hs.crewFromSave(t6), hs.stockFromSave(L, t6), ce, sm);
  const r = hs.run(P, 21.130403518676758, 0.8923011422157288, 0.4514405131340027, 0);

  it("the bottom wall is the plane y -0.5 and the Guild Hall's circle reaches its empty corner cell", () => {
    expect(f.bottom_top).toBe(-0.5);
    const gh = L.findIndex((b) => b.id === 50);
    expect([...f.ov.values()]).toContain(gh);
  });

  it("the workers stay in the pocket (game: gold 0; only the Guild Hall and the Alchemist completed)", () => {
    // seed 0 at the game's frame rate (230 fps, +-10 % frame times; harvest_sim selftest_games judges 16 seeds):
    // one worker slips out where the Guild Hall's circle meets the bottom wall, as in Python
    expect(r.gold).toBe(0);
    expect(Array.from(r.ends).filter((e) => e < 0).length).toBe(1);
    const done = L.map((b, i) => (f.bpState[i] && r.bp[i] >= f.bpNeed[i] ? b.type : null)).filter(Boolean).sort();
    expect(done).toEqual(["kAlchemist", "kGuildHall"]);
  });
});
