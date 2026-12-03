/**
 * Layout scoring of tools/layout.py: `sources`, `relations` (metric table, reach lists, economy), `total_score`,
 * `values` and `build_start`, over a `ScoreCtx` that replaces layout.py's module globals (SAVE, CONF, the caches).
 *
 * Score: the town's value in gold equivalents per hour from src/economy.ts (resources per hour from the steady-state
 * production model x per-resource values derived from the save, XP/h of active XP auras, build points on exposed
 * scaffolds), plus small structural terms (W) and MOVE_COST per moved building, plus STAGE2_WEIGHT x the same value
 * with planned buildings built. House abilities count only while their resident is at the level that turns them on.
 */
import type { GameData, Launch, Plan, Town } from "../types.js";
import { bit, bitsOf, nwords, setBit } from "./bits.js";
import { DEFAULT_LAUNCH, TILE } from "./decode.js";
import {
  type EconInfo, type EconOpts, type Model, type SrcKind, type Values, type ValuesWhy, buildModel, deriveValues,
  evaluate, needsBp, prepareValues, ratesPerHour, RES, RES_NAME,
  deadPenalty, deadTiles, sitePenalty, siteShortfall,
} from "./economy.js";
import {
  type Bld, bounces, cellsOf, exposed, firstHit, footprint, inRange, occupancy, ownedTiles, placeFree, playfield, roles,
  tkey, townFromSave, tx,
} from "./geometry.js";
import type { Ensemble } from "./harvest.js";
import { pyRoundTo, pySum, truthy } from "./py.js";
import { type AimMode, harvestFn, simMode, wheatPenalty, wheatUntouched, withAim } from "./sim.js";

/** Structural terms, gold equivalents per hour. */
export const W = {
  has_entry: 5.0, // the harvest area touches the launch edge (without it there is no harvest at all)
  launch_reach: 2.0, // some launch x on an open column, at the save's aim, hits the launch-lane house first
  launch_first: 1.5, // ... at the save's own launch x (both only while that house's ability is active)
  launch_row0: 0.5,
  wall_exposed: 0.2, // bouncing resource tile with a side on the harvest area
  empty_in_field: -0.05, // empty tile inside the harvest area (workers wander)
} as const;
export const MOVE_COST = 0.2; // per building moved (gold equivalents per hour a move must earn)
export const STAGE2_WEIGHT = 0.5; // the same value counted again with planned buildings built

/** The save and the scoring configuration (layout.py's SAVE, CONF and caches). */
export interface ScoreCtx {
  gd: GameData;
  town: Town;
  launch: Launch;
  /** The save's own last launch (layout.launch_params()): values are derived at it, whatever launch is scored. */
  saveLaunch: Launch;
  /** economy.DEFAULT_OPTS overrides (lookahead_levels, harvests_per_hour, ...). */
  opts: Partial<EconOpts>;
  /** Value overrides (--value). */
  values: Values;
  cache: Map<string, unknown>;
  /** Which aim the score assumes (layout.py --aim): human (+-6 degrees, +-half a tile) or scripted (the helper). */
  aim: AimMode;
  /** Human aim spread overrides (--aim-deg, --aim-x-tiles x 1.125, --aim-dist); null: the mode's default. */
  aimDeg?: number | null;
  aimX?: number | null;
  aimDist?: "uniform" | "normal" | null;
  /** Who works a planned Gold Mine: building id -> char type (--staff, or assign_staff). */
  staff: Record<number, string>;
  /** --wheat-touch: gold equivalents per hour off per wheat field no simulated harvest touches. */
  wheatTouch: number;
  /** Simulated harvest ensembles (layout._HCACHE). */
  hcache: Map<string, Ensemble>;
  /** Reuse simulated runs run by run in FastScore (default true; layout.py --no-reuse). */
  reuse?: boolean;
  /** Screen search trials on a few runs first (default true where the score has >= 6 runs; --no-screen). */
  screen?: boolean;
  /** layout.checking(): every score is the independent check's (this many simulated harvests, seed CHECK_SEED, launches
   *  not stratified); unset: the score's own runs. */
  checkRuns?: number;
  /** Screen pixels per tile in the harvest view (the aim report's cursor error; layout.PX_PER_TILE). */
  pxPerTile?: number;
}

