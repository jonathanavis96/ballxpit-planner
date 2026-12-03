/**
 * The town economy of tools/economy.py: steady-state production in resources per hour, from the game data and the
 * save. A port of `build_model`, `evaluate`, `rates_per_hour`, `shopping_list` and `derive_values`, plain data and
 * bit-set loops in the same order as the Python so the floats come out the same. The game rules behind it (tile
 * regrowth, harvesters, house ability tiers, harvest bursts, values) are documented in economy.py's docstring and
 * notes/economy-model.md.
 *
 * Bit sets over building indices are Uint32Array words (src/bits.ts); `evaluate` takes the per-source hit sets
 * indexed by source number, so the incremental scorer (src/fastscore.ts) can pass its own arrays without copying.
 */
import type { GameData, Town } from "../types.js";
import { bit, nwords, popcount, popcountAnd, setBit } from "./bits.js";
import type { Bld, Roles } from "./geometry.js";
import { pyFmtF, pyRound, pySum, truthy } from "./py.js";
import { classify } from "./upgrades.js";

export const RES = ["kGold", "kWheat", "kWood", "kStone", "kGem"] as const;
export const RES_NAME: Record<string, string> = { kGold: "gold", kWheat: "wheat", kWood: "wood", kStone: "stone", kGem: "crystal" };
const RES_IDX: Record<string, number> = { kGold: 0, kWheat: 1, kWood: 2, kStone: 3, kGem: 4 };
/** Stored character levels where a house ability gains a tier (shown 4, 7, 9). */
export const HOUSE_TIER_LVLS = [3, 6, 8] as const;

export interface EconOpts {
  /** One harvest per day, a day per run; 2 Dec: 3 harvests in 6.5 h of play. */
  harvests_per_hour: number;
  /** Value a house ability that is this many resident levels away or fewer ... */
  lookahead_levels: number;
  /** ... at discount ** levels_away. */
  lookahead_discount: number;
  /** XP aura on a house whose resident is not unlocked yet (reserved blueprint). */
  planned_house_weight: number;
  /** Build points an exposed scaffold gets in one harvest (2 Dec harvest 1: ~31 on 4). */
  bp_per_harvest: number;
  /** Worker bounces on an Iron Fortress per harvest (+4 bp to scaffolds in range each). */
  fortress_bounces: number;
  /** Value share of a resource the stock in hand already covers. */
  surplus_floor: number;
  /** 'sim': simulate the harvest (src/harvest.ts, through evaluate's `harvest` callback); 'reach': the old proxy. */
  harvest_model: "sim" | "reach";
  /** Simulated harvests per evaluation (launches spread by the aim mode, sampled stock). */
  harvest_runs: number;
  /** ... in scripted aim (the helper's +-0.3 degree, +-0.03 tile error). */
  scripted_runs: number;
  /** What the player is saving for (GOALS): its value is multiplied by goal_weight. */
  goal: Goal;
  goal_weight: number;
  /** Build first: every build site needs min(this, points left) build points per simulated harvest (0: off). */
  site_min_bp: number;
  /** ... gold equivalents per hour off per site, x the share of that it misses. */
  site_penalty: number;
  /** A scaffold that unlocks a character: ALL its points in one harvest, penalty x this. */
  unlock_site_weight: number;
  /** Resource-tile rule (tileRule): a wheat field, forest or boulder no harvester in range drains must get at least
   * this many harvest bounces (wheat: touches) on average, and one the town has a harvester for must be in a
   * harvester's range ... */
  dead_min_bounces: number;
  /** ... gold equivalents per hour off per tile out of range + x the bounce share missed. */
  dead_penalty: number;
  /** ... and must be bounced (wheat: touched) in at least this share of the simulated harvests (economy.py). A tile
   * out of every harvester's range passes when it is bounced that reliably (in the bounce path). */
  dead_min_hit: number;
  /** A scaffold harvester (Farm, Lumberyard) covers its range for tileRule once the harvest finishes it within this
   * many harvests (siteFinish x this >= 1). */
  site_range_harvests: number;
}

export type Goal = "build" | "mixed" | "resources" | "balanced" | "stone" | "gold";
/** economy.GOALS: the value keys a goal multiplies by goal_weight (mixed / balanced: none). The player picks build
 * (construction first, the default), mixed or resources (resources first) before the search. */
export const GOALS: Readonly<Record<Goal, readonly string[]>> = {
  build: ["bp"], mixed: [], resources: ["kGold", "kStone"], balanced: [], stone: ["kStone"], gold: ["kGold"],
};
/** economy.GOAL_SITE_MIN_BP: build first for every goal: build points each build site must get per harvest. */
export const GOAL_SITE_MIN_BP: Readonly<Record<Goal, number>> = {
  build: 8, mixed: 1, resources: 1, balanced: 1, stone: 1, gold: 1,
};

export const DEFAULT_OPTS: Readonly<EconOpts> = {
  harvests_per_hour: 0.5,
  lookahead_levels: 0,
  lookahead_discount: 0.5,
  planned_house_weight: 0.5,
  bp_per_harvest: 8,
  fortress_bounces: 1,
  surplus_floor: 0.1,
  harvest_model: "sim",
  harvest_runs: 12,
  scripted_runs: 8,
  goal: "balanced",
  goal_weight: 4.0,
  site_min_bp: 0,
  site_penalty: 500.0,
  unlock_site_weight: 5.0,
  dead_min_bounces: 0.25,
  dead_penalty: 400.0,
  dead_min_hit: 0.875,
  site_range_harvests: 2,
};