export interface CtxOpts {
  launch?: Launch;
  saveLaunch?: Launch;
  lookaheadLevels?: number;
  harvestsPerHour?: number;
  /** economy.GOALS: what the player is saving for (layout.py --goal) and its value multiplier (--goal-weight). */
  goal?: EconOpts["goal"];
  goalWeight?: number;
  /** Build first (layout.py --site-min-bp): build points each build site should get per harvest (0: off). */
  siteMinBp?: number;
  values?: Values;
  econ?: Partial<EconOpts>;
  harvestModel?: "sim" | "reach";
  harvestRuns?: number;
  aim?: AimMode;
  aimDeg?: number | null;
  aimXTiles?: number | null;
  aimDist?: "uniform" | "normal" | null;
  staff?: Record<number, string>;
  wheatTouch?: number;
}

export function makeCtx(gd: GameData, town: Town, o: CtxOpts = {}): ScoreCtx {
  const opts: Partial<EconOpts> = { ...(o.econ ?? {}) };
  if (o.lookaheadLevels !== undefined) opts.lookahead_levels = o.lookaheadLevels;
  if (o.harvestsPerHour !== undefined) opts.harvests_per_hour = o.harvestsPerHour;
  if (o.goal !== undefined) opts.goal = o.goal;
  if (o.goalWeight !== undefined) opts.goal_weight = o.goalWeight;
  if (o.siteMinBp !== undefined) opts.site_min_bp = o.siteMinBp;
  if (o.harvestModel !== undefined) opts.harvest_model = o.harvestModel;
  if (o.harvestRuns) opts.harvest_runs = o.harvestRuns;
  return {
    gd, town, launch: o.launch ?? o.saveLaunch ?? town.last_harvest ?? DEFAULT_LAUNCH,
    saveLaunch: o.saveLaunch ?? town.last_harvest ?? o.launch ?? DEFAULT_LAUNCH, opts, values: { ...(o.values ?? {}) }, cache: new Map(),
    aim: o.aim ?? "human", aimDeg: o.aimDeg ?? null, aimX: o.aimXTiles != null ? o.aimXTiles * TILE : null,
    aimDist: o.aimDist ?? null, staff: { ...(o.staff ?? {}) }, wheatTouch: o.wheatTouch ?? 0.0, hcache: new Map(),
  };
}

export interface Src {
  i: number;
  kind: SrcKind;
  /** Candidate targets (building indices). */
  cand: Uint32Array;
  /** Restrict hits to buildings built in the stage. */
  filt: boolean;
}

/** layout.sources: every source of an in-range relation, in index order. */
export function sources(gd: GameData, L: Bld[]): Src[] {
  const ro = L.map((b) => roles(gd, b.type));
  const n = L.length;
  const NW = nwords(n);
  const mk = (pred: (j: number) => boolean): Uint32Array => {
    const m = new Uint32Array(NW);
    for (let j = 0; j < n; j++) if (pred(j)) setBit(m, j);
    return m;
  };
  const resOf = (j: number) => ro[j].resource ?? null; // Python ro[j].get("resource"): None when absent
  const out: Src[] = [];
  ro.forEach((r, i) => {
    if (r.harvest) {
      const [res, kind] = r.harvest;
      out.push({ i, kind: kind === "workstation" ? "ws" : "house", cand: mk((j) => resOf(j) === res), filt: true });
    }
    if ("regrow" in r) {
      const rg = r.regrow ?? null;
      out.push({ i, kind: "regrow", cand: mk((j) => resOf(j) === rg), filt: true });
    }
    if (r.aura) {
      let cand: Uint32Array;
      let filt: boolean;
      if (r.aura === "house") {
        cand = mk((j) => ro[j].cat === "kHousing" && j !== i);
        filt = false;
      } else if (r.aura === "stat") {
        cand = mk((j) => ro[j].stat);
        filt = false;
      } else if (r.aura === "any") {
        cand = mk((j) => j !== i && !("resource" in ro[j]));
        filt = true;
      } else {
        cand = mk((j) => needsBp(L[j]));
        filt = true;
      }
      out.push({ i, kind: `aura_${r.aura}` as SrcKind, cand, filt });
    }
  });
  return out;
}

/** economy.build_model for layout L, cached on the buildings' identity, type, level, state and planned flag. */
export function model(ctx: ScoreCtx, L: Bld[], src?: Src[]): Model {
  const key = "m:" + L.map((b) => `${b.id},${b.type},${b.lvl},${b.state},${b.planned ? 1 : 0}`).join(";");
  let M = ctx.cache.get(key) as Model | undefined;
  if (!M) {
    const s = src ?? sources(ctx.gd, L);
    M = buildModel(ctx.gd, L, ctx.town, ctx.opts, (t) => roles(ctx.gd, t), s.map((x) => [x.i, x.kind]));
    if (ctx.cache.size > 64) ctx.cache.clear();
    ctx.cache.set(key, M);
  }
  return M;
}

/** Weight of the launch-lane ability: the best launch-lane house built in this stage (0 when none is active). */
export function laneWeight(ctx: ScoreCtx, L: Bld[], built: Uint32Array): number {
  let w = 0.0;
  const M = model(ctx, L);
  L.forEach((b, i) => {
    if (bit(built, i) && roles(ctx.gd, b.type).launch) w = Math.max(w, M.b[i].launch_w ?? 0.0);
  });
  return w;
}

/**
 * Structural terms of the reach proxy (harvest model 'reach'). With the simulated harvest (sim = true, the default)
 * they are 0: the simulation already counts what the workers reach, the launch lane and the field's shape.
 */
export function structureValue(entry: number, reach: number, first: number, row0: number, walls: number, empty: number,
  laneW: number, sim = false): number {
  if (sim) return 0.0;
  return W.has_entry * entry + laneW * (W.launch_reach * reach + W.launch_first * first + W.launch_row0 * row0)
    + W.wall_exposed * walls + W.empty_in_field * empty;
}

/** layout.values(): values derived from the save's own town (economy.derive_values) with overrides; cached. */
export function values(ctx: ScoreCtx): { V: Values; why: ValuesWhy } {
  let v = ctx.cache.get("v") as { V: Values; why: ValuesWhy } | undefined;
  if (!v) {
    const base = townFromSave(ctx.town);
    // one value scale for both aim modes: always derived under the default human aim
    const r = withAim(ctx, "human", () => relations(ctx, base, ownedTiles(ctx.town), false, null, ctx.saveLaunch), { aimDeg: null, aimX: null, aimDist: null });
    const rates = ratesPerHour(r.economy, r.model.opts.harvests_per_hour);
    v = deriveValues(ctx.gd, ctx.town, rates, r.model.opts, ctx.values);
    ctx.cache.set("v", v);
  }
  return v;
}

export interface Rel {
  /** Source building id -> ids it reaches, in layout.py's order. */
  reach: Map<number, number[]>;
  metrics: Record<string, unknown>;
  economy: EconInfo;
  model: Model;
  /** relations()'s per-source hit sets for the active sources (source number, hit set). */
  active: [number, Uint32Array][];
  /** The simulated harvest of this stage (means over harvest_runs launches), when the harvest model is 'sim'. */
  harvest?: Ensemble;
}

/**
 * layout.relations: everything the score and the overlays need about one stage of a layout. V: values to score with
 * (undefined: the derived ones; null: rates only, no value). launch: the launch to simulate (default the context's).
 * noHarvest: skip the simulated harvest (only the per-tile economy is wanted, as harvest_sim.stock_model).
 */