/** Gold-equivalent values the save cannot give (no market for them); resources come from deriveValues. */
export const DEFAULT_VALUES: Readonly<Record<string, number>> = { xp: 0.1, bp: 2.0, stat: 5.0 };

export type Values = Record<string, number>;

export function optsWith(o?: Partial<EconOpts>): EconOpts {
  return { ...DEFAULT_OPTS, ...(o ?? {}) };
}

// ---------------------------------------------------------------- abilities

/** {char type: stored level} for unlocked characters (economy.char_levels). */
export function charLevels(town: Town): Map<string, number | null> {
  const out = new Map<string, number | null>();
  for (const c of town.chars) if (truthy(c.unlocked)) out.set(String(c.type), c.lvl ?? null);
  return out;
}

export function tierOf(lvl: number | null | undefined): number {
  let n = 0;
  for (const t of HOUSE_TIER_LVLS) if (lvl !== null && lvl !== undefined && lvl >= t) n++;
  return n;
}

export interface HouseInfo {
  char: string;
  /** Stored level, null when the resident is locked. */
  lvl: number | null;
  tier: number;
  away: number;
  unlocked: boolean;
}

/**
 * (weight, tier, info) of the house ability of type t: weight 1 when active, discount ** levels_away when lookahead
 * covers it (valued at tier 1), else 0.
 */
export function houseAbility(gd: GameData, t: string, levels: Map<string, number | null>, opts: EconOpts):
  { w: number; tier: number; info: HouseInfo | null } {
  const ch = gd.buildings[t]?.houses_char;
  if (!ch) return { w: 0.0, tier: 0, info: null };
  const lv = levels.has(ch) ? levels.get(ch)! : null;
  const tier = tierOf(lv);
  const away = tier ? 0 : HOUSE_TIER_LVLS[0] - (lv !== null ? lv : 0);
  const info: HouseInfo = { char: ch, lvl: lv, tier, away, unlocked: lv !== null };
  if (tier) return { w: 1.0, tier, info };
  if (lv !== null && away <= opts.lookahead_levels) return { w: opts.lookahead_discount ** away, tier: 1, info };
  return { w: 0.0, tier: 0, info };
}

function at<T>(v: T | T[] | null | undefined, i: number): T | null {
  if (Array.isArray(v)) return v[Math.min(i, v.length - 1)];
  return v ?? null;
}

// ---------------------------------------------------------------- model

/** Plain-data parameters of one building (economy.building_model). Resources are indices into RES. */
export interface BModel {
  house: HouseInfo | null;
  /** Resource tile: [resource, base timer s, capacity]. */
  tile?: [number, number | null, number | null];
  /** Harvester: [resource, takes up to, every s, weight]. */
  harv?: [number, number, number | null, number];
  /** A workstation scaffold with no worker: the harvester it is once built and staffed (weight 1; siteFuture). */
  harv_built?: [number, number, number | null, number];
  /** Regrowth booster: [resource, bonus (0.25 = 25 %), weight]. */
  boost?: [number, number, number];
  /** House-XP aura: [bonus, weight]. */
  xp_aura?: [number, number];
  aura_w?: number;
  launch_w?: number;
}

export type SrcKind = "ws" | "house" | "regrow" | "aura_house" | "aura_stat" | "aura_any" | "aura_scaffold";
const KIND_CODE: Record<SrcKind, number> = { ws: 0, house: 1, regrow: 2, aura_house: 3, aura_stat: 4, aura_any: 5, aura_scaffold: 6 };

export interface Model {
  n: number;
  b: BModel[];
  tiles: number[];
  /** [building index, kind] per source, in layout.sources() order. */
  src: [number, SrcKind][];
  /** Kind codes of src (0 ws, 1 house, 2 regrow, 3..6 auras). */
  srcCode: Int8Array;
  xp_rate: number[];
  bp: number[];
  /** economy.build_model site_req: build points each build site should get per harvest (0: not a site / rule off). */
  site_req: number[];
  /** economy.build_model site_w: unlock_site_weight for a character-unlock site, else 1. */
  site_w: number[];
  bp_mask: Uint32Array;
  opts: EconOpts;
  xp_char_h: number;
  fortress_bp: number;
  /** economy.build_model bp_left: build points each build site still needs (0: not a site). */
  bp_left: number[];
}

const resIdx = (r: string | null | undefined): number => (r != null && r in RES_IDX ? RES_IDX[r] : -1);