export function relations(ctx: ScoreCtx, layout: Bld[], tiles: Set<number>, buildAll = false, V?: Values | null,
  launch: Launch = ctx.launch, noHarvest = false): Rel {
  const gd = ctx.gd;
  const n = layout.length;
  const NW = nwords(n);
  const isBuilt = (b: Bld) => buildAll || !b.planned;
  const built = layout.filter(isBuilt);
  const bmask = new Uint32Array(NW);
  layout.forEach((b, i) => { if (isBuilt(b)) setBit(bmask, i); });
  const occ = occupancy(gd, layout, buildAll);
  const resTiles = built.filter((b) => "resource" in roles(gd, b.type));
  const houses = layout.filter((b) => roles(gd, b.type).cat === "kHousing");
  const reach = new Map<number, number[]>();
  const wsCov = new Set<number>();
  const houseCov = new Set<number>();
  const regrowCov = new Set<number>();
  const m: Record<string, unknown> = { aura_house: 0, aura_stat: 0, aura_any: 0, aura_scaffold: 0 };
  const src = sources(gd, layout);
  const M = model(ctx, layout, src);
  const active: [number, Uint32Array][] = [];
  src.forEach(({ i, kind, cand, filt }, k) => {
    if (!bit(bmask, i)) return;
    const s = layout[i];
    const h = new Uint32Array(NW);
    for (let j = 0; j < n; j++) if (bit(cand, j) && inRange(gd, s, layout[j])) setBit(h, j);
    if (filt) for (let w = 0; w < NW; w++) h[w] &= bmask[w];
    active.push([k, h]);
    const hit = bitsOf(h).map((j) => layout[j].id);
    let seen = reach.get(s.id);
    if (!seen) reach.set(s.id, (seen = []));
    for (const x of hit) if (!seen.includes(x)) seen.push(x);
    if (kind === "ws" || kind === "house") for (const x of hit) (kind === "ws" ? wsCov : houseCov).add(x);
    else if (kind === "regrow") for (const x of hit) regrowCov.add(x);
    else m[kind] = Math.max(m[kind] as number, hit.length);
  });
  const harvested = new Set([...wsCov, ...houseCov]);
  m.ws_cover = wsCov.size;
  m.house_cover = houseCov.size;
  m.house_extra = [...houseCov].filter((x) => !wsCov.has(x)).length;
  m.regrow_cover = [...regrowCov].filter((x) => harvested.has(x)).length;
  const { field, entry } = playfield(gd, occ, tiles);
  m.has_entry = entry.size ? 1 : 0;
  const entryCols = [...entry].map(tx).sort((a, b) => a - b);
  m.entry_cols = entryCols;
  const lane = layout.filter((b) => roles(gd, b.type).launch && isBuilt(b));
  const lx = launch.x;
  const aim = launch.aim;
  const fh = firstHit(gd, occ, tiles, lx, aim).hit;
  m.first_hit = fh === null || fh === "edge" ? fh : `${gd.buildings[fh.type].name}#${fh.id}`;
  m.launch_first = fh !== null && fh !== "edge" && lane.includes(fh) ? 1 : 0;
  m.launch_x = null;
  if (lane.length) {
    const xs: number[] = [];
    for (const c of entryCols) {
      for (const f of [-0.3, 0.0, 0.3]) {
        const x = pyRoundTo((c + f) * TILE, 3);
        if (!xs.includes(x)) xs.push(x);
      }
    }
    xs.sort((a, b) => Math.abs(a - lx) - Math.abs(b - lx));
    for (const x of xs) {
      const h = firstHit(gd, occ, tiles, x, aim).hit;
      if (h !== null && h !== "edge" && lane.includes(h)) {
        m.launch_x = x;
        break;
      }
    }
  }
  m.launch_reach = m.launch_x !== null ? 1 : 0;
  m.launch_row0 = lane.some((b) => cellsOf(gd, b).some((c) => c[1] === 0)) ? 1 : 0;
  const walls = resTiles.filter((b) => bounces(gd, b.type));
  const scaff = built.filter((b) => needsBp(b));
  m.wall_exposed = walls.filter((b) => exposed(gd, b, field)).length;
  m.n_walls = walls.length;
  m.scaffold_exposed = scaff.filter((b) => exposed(gd, b, field)).length;
  m.n_scaffolds = scaff.length;
  let emptyIn = 0;
  for (const c of field) if (!occ.has(c)) emptyIn++;
  m.empty_in_field = emptyIn;
  m.field_cells = field.size;
  m.empty_total = tiles.size - occ.size;
  const resOf = (b: Bld) => roles(gd, b.type).resource as string;
  const rs = [...new Set(resTiles.map(resOf))].sort();
  m.n_res = Object.fromEntries(rs.map((r) => [r, resTiles.filter((t) => resOf(t) === r).length]));
  m.ws_cover_by_res = Object.fromEntries(rs.map((r) => [r, resTiles.filter((t) => wsCov.has(t.id) && resOf(t) === r).length]));
  m.n_houses = houses.some((h) => roles(gd, h.type).aura === "house") ? houses.length - 1 : 0;
  const reached = new Uint32Array(NW);
  layout.forEach((b, i) => {
    if (!bit(bmask, i)) return;
    for (const [cx, cy] of cellsOf(gd, b)) {
      if (field.has(tkey(cx, cy)) || field.has(tkey(cx + 1, cy)) || field.has(tkey(cx - 1, cy))
        || field.has(tkey(cx, cy + 1)) || field.has(tkey(cx, cy - 1))) {
        setBit(reached, i);
        break;
      }
    }
  });
  const laneW = laneWeight(ctx, layout, bmask);
  const Vv = V === undefined ? values(ctx).V : V;
  const ks = active.map(([k]) => k);
  const hk: Uint32Array[] = [];
  for (const [k, h] of active) hk[k] = h;
  const { value: val, info } = evaluate(M, ks, ks.length, hk, reached, bmask, Vv ? prepareValues(Vv) : null, true, true,
    noHarvest ? null : harvestFn(ctx, layout, tiles, bmask, launch));
  const hv = (info!.harvest as Ensemble | null) ?? null;
  if (hv) {
    m.wheat_untouched = wheatUntouched(layout, bmask, hv);
    const h: Record<string, number> = {};
    for (const r of Object.keys(hv.collected).sort()) h[RES_NAME[r] ?? r] = pyRoundTo(hv.collected[r], 2);
    h.gold = pyRoundTo(hv.gold, 2);
    h.build_pts = pyRoundTo(hv.bp, 2);
    m.harvest = h;
    m.launch_used = [pyRoundTo(launch.x, 3), [pyRoundTo(launch.aim[0], 4), pyRoundTo(launch.aim[1], 4)]];
  }
  const hph = M.opts.harvests_per_hour;
  const rates = ratesPerHour(info!, hph);
  for (const [r, key] of [["kWheat", "wheat_h"], ["kWood", "wood_h"], ["kStone", "stone_h"], ["kGold", "gold_h"]]) {
    m[key] = pyRoundTo(rates[r], 2);
  }
  m.xp_h = pyRoundTo(info!.xp_h, 2);
  m.bp_h = pyRoundTo(info!.bp_h, 2);
  const sf: Record<string, number> = {};
  for (const r of RES) if (info!.site_h[r]) sf[RES_NAME[r] ?? r] = pyRoundTo(info!.site_h[r], 2);
  m.site_future_h = sf;
  m.lane_weight = laneW;
  if (val !== null && Vv) {
    const sv = structureValue(m.has_entry as number, m.launch_reach as number, m.launch_first as number,
      m.launch_row0 as number, m.wall_exposed as number, m.empty_in_field as number, laneW, simMode(ctx));
    const prod = pySum(RES.map((r) => (Vv[r] ?? 0.0) * rates[r]));
    m.v_production = pyRoundTo(prod, 3);
    m.v_xp = pyRoundTo(Vv.xp * info!.xp_h, 3);
    m.v_bp = pyRoundTo(Vv.bp * info!.bp_h + Vv.stat * info!.stat, 3);
    m.v_site_future = pyRoundTo(pySum(RES.map((r) => (Vv[r] ?? 0.0) * info!.site_h[r])), 3);
    m.v_structure = pyRoundTo(sv, 3);
    let pen = wheatPenalty(ctx, layout, bmask, hv);
    m.v_wheat_penalty = pyRoundTo(-pen, 3);
    if (M.opts.site_min_bp) {
      const sp = sitePenalty(M, bmask, hv);
      m.sites_short = siteShortfall(M, bmask, hv)[1];
      m.v_site_penalty = pyRoundTo(-sp, 3);
      pen += sp;
    }
    if (M.opts.dead_penalty) {
      const dead = deadTiles(M, ks, ks.length, hk, bmask, hv, reached);
      const dp = deadPenalty(M, ks, ks.length, hk, bmask, hv, reached);
      m.dead_tiles = dead.length;
      m.dead = dead.map(([t]) => layout[t].id);
      m.v_dead_penalty = pyRoundTo(-dp, 3);
      pen += dp;
    }
    m.value = val + sv - pen;
  }
  const out: Rel = { reach, metrics: m, economy: info!, model: M, active };
  if (hv) out.harvest = hv;
  return out;
}