export function buildingModel(gd: GameData, b: Bld, levels: Map<string, number | null>, opts: EconOpts,
  ro: Roles, workers: Map<number, unknown>): BModel {
  const d = gd.buildings[b.type];
  const out: BModel = { house: null };
  if ("resource" in ro) out.tile = [resIdx(ro.resource), at(d.task_secs, b.lvl), at(d.capacity, b.lvl)];
  const { w: wHouse, tier, info } = houseAbility(gd, b.type, levels, opts);
  out.house = info;
  if (ro.harvest) {
    const [res, kind] = ro.harvest;
    let w: number, lvl: number;
    if (kind === "workstation") {
      w = b.planned || truthy(workers.get(b.id)) ? 1.0 : 0.0;
      lvl = b.lvl;
      // a scaffold harvests nothing until built; then the player staffs it, as a planned one (siteFuture)
      if (!w && b.state === "kScaffold") out.harv_built = [resIdx(res), lvl + 1, at(d.task_secs, lvl), 1.0];
    } else {
      w = wHouse;
      lvl = Math.max(tier - 1, 0);
    }
    out.harv = [resIdx(res), lvl + 1, at(d.task_secs, lvl), w];
  }
  if ("regrow" in ro) out.boost = [resIdx(ro.regrow), (at(d.bonus_amt, Math.max(tier - 1, 0)) ?? 0) / 100.0, wHouse];
  if (ro.aura === "house") out.xp_aura = [(at(d.bonus_amt, Math.max(tier - 1, 0)) ?? 0) / 100.0, wHouse];
  else if (ro.aura === "stat" || ro.aura === "any" || ro.aura === "scaffold") out.aura_w = wHouse;
  if (ro.launch) out.launch_w = wHouse;
  return out;
}

/** economy.unlocks_char: a scaffold whose building houses a character (houses_char, kHousing). */
export function unlocksChar(gd: GameData, b: { type: string; state: string }): boolean {
  const d = gd.buildings[b.type];
  return b.state === "kScaffold" && !!d?.houses_char && d?.cat === "kHousing";
}

export function needsBp(b: { state: string }): boolean {
  return b.state === "kScaffold" || b.state === "kUpgrading";
}

/** Build points this building still needs (scaffold or upgrade in progress), else 0 (economy.bp_left). */
export function bpLeft(gd: GameData, b: Bld, sb: Town["buildings"][number] | undefined): number {
  let need: number;
  if (b.state === "kScaffold") {
    // BuildingInst.GetUpgradeTgt 0x1804B26C0: NumScaffoldBounces, or 5 when the asset leaves it 0
    need = (sb?.scaffold_bounces_needed || gd.buildings[b.type].scaffold_bounces || 5) as number;
  } else if (b.state === "kUpgrading") {
    need = at(gd.buildings[b.type].upgrade_pts, b.lvl) || 0;
  } else {
    return 0;
  }
  const have = sb && sb.state === b.state ? (sb.upgrade_pts ?? 0) : 0;
  return Math.max(need - have, 0);
}

/** economy.build_model: everything evaluate() needs about layout L, index-aligned with L. */
export function buildModel(gd: GameData, L: Bld[], town: Town, opts: Partial<EconOpts> | undefined,
  roles: (t: string) => Roles, src: [number, SrcKind][]): Model {
  const o = optsWith(opts);
  const workers = new Map<number, unknown>(town.buildings.map((sb) => [sb.id, sb.worker_char]));
  const byId = new Map(town.buildings.map((sb) => [sb.id, sb]));
  const unlocked = charLevels(town);
  const st = (town.stats ?? {}) as Record<string, number | null | undefined>;
  const hours = (st.PlayTime || 0) / 3600.0;
  const killsH = hours ? (st.NumKills || 0) / hours : 0.0;
  const xpCharH = killsH / Math.max(unlocked.size, 1); // 1 XP per kill, shared over characters
  const bm = L.map((b) => buildingModel(gd, b, unlocked, o, roles(b.type), workers));
  const xpRate = L.map((b, i) => {
    const info = bm[i].house;
    if (info === null || gd.buildings[b.type].cat !== "kHousing") return 0.0;
    return xpCharH * (info.unlocked ? 1.0 : o.planned_house_weight);
  });
  const bp = L.map((b) => (needsBp(b) ? Math.min(bpLeft(gd, b, byId.get(b.id)), o.bp_per_harvest) : 0));
  // Character unlocks come first: a scaffold of a house that brings a character needs every point in ONE harvest.
  const unlock = L.map((b) => unlocksChar(gd, b));
  const siteReq = L.map((b, i) => (needsBp(b) && o.site_min_bp
    ? (unlock[i] ? bpLeft(gd, b, byId.get(b.id)) : Math.min(bpLeft(gd, b, byId.get(b.id)), o.site_min_bp)) : 0));
  const siteW = unlock.map((u) => (u ? o.unlock_site_weight : 1.0));
  const left = L.map((b) => (needsBp(b) ? bpLeft(gd, b, byId.get(b.id)) : 0));
  const bpMask = new Uint32Array(nwords(L.length));
  bp.forEach((v, i) => { if (v) setBit(bpMask, i); });
  const tiles: number[] = [];
  bm.forEach((m, i) => { if (m.tile) tiles.push(i); });
  return {
    n: L.length, b: bm, tiles, src, srcCode: Int8Array.from(src.map(([, k]) => KIND_CODE[k])), xp_rate: xpRate,
    bp, site_req: siteReq, site_w: siteW, bp_mask: bpMask, opts: o, xp_char_h: xpCharH, fortress_bp: 4 * o.fortress_bounces,
    bp_left: left,
  };
}

/** economy.site_finish: share (0..1) of the build points site i still needs that one harvest gives it (the simulated
 * harvest's bp_by, or without one bp_per_harvest when the harvest area reaches it); 1 when it needs none. */
export function siteFinish(M: Model, i: number, hv: { bp_by: number[] } | null | undefined, reached: Uint32Array): number {
  const left = M.bp_left[i];
  if (left <= 0) return 1.0;
  const got = hv ? hv.bp_by[i] : bit(reached, i) ? M.bp[i] : 0.0;
  return Math.min(1.0, got / left);
}

/** economy.site_harvesters: [source, finish] for the stage's scaffold harvesters (harv_built). */
export function siteHarvesters(M: Model, ks: ArrayLike<number>, nk: number, hv: { bp_by: number[] } | null | undefined,
  reached: Uint32Array): [number, number][] {
  const out: [number, number][] = [];
  for (let a = 0; a < nk; a++) {
    const k = ks[a];
    const i = M.src[k][0];
    if (M.srcCode[k] === 0 && M.b[i].harv_built) out.push([k, siteFinish(M, i, hv, reached)]);
  }
  return out;
}

/** economy.site_future: resources per hour (RES order) the stage's scaffold harvesters add once built, weighted by
 * siteFinish. tileGd[t] = [regrowth per hour, draw per hour now] of the tiles built (evaluate's loop). */
function siteFuture(M: Model, ks: ArrayLike<number>, nk: number, hk: Uint32Array[], built: Uint32Array,
  tileGd: Map<number, [number, number]>, hv: { bp_by: number[] } | null | undefined, reached: Uint32Array): Float64Array {
  const out = new Float64Array(5);
  const extra = new Map<number, number>();
  for (const [k, fw] of siteHarvesters(M, ks, nk, hv, reached)) {
    if (fw <= 0) continue;
    const [hres, s, secs, hw] = M.b[M.src[k][0]].harv_built!;
    if (!secs) continue;
    const d = (hw * s * 3600.0) / secs;
    const h = hk[k];
    for (let wd = 0; wd < h.length; wd++) {
      let x = h[wd] & built[wd];
      while (x) {
        const lb = x & -x;
        const t = wd * 32 + 31 - Math.clz32(lb);
        x ^= lb;
        const gd = tileGd.get(t);
        if (gd === undefined || M.b[t].tile![0] !== hres) continue;
        const g = gd[0];
        const draw = gd[1] + (extra.get(t) ?? 0.0);
        out[hres] += fw * (Math.min(g, draw + d) - Math.min(g, draw));
        extra.set(t, (extra.get(t) ?? 0.0) + d);
      }
    }
  }
  return out;
}

/** Units per hour a tile regrows with its base timer tts0 (s), a booster of `bonus` at weight w. */
export function regrowPerH(tts0: number | null, bonus: number, w: number): number {
  if (!tts0 || tts0 <= 0) return 0.0;
  const g0 = 3600.0 / tts0;
  if (w <= 0 || bonus <= 0) return g0;
  const g1 = 3600.0 / Math.max(pyRound(tts0 / (1.0 + bonus)), 1);
  return g0 + w * (g1 - g0);
}

export interface TileDetail {
  i: number;
  res: string;
  regrow_h: number;
  draw_h: number;
  freq_h: number;
  yield_h: number;
  cap: number | null;
  /** Stock at a harvest start at most (F1): cap, or for a tile its harvesters do not drain, min(cap, (g - draw) / hph). */
  stock_cap: number;
  boost: number;
  reached: boolean;
  stock: number;
  takers: number[];
}

export interface EconInfo {
  hourly: Record<string, number>;
  burst: Record<string, number>;
  xp_h: number;
  gold_h: number;
  stat: number;
  bp_h: number;
  /** The simulated harvest (harvest model 'sim' with a callback), else null. */
  harvest: HarvestResult | null;
  /** economy.site_future: what scaffold harvesters add once built, weighted (in the value, not in hourly). */
  site_h: Record<string, number>;
  /** With detail: resources per hour by source number (insertion order as the Python dict). */
  per_src?: Map<number, number>;
  per_tile?: TileDetail[];
}

/** What economy.evaluate needs back from a simulated harvest (src/harvest.ts Ensemble has these and more). */
export interface HarvestResult {
  collected: Record<string, number>;
  bp: number;
  gold: number;
  bounces: number[];
  took: number[];
  bp_by: number[];
  runs: number;
}

/** [tile index, stock cap (capacity; for a tile not drained, what grows in one harvest interval at most), regrowth per
 * hour, takes per hour of the idle harvesters that drain it, else 0]. */
export type StockParam = [number, number, number, number];
export type HarvestFn = (stockParams: StockParam[]) => HarvestResult;

/** Values prepared for evaluate's inner loop. */
export interface PreparedValues {
  res: Float64Array;
  xp: number;
  stat: number;
  bp: number;
}

export function prepareValues(V: Values): PreparedValues {
  return { res: Float64Array.from(RES.map((r) => V[r] ?? 0.0)), xp: V.xp, stat: V.stat, bp: V.bp };
}

const HOURLY = new Float64Array(5);
const BURST = new Float64Array(5);