export function rawScore(m: Record<string, unknown>): number {
  return m.value as number;
}

/** Buildings (not planned) whose cells differ from the base's. */
export function moved(gd: GameData, layout: Bld[], base: Bld[]): Bld[] {
  const bp = new Map(base.map((b) => [b.id, cellKey(gd, b)]));
  return layout.filter((b) => !b.planned && bp.has(b.id) && bp.get(b.id) !== cellKey(gd, b));
}

/** The building's cell set as a canonical string (sorted tile keys). */
export function cellKey(gd: GameData, b: Bld): string {
  return cellsOf(gd, b).map(([x, y]) => tkey(x, y)).sort((p, q) => p - q).join(",");
}

/** layout.total_score: (score, stage-1 relations, stage-2 relations or null). */
export function totalScore(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, base: Bld[], launch: Launch = ctx.launch):
  { s: number; r1: Rel; r2: Rel | null } {
  const r1 = relations(ctx, L, tiles, false, undefined, launch);
  let s = rawScore(r1.metrics) - MOVE_COST * moved(ctx.gd, L, base).length;
  let r2: Rel | null = null;
  if (L.some((b) => b.planned)) {
    r2 = relations(ctx, L, tiles, true, undefined, launch);
    s += STAGE2_WEIGHT * rawScore(r2.metrics);
  }
  return { s, r1, r2 };
}