/**
 * economy.evaluate: rates and value of one stage.
 *   ks[0..nk): the source numbers (indices into M.src) built in this stage, in order;
 *   hk[k]:     the targets of source k in range (already restricted to built targets where its pool is);
 *   reached:   buildings the harvest workers reach; built: buildings counted in this stage.
 *   harvest:   with harvest_model 'sim' (the default), the simulated harvest of this stage: called with the tiles'
 *              stock parameters, returns the mean units collected, build points and gold per harvest. Then `reached`,
 *              bp_per_harvest and the Iron Fortress constant are not used. Without it a 'sim' stage has no harvest.
 * Returns the value (null when V is null) and, when `wantInfo`, the info (with per-tile and per-source detail when
 * `detail`).
 */
export function evaluate(M: Model, ks: ArrayLike<number>, nk: number, hk: Uint32Array[], reached: Uint32Array,
  built: Uint32Array, V: PreparedValues | null, wantInfo = false, detail = false, harvest: HarvestFn | null = null):
  { value: number | null; info: EconInfo | null } {
  const bm = M.b;
  const src = M.src;
  const code = M.srcCode;
  const hph = M.opts.harvests_per_hour;
  const sim = M.opts.harvest_model === "sim";
  const stockParams: StockParam[] | null = sim ? [] : null;
  const hourly = HOURLY.fill(0);
  const burst = BURST.fill(0);
  const perSrc = detail ? new Map<number, number>() : null;
  const perTile: TileDetail[] | null = detail ? [] : null;
  const drained: number[] = [];
  const tileGd = new Map<number, [number, number]>();
  for (const t of M.tiles) {
    if (!bit(built, t)) continue;
    const [res, tts0, cap] = bm[t].tile!;
    let bonus = 0.0;
    let w = 0.0;
    for (let a = 0; a < nk; a++) {
      const k = ks[a];
      if (code[k] !== 2 || !bit(hk[k], t)) continue;
      const [bres, bb, bw] = bm[src[k][0]].boost!;
      if (bres === res && bw > 0 && bb * bw > bonus * w) {
        bonus = bb;
        w = bw;
      }
    }
    const g = regrowPerH(tts0, bonus, w);
    let draw = 0.0;
    let freq = 0.0;
    const takers: [number, number, number][] | null = detail ? [] : null;
    for (let a = 0; a < nk; a++) {
      const k = ks[a];
      if (code[k] > 1 || !bit(hk[k], t)) continue;
      const [hres, s, secs, hw] = bm[src[k][0]].harv!;
      if (hres === res && hw > 0 && secs) {
        const d = (hw * s * 3600.0) / secs;
        const f = (hw * 3600.0) / secs;
        draw += d;
        freq += f;
        if (takers) takers.push([k, d, f]);
      }
    }
    const y = draw < g ? draw : g;
    tileGd.set(t, [g, draw]);
    if (res >= 0) hourly[res] += y;
    // drained: a harvest take is what the harvesters would have taken (F2), not extra
    if (draw >= g) drained.push(t);
    // F1: a tile its harvesters do not drain grows at g - draw from the previous harvest on, at most to cap
    const top = draw < g && hph > 0 ? Math.min(cap as number, (g - draw) / hph) : (cap as number);
    let stock: number;
    const rch = bit(reached, t);
    if (sim) {
      stockParams!.push([t, top, g, draw >= g ? freq : 0.0]);
      stock = 0.0;
    } else if (rch) {
      stock = draw < g ? top : Math.min(cap as number, g / (2.0 * freq));
      if (draw < g && res >= 0) burst[res] += stock;
    } else {
      stock = 0.0;
    }
    if (detail) {
      for (const [k, share] of split(takers!, y)) perSrc!.set(k, (perSrc!.get(k) ?? 0.0) + share);
      perTile!.push({ i: t, res: RES[res], regrow_h: g, draw_h: draw, freq_h: freq, yield_h: y, cap, stock_cap: top, boost: bonus * w,
        reached: !!rch, stock, takers: takers!.map(([k]) => k) });
    }
  }
  let xpH = 0.0;
  let goldH = 0.0;
  let stat = 0.0;
  let bpH = 0.0;
  for (let a = 0; a < nk; a++) {
    const k = ks[a];
    const c = code[k];
    if (c < 3) continue;
    const i = src[k][0];
    const h = hk[k];
    if (c === 3) {
      const [b, w] = bm[i].xp_aura!;
      if (w > 0) {
        let s = 0.0;
        for (let wd = 0; wd < h.length; wd++) {
          let x = h[wd];
          while (x) {
            const lb = x & -x;
            s += M.xp_rate[wd * 32 + 31 - Math.clz32(lb)];
            x ^= lb;
          }
        }
        xpH += w * b * s;
      }
    } else if (c === 5) {
      goldH += bm[i].aura_w! * 60.0 * popcount(h);
    } else if (c === 4) {
      stat += bm[i].aura_w! * popcount(h);
    } else if (!sim) {
      bpH += bm[i].aura_w! * M.fortress_bp * popcountAnd(h, M.bp_mask) * hph;
    }
  }
  hourly[0] += goldH;
  let hv: HarvestResult | null = null;
  if (sim) {
    if (harvest) {
      hv = harvest(stockParams!);
      for (const [r, u] of Object.entries(hv.collected)) burst[RES_IDX[r]] += u;
      const took = hv.took;
      if (took && took.length) {
        for (const t of drained) {
          if (took[t]) burst[bm[t].tile![0]] -= took[t];
        }
      }
      burst[0] += hv.gold;
      bpH += hv.bp * hph;
    }
  } else {
    const bpm = M.bp_mask;
    for (let wd = 0; wd < bpm.length; wd++) {
      let x = reached[wd] & built[wd] & bpm[wd];
      while (x) {
        const lb = x & -x;
        bpH += M.bp[wd * 32 + 31 - Math.clz32(lb)] * hph;
        x ^= lb;
      }
    }
  }
  const siteH = siteFuture(M, ks, nk, hk, built, tileGd, hv, reached);
  let value: number | null = null;
  if (V !== null) {
    let val = 0.0;
    for (let r = 0; r < 5; r++) val += V.res[r] * (hourly[r] + burst[r] * hph);
    val += V.xp * xpH + V.stat * stat + V.bp * bpH;
    for (let r = 0; r < 5; r++) val += V.res[r] * siteH[r];
    value = val;
  }
  if (!wantInfo && !detail) return { value, info: hv ? HV_ONLY(hv) : null };
  const info: EconInfo = {
    hourly: Object.fromEntries(RES.map((r, i) => [r, hourly[i]])),
    burst: Object.fromEntries(RES.map((r, i) => [r, burst[i]])),
    xp_h: xpH, gold_h: goldH, stat, bp_h: bpH, harvest: hv,
    site_h: Object.fromEntries(RES.map((r, i) => [r, siteH[i]])),
  };
  if (detail) {
    info.per_src = perSrc!;
    info.per_tile = perTile!;
  }
  return { value, info };
}

/** A minimal info carrying only the harvest (FastScore needs it for the wheat-touch penalty). */
function HV_ONLY(hv: HarvestResult): EconInfo {
  return { hourly: {}, burst: {}, xp_h: 0, gold_h: 0, stat: 0, bp_h: 0, harvest: hv, site_h: {} };
}

/** Share of a tile's yield y per harvester: proportional to take frequency, capped at each one's draw. */
export function split(takers: [number, number, number][], y: number): Map<number, number> {
  const out = new Map<number, number>();
  let left = takers.slice();
  while (left.length && y > 1e-12) {
    const f = pySum(left.map((t) => t[2]));
    const over = left.filter((t) => (y * t[2]) / f >= t[1]);
    if (!over.length) {
      for (const [k, , fk] of left) out.set(k, (out.get(k) ?? 0.0) + (y * fk) / f);
      return out;
    }
    for (const [k, d] of over) {
      out.set(k, (out.get(k) ?? 0.0) + d);
      y -= d;
    }
    left = left.filter((t) => !over.includes(t));
  }
  return out;
}

/** {resource: hourly + burst x harvests per hour}. */
export function ratesPerHour(info: EconInfo, hph: number): Record<string, number> {
  return Object.fromEntries(RES.map((r) => [r, info.hourly[r] + info.burst[r] * hph]));
}

// ---------------------------------------------------------------- values

/**
 * Resources the next purchases need: the next upgrade of every building that can be upgraded now, plus the build
 * cost of owned blueprints not built yet.
 */
export function shoppingList(gd: GameData, town: Town): { need: Record<string, number>; items: string[] } {
  const need: Record<string, number> = Object.fromEntries(RES.map((r) => [r, 0]));
  const rows = classify(town, gd);
  for (const key of ["afford", "short"] as const) {
    for (const r of rows[key]) for (const [k, v] of Object.entries(r.cost ?? {})) need[k] = (need[k] ?? 0) + v;
  }
  const built = new Set(town.buildings.map((b) => String(b.type)));
  const items = [...rows.afford, ...rows.short].map((r) => r.label);
  for (const bp of town.blueprints) {
    const t = String(bp.type);
    if (truthy(bp.has) && t in gd.buildings && !built.has(t)) {
      for (const [k, v] of Object.entries(gd.buildings[t].build_cost ?? {})) need[k] = (need[k] ?? 0) + v;
      items.push(`build ${gd.buildings[t].name}`);
    }
  }
  return { need, items };
}

export interface ValueRow {
  res: string;
  need: number;
  have: number;
  short: number;
  share: number;
  income_h: number;
  value?: number;
}

export interface ValuesWhy {
  rows: ValueRow[];
  items: string[];
  run_gold_h: number;
  goal: Goal;
  goal_weight: number;
}

/**
 * economy.derive_values: gold-equivalent value per unit of each resource, and the table that explains it.
 * Per-unit value = need_r / income_r (hours of income per unit, weighted by how much of the shopping list the stock
 * in hand does not cover), divided by gold's so that gold = 1. `overrides` replace any value.
 */