export interface StartOpts {
  scaffold?: number[];
  startFrom?: Plan;
  extraChunks?: [number, number][];
  noReserve?: boolean;
  planned?: string[];
}

/**
 * layout.build_start: (base town, start layout = base + planned buildings (placed first, ids 2000 + k) + reserved house
 * blueprints (ids from 1000), tiles, planned types that found no room yet ("late"), notes).
 */
export function buildStart(ctx: ScoreCtx, o: StartOpts = {}): { base: Bld[]; start: Bld[]; tiles: Set<number>; plan: string[]; notes: string[] } {
  const gd = ctx.gd;
  const base = townFromSave(ctx.town, o.scaffold ?? []);
  if (o.startFrom) {
    const fin = new Map(o.startFrom.final.filter((f) => !f.planned).map((f) => [f.id, f]));
    for (const b of base) {
      const f = fin.get(b.id);
      if (f) [b.x, b.y, b.rot] = f.pos;
    }
  }
  const tiles = ownedTiles(ctx.town, o.extraChunks ?? []);
  const L = base.map((b) => ({ ...b }));
  const notes: string[] = [];
  const plan = (o.planned ?? []).filter((t) => t);
  for (const t of plan) if (!(t in gd.buildings)) throw new Error(`unknown building type ${t}`);
  const late: string[] = [];
  plan.forEach((t, k) => { // planned buildings first: they are what the run is for
    const b = placeFree(gd, L, tiles, t, 2000 + k);
    if (b === null) late.push(t);
    else L.push(b);
  });
  let nid = 1000;
  if (!o.noReserve) {
    const builtTypes = new Set(base.map((b) => b.type));
    for (const bp of ctx.town.blueprints) {
      const t = String(bp.type);
      if (truthy(bp.has) && t in gd.buildings && !builtTypes.has(t) && gd.buildings[t].cat === "kHousing"
        && footprint(gd, t, 0).cells.length) {
        const b = placeFree(gd, L, tiles, t, nid);
        nid++;
        if (b === null) notes.push(`note: no free room to reserve ${gd.buildings[t].name}`);
        else L.push(b);
      }
    }
  }
  return { base, start: L, tiles, plan: late, notes };
}