export function deriveValues(gd: GameData, town: Town, rates: Record<string, number>, opts?: Partial<EconOpts>,
  overrides?: Values): { V: Values; why: ValuesWhy } {
  const o = optsWith(opts);
  const { need, items } = shoppingList(gd, town);
  const have = town.resources;
  const st = (town.stats ?? {}) as Record<string, number | null | undefined>;
  const battles = st.NumBattlesPlayed || 0;
  const runGoldH = battles ? (town.total_resources_ever.kGold / battles) * o.harvests_per_hour : 0.0;
  const rows: ValueRow[] = [];
  const raw = new Map<string, number | null>();
  for (const r of ["kGold", "kWheat", "kWood", "kStone"]) {
    const inc = (rates[r] ?? 0.0) + (r === "kGold" ? runGoldH : 0.0);
    const short = Math.max((need[r] ?? 0) - (have[r] ?? 0), 0);
    const share = need[r] ? Math.max(short / need[r], o.surplus_floor) : o.surplus_floor;
    raw.set(r, inc > 0 ? share / inc : null);
    rows.push({ res: r, need: need[r] ?? 0, have: have[r] ?? 0, short, share, income_h: inc });
  }
  const g = raw.get("kGold")!;
  const V: Values = { ...DEFAULT_VALUES };
  const known = [...raw.values()].filter((v): v is number => !!v);
  for (const [r, rv] of raw) {
    const v = rv !== null ? rv : known.length ? Math.max(...known) : 1.0; // no income at all: as scarce as the scarcest
    V[r] = g ? v / g : 1.0;
  }
  V.kGem = 0.0;
  const gk = GOALS[o.goal];
  for (const k of gk) V[k] *= o.goal_weight;
  for (const row of rows) row.value = V[row.res];
  for (const [k, v] of Object.entries(overrides ?? {})) V[k] = v;
  return { V, why: { rows, items, run_gold_h: runGoldH, goal: o.goal, goal_weight: gk.length ? o.goal_weight : 1.0 } };
}

/**
 * economy.site_shortfall: build first (opts site_min_bp > 0): [shortfall, sites short] of one stage's simulated
 * harvest. shortfall = sum over the stage's build sites of the share of site_req they miss; sites short = how many miss.
 */
export function siteShortfall(M: Model, built: Uint32Array, hv: { bp_by: number[] } | null | undefined): [number, number] {
  if (!hv) return [0.0, 0];
  let short = 0.0;
  let n = 0;
  M.site_req.forEach((req, i) => {
    if (req && (built[i >>> 5] >>> (i & 31)) & 1) {
      const got = hv.bp_by[i];
      if (got < req) {
        short += (M.site_w[i] * (req - got)) / req;
        n++;
      }
    }
  });
  return [short, n];
}

/** layout.site_penalty: site_penalty x siteShortfall (0 unless site_min_bp > 0). */
export function sitePenalty(M: Model, built: Uint32Array, hv: { bp_by: number[] } | null | undefined): number {
  return M.opts.site_min_bp ? M.opts.site_penalty * siteShortfall(M, built, hv)[0] : 0.0;
}

export interface HarvestCadence {
  /** harvests per hour of play */
  rate: number;
  /** how it was estimated (layout.harvest_cadence's text) */
  source: string;
  /** "history" (the recent pace against an older save), "lifetime" (num_harvests / PlayTime) or "default" */
  from: "history" | "lifetime" | "default";
}

/**
 * layout.harvest_cadence: harvests per hour of play from the save's history. The oldest other save of the same game
 * (fewer or equal harvests, less play time) min_gap_h to window_h hours of play before this one, if at least 2
 * harvests lie between them (the recent pace); else the save's own lifetime average (num_harvests / PlayTime) when it
 * has at least 3 harvests; else DEFAULT_OPTS.harvests_per_hour. `history`: older decoded saves with a label for the
 * text (layout.py reads its save history from disk; the web app has the loaded save only).
 */
export function harvestCadence(town: Town, history: { town: Town; label: string }[] = [], windowH = 6.0, minGapH = 1.0): HarvestCadence {
  const playH = (t: Town) => (Number((t.stats ?? {} as Record<string, unknown>).PlayTime) || 0) / 3600.0;
  const h = playH(town);
  const n = Number(town.num_harvests) || 0;
  let best: [number, number, string] | null = null;
  for (const p of history) {
    const oh = playH(p.town);
    const on = p.town.num_harvests == null ? null : Number(p.town.num_harvests);
    if (on === null || !oh || on > n || !(minGapH <= h - oh && h - oh <= windowH) || n - on < 2) continue;
    if (best === null || oh < best[1]) best = [on, oh, p.label];
  }
  if (best) {
    const [on, oh, p] = best;
    return { rate: (n - on) / (h - oh), from: "history",
      source: `${n - on} harvests in the last ${pyFmtF(h - oh, 1)} h of play (${p}: ${on} harvests at ${pyFmtF(oh, 1)} h; this save: ${n} at ${pyFmtF(h, 1)} h)` };
  }
  if (n >= 3 && h > 0) return { rate: n / h, from: "lifetime", source: `this save's lifetime average: ${n} harvests in ${pyFmtF(h, 1)} h of play` };
  const d = DEFAULT_OPTS.harvests_per_hour;
  return { rate: d, from: "default", source: `default ${d} (the save's history is too short to estimate)` };
}

/** Resource indices (RES) a dead tile can have: wheat, wood, stone (economy.DEAD_RES). */
const DEAD_RES = new Set([RES_IDX.kWheat, RES_IDX.kWood, RES_IDX.kStone]);