/** summary_md's labels for the metric table (layout.py LABELS). */
export const LABELS: [string, string][] = [
  ["wheat_h", "Wheat per hour (idle harvesters + harvests, tools/economy.py)"],
  ["wood_h", "Wood per hour"],
  ["stone_h", "Stone per hour"],
  ["gold_h", "Gold per hour from the town"],
  ["xp_h", "Bonus XP per hour from active XP auras"],
  ["bp_h", "Build points per hour on scaffolds the workers reach"],
  ["harvest", "Per simulated harvest (tools/harvest_sim.py): units collected, gold, build points"],
  ["launch_used", "Launch used: x (world), aim"],
  ["ws_cover", "Resource tiles reached by a workstation (Farm, Lumberyard, ...)"],
  ["ws_cover_by_res", "... by resource"],
  ["aura_house", "Houses in range of the house-XP aura (Veteran's Hut)"],
  ["n_houses", "... out of (other houses, incl. reserved)"],
  ["regrow_cover", "Harvested tiles under a regrowth booster (Villa)"],
  ["house_cover", "Tiles reached by harvesting houses (Cozy Home, Single Family Home)"],
  ["house_extra", "... of which no workstation reaches (extra yield)"],
  ["first_hit", "First building hit at the save's launch x and aim"],
  ["launch_x", "Launch x (world) closest to the save's that hits the launch-lane house first"],
  ["scaffold_exposed", "Scaffolds with a side on the harvest area"],
  ["n_scaffolds", "... out of"],
  ["wall_exposed", "Bouncing resource tiles with a side on the harvest area"],
  ["n_walls", "... out of"],
  ["empty_in_field", "Empty tiles inside the harvest area"],
  ["dead_tiles", "Resource tiles breaking the rule (out of their harvester's range, or not drained and bounced below the threshold)"],
  ["field_cells", "Harvest-area cells (wheat + empty, reachable from row 0)"],
];


/** What the search's repair move watches (layout.repair_pairs, layout.bounce_tiles, economy dead_min_hit). */
export interface RepairInfo {
  /** [tile, its harvesters (ascending)] for every wheat field, forest and boulder built whose resource has a harvester. */
  pairs: [number, number[]][];
  /** Tiles built whose resource has no harvester (only the harvest's bounces take from them); empty without a simulated harvest. */
  btiles: number[];
  /** Share of the simulated harvests each of those must be hit in. */
  thrHit: number;
}

const REPAIR_RES = new Set(["kWheat", "kWood", "kStone"]);

/** layout.repair_pairs and layout.bounce_tiles for L (planned buildings excluded). */
export function repairInfo(ctx: ScoreCtx, L: Bld[]): RepairInfo {
  const M = model(ctx, L);
  const bm = M.b;
  const harv = new Map<number, number[]>();
  L.forEach((b, i) => {
    const h = bm[i].harv;
    if (!b.planned && roles(ctx.gd, b.type).harvest && h && h[2] && (h[3] > 0 || bm[i].harv_built)) {
      let a = harv.get(h[0]);
      if (!a) harv.set(h[0], (a = []));
      a.push(i);
    }
  });
  const pairs: [number, number[]][] = [];
  const btiles: number[] = [];
  const sim = simMode(ctx);
  L.forEach((b, t) => {
    const r = roles(ctx.gd, b.type).resource;
    if (b.planned || !r || !REPAIR_RES.has(r)) return;
    const hs = harv.get(RES.indexOf(r as (typeof RES)[number]));
    if (hs) pairs.push([t, hs]);
    else if (sim) btiles.push(t);
  });
  return { pairs, btiles, thrHit: M.opts.dead_min_hit };
}