/**
 * economy.tile_rule: the resource-tile rule for every wheat field, forest and boulder built in this stage.
 *   range:  when the stage has a harvester of the tile's resource (weight > 0), the tile must be in range of one;
 *   bounce: unless the harvesters in its range drain it (draw >= regrowth), the simulated harvest hv must bounce on it
 *           (wheat: touch it) at least dead_min_bounces times on average; without a simulated harvest, it must border
 *           the harvest area (`reached`); and in at least dead_min_hit of its runs when hv has the hit shares;
 *   bounce path: a tile out of every harvester's range passes when hv bounces it that reliably (dead_min_bounces on
 *           average, dead_min_hit of the runs);
 *   a scaffold harvester (siteHarvesters) counts for the range and the drain once the harvest finishes it within
 *           site_range_harvests harvests.
 * ks / nk / hk: the active sources as evaluate(). Returns [t, range ok, needs a bounce, bounces or null, share] per
 * tile, share = 1 if out of range + the share of dead_min_bounces it misses when it needs a bounce.
 */
export function tileRule(M: Model, ks: ArrayLike<number>, nk: number, hk: Uint32Array[], built: Uint32Array,
  hv: { bounces: number[]; hit?: number[]; bp_by: number[] } | null | undefined, reached: Uint32Array): [number, boolean, boolean, number | null, number][] {
  const thr = M.opts.dead_min_bounces;
  const thrHit = M.opts.dead_min_hit ?? 0.0;
  const bm = M.b;
  const src = M.src;
  const code = M.srcCode;
  const harv: [number, BModel["harv"]][] = [];
  const have = new Set<number>();
  for (let a = 0; a < nk; a++) {
    const k = ks[a];
    if (code[k] > 1) continue;
    const hm = bm[src[k][0]].harv!;
    const [hres, , secs, hw] = hm;
    if (hw > 0 && secs) {
      harv.push([k, hm]);
      have.add(hres);
    }
  }
  const nh = M.opts.site_range_harvests ?? 0;
  if (nh) {
    for (const [k, fw] of siteHarvesters(M, ks, nk, hv, reached)) {
      const hm = bm[src[k][0]].harv_built!;
      if (hm[2] && fw * nh >= 1.0 - 1e-9) {
        harv.push([k, hm]);
        have.add(hm[0]);
      }
    }
  }
  const out: [number, boolean, boolean, number | null, number][] = [];
  for (const t of M.tiles) {
    if (!bit(built, t)) continue;
    const [res, tts0] = bm[t].tile!;
    if (!DEAD_RES.has(res)) continue;
    let bonus = 0.0;
    let w = 0.0;
    for (let a = 0; a < nk; a++) {
      const k = ks[a];
      if (code[k] !== 2 || !bit(hk[k], t)) continue;
      const [bres, bb, bw] = bm[src[k][0]].boost!;
      if (bres === res && bw > 0 && bb * bw > bonus * w) {
        bonus = bb;
        w = bw;
      }
    }
    const g = regrowPerH(tts0, bonus, w);
    let draw = 0.0;
    let inr = false;
    for (const [k, hm] of harv) {
      if (!bit(hk[k], t)) continue;
      const [hres, s, secs, hw] = hm!;
      if (hres === res) {
        inr = true;
        draw += (hw * s * 3600.0) / secs!;
      }
    }
    const rangeOk = inr || !have.has(res);
    const need = draw < g;
    let share = rangeOk ? 0.0 : 1.0;
    let b: number | null = null;
    if (hv) {
      b = hv.bounces[t];
      if (need && b < thr) share += (thr - b) / thr;
      const hit = hv.hit;
      if (need && thrHit && hit !== undefined && hit[t] < thrHit) share += 0.5 + 0.5 * (thrHit - hit[t]) / thrHit;
    } else if (need && !bit(reached, t)) {
      share += 1.0;
    }
    let ok = rangeOk;
    if (!ok && hv && b !== null && b >= thr && (!thrHit || hv.hit === undefined || hv.hit[t] >= thrHit)) {
      ok = true; // in the bounce path: bounced reliably (3 Dec)
      share -= 1.0;
    }
    out.push([t, ok, need, b, share]);
  }
  return out;
}

/** economy.dead_tiles: the tiles that break tileRule, [tile index, share]. */
export function deadTiles(M: Model, ks: ArrayLike<number>, nk: number, hk: Uint32Array[], built: Uint32Array,
  hv: { bounces: number[]; hit?: number[]; bp_by: number[] } | null | undefined, reached: Uint32Array): [number, number][] {
  const out: [number, number][] = [];
  for (const [t, , , , sh] of tileRule(M, ks, nk, hk, built, hv, reached)) if (sh > 0) out.push([t, sh]);
  return out;
}

/** economy.dead_penalty: dead_penalty x the summed shares of deadTiles (0 when dead_penalty is 0). */
export function deadPenalty(M: Model, ks: ArrayLike<number>, nk: number, hk: Uint32Array[], built: Uint32Array,
  hv: { bounces: number[]; hit?: number[]; bp_by: number[] } | null | undefined, reached: Uint32Array): number {
  const w = M.opts.dead_penalty;
  if (!w) return 0.0;
  let s = 0.0;
  for (const [, share] of deadTiles(M, ks, nk, hk, built, hv, reached)) s += share;
  return w * s;
}
