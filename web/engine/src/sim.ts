/**
 * The simulated-harvest layer of tools/layout.py (2 Dec): `harvest_fn` (economy.evaluate's harvest callback, cached),
 * aim modes (`aim_spec_of`, `aim_set`, `aim_as`), `stage_crew`, `wheat_untouched` / `wheat_penalty`, the search's
 * launch moves (`launch_range`, `full_launch`, `launch_move`), Gold Mine staffing (`pick_staff`, `assign_staff`),
 * `best_launch` (--launch-only), `harvest_check` (the independent 64-run look), `harvest_value`, `aim_sensitivity`,
 * `aim_landmark`, `aim_report`, `launch_exact` and `launch_info`. Every angle goes through src/fdlibm.ts.
 */
import type { Launch, Town } from "../types.js";
import { bit } from "./bits.js";
import { type HarvestFn, type StockParam, optsWith } from "./economy.js";
import { atan2, cos, degrees, radians, sin } from "./fdlibm.js";
import { type Bld, cellsOf, tkey, tx, ty } from "./geometry.js";
import {
  type AimSpec, type Ensemble, type LaunchXY, BOTTOM, Field, aimLaunches, aimSpec, aliveOf, crewFromSave, ensembleStock,
  firstHits, pack, PyRandom, raycastPack, run, sampleStock, townBonuses, TILE,
} from "./harvest.js";
import { pyFmtF, pyFmtG, pyHypot, pyRoundTo, pySum } from "./py.js";
import type { Rng } from "./rng.js";
import { type ScoreCtx, relations, totalScore, values } from "./score.js";

export type AimMode = "human" | "scripted";

/** Is the harvest simulated (harvest_model 'sim', the default)? */
export function simMode(ctx: ScoreCtx): boolean {
  return optsWith(ctx.opts).harvest_model === "sim";
}

/** layout.aim_spec_of: the aim spread of a mode; aimDeg / aimX / aimDist change 'human'. */
export function aimSpecOf(ctx: ScoreCtx, mode?: AimMode): AimSpec {
  const m = mode ?? ctx.aim;
  const sp = aimSpec(m);
  if (m === "human") {
    if (ctx.aimDeg != null) sp.deg = ctx.aimDeg;
    if (ctx.aimX != null) sp.x = ctx.aimX;
    if (ctx.aimDist != null) sp.dist = ctx.aimDist;
  }
  return sp;
}

/** layout.aim_set: the launches one evaluation simulates. */
export function aimSet(ctx: ScoreCtx, launch: Launch, runs: number, mode?: AimMode, seed = 0, stratified = true): LaunchXY[] {
  return aimLaunches([launch.x, launch.aim], runs, aimSpecOf(ctx, mode), seed, stratified);
}

/** layout.score_runs: simulated harvests per evaluation: harvest_runs in human aim, scripted_runs (8) in scripted aim
 * (the helper's measured error, +-0.3 degrees, +-0.03 tile). */
/** layout.CHECK_RUNS / CHECK_SEED: the independent check (harvest_check, check_score, buy next's gains). */
export const CHECK_RUNS = 64;
export const CHECK_SEED = 7;

export function scoreRuns(ctx: ScoreCtx): number {
  if (ctx.checkRuns) return ctx.checkRuns;
  const o = optsWith(ctx.opts);
  return ctx.aim === "scripted" ? o.scripted_runs : o.harvest_runs;
}

/** layout.score_launches: aimSet(launch, runs), stratified over the aim mode's spread. */
export function scoreLaunches(ctx: ScoreCtx, launch: Launch, runs?: number): LaunchXY[] {
  if (ctx.checkRuns) return aimSet(ctx, launch, runs ?? scoreRuns(ctx), undefined, CHECK_SEED, false);
  return aimSet(ctx, launch, runs ?? scoreRuns(ctx));
}

/** layout.aim_as: run fn scoring in that aim mode (spec overrides as given; null clears one). */
export function withAim<T>(ctx: ScoreCtx, mode: AimMode, fn: () => T, spec?: { aimDeg?: number | null; aimX?: number | null;
  aimDist?: "uniform" | "normal" | null }): T {
  const saved = { aim: ctx.aim, aimDeg: ctx.aimDeg, aimX: ctx.aimX, aimDist: ctx.aimDist };
  ctx.aim = mode;
  if (spec) {
    if ("aimDeg" in spec) ctx.aimDeg = spec.aimDeg;
    if ("aimX" in spec) ctx.aimX = spec.aimX;
    if ("aimDist" in spec) ctx.aimDist = spec.aimDist;
  }
  try {
    return fn();
  } finally {
    Object.assign(ctx, saved);
  }
}

const stageOf = (L: Bld[], bmask: Uint32Array): boolean[] => L.map((_, i) => !!bit(bmask, i));

/** layout.stage_crew: the save's (or the launch's) worker order minus the characters staffing a Gold Mine of the stage. */
export function stageCrew(ctx: ScoreCtx, L: Bld[], bmask: Uint32Array, launch: Launch) {
  const excl = new Set<string>();
  for (const [bid, c] of Object.entries(ctx.staff)) {
    if (L.some((b, i) => b.id === Number(bid) && bit(bmask, i))) excl.add(c);
  }
  return crewFromSave(ctx.town, excl, launch.order && launch.order.length ? launch.order : null);
}

/** layout.harvest_fn: economy.evaluate's harvest callback for the stage bmask of L (null in 'reach' mode). */
export function harvestFn(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, bmask: Uint32Array, launch: Launch): HarvestFn | null {
  if (!simMode(ctx)) return null;
  return (stockParams: StockParam[]) => {
    const runs = scoreRuns(ctx);
    const spec = aimSpecOf(ctx);
    const parts: string[] = [];
    L.forEach((b, i) => { if (bit(bmask, i)) parts.push(`${b.id},${b.type},${b.x},${b.y},${b.rot},${b.lvl},${b.state}`); });
    const key = `${spec.deg}|${spec.x}|${spec.dist}|${parts.join(";")}|${launch.x}|${launch.aim[0]}|${launch.aim[1]}|`
      + `${(launch.order ?? []).join(",")}|${stockParams.map((p) => p.join(",")).join(";")}|${runs}|${JSON.stringify(ctx.staff)}|${ctx.checkRuns ? 1 : 0}`;
    let r = ctx.hcache.get(key);
    if (!r) {
      const stage = stageOf(L, bmask);
      const field = new Field(ctx.gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
      const crew = stageCrew(ctx, L, bmask, launch);
      const [ce, sm] = townBonuses(ctx.gd, L, stage);
      r = ensembleStock(field, crew, [launch.x, launch.aim], stockParams, runs, ctx.checkRuns ? CHECK_SEED : 0, ce, sm, scoreLaunches(ctx, launch, runs));
      if (ctx.hcache.size > 5000) ctx.hcache.clear();
      ctx.hcache.set(key, r);
    }
    return r;
  };
}

/** Wheat fields built in the stage that none of the simulated harvests touched. */
export function wheatUntouched(L: Bld[], bmask: Uint32Array, hv: Ensemble | { bounces: number[] } | null): number {
  if (!hv) return 0;
  let n = 0;
  L.forEach((b, i) => { if (bit(bmask, i) && b.type === "kWheatField" && hv.bounces[i] === 0) n++; });
  return n;
}

/** --wheat-touch W: W gold equivalents per hour off for each wheat field the harvest never touches. */
export function wheatPenalty(ctx: ScoreCtx, L: Bld[], bmask: Uint32Array, hv: { bounces: number[] } | null): number {
  const w = ctx.wheatTouch || 0.0;
  return w ? w * wheatUntouched(L, bmask, hv) : 0.0;
}

// ---------------------------------------------------------------- launch moves (the search)

/** Share of search trials that move the launch (x, angle) or swap two workers in the order. */
export const P_LAUNCH = 0.08;

/** Launch x range (world units) over the bottom row's columns. */
export function launchRange(tiles: Set<number>): [number, number] {
  let y0 = Infinity;
  for (const k of tiles) y0 = Math.min(y0, ty(k));
  const cols = [...tiles].filter((k) => ty(k) === y0).map(tx);
  return [(Math.min(...cols) - 0.45) * TILE, (Math.max(...cols) + 0.45) * TILE];
}

/** The launch with the save's worker order filled in. */
export function fullLaunch(town: Town, launch: Launch): Launch {
  const order = launch.order && launch.order.length ? launch.order : (town.char_worker_order ?? []).map(String);
  return { x: launch.x, aim: [launch.aim[0], launch.aim[1]], order: [...order] };
}

const uniform = (rnd: Rng, a: number, b: number): number => rnd.uniform(a, b);

/** The game clamps the harvest aim to 20-160 degrees (0 = right, 90 = up): layout.AIM_MIN_DEG / AIM_MAX_DEG. */
export const AIM_MIN_DEG = 20.0;
export const AIM_MAX_DEG = 160.0;

/** layout.launch_move: a trial move of the launch, or null (most trials). */
export function launchMove(rnd: Rng, launch: Launch, xr: [number, number]): Launch | null {
  if (rnd.random() >= P_LAUNCH) return null;
  const v = rnd.random();
  let x = launch.x;
  let a = atan2(launch.aim[1], launch.aim[0]);
  let order = launch.order ?? [];
  if (v < 0.4) {
    x = Math.min(Math.max(x + uniform(rnd, -1.2, 1.2), xr[0]), xr[1]);
  } else if (v < 0.8) {
    a = Math.min(Math.max(a + radians(uniform(rnd, -6, 6)), radians(AIM_MIN_DEG)), radians(AIM_MAX_DEG));
  } else if (v < 0.9) {
    x = uniform(rnd, xr[0], xr[1]);
    a = radians(uniform(rnd, AIM_MIN_DEG, AIM_MAX_DEG));
  } else {
    if (order.length < 2) return null;
    const [i, j] = rnd.sample2(order.length); // Python: i, j = rnd.sample(range(len(order)), 2)
    order = order.slice();
    [order[i], order[j]] = [order[j], order[i]];
  }
  return { x, aim: [cos(a), sin(a)], order };
}

// ---------------------------------------------------------------- stock model and harvest value

/** harvest_sim.stock_model: [index, cap, regrowth/h, takes/h when drained else 0] per resource tile of the stage. */
export function stockModel(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, buildAll = false): StockParam[] {
  const r = relations(ctx, L, tiles, buildAll, null, ctx.saveLaunch, true);
  const out: StockParam[] = [];
  for (const p of r.economy.per_tile ?? []) {
    if (buildAll === false && L[p.i].planned) continue;
    const drained = p.draw_h >= p.regrow_h && p.freq_h;
    out.push([p.i, p.stock_cap, p.regrow_h, drained ? p.freq_h : 0.0]);
  }
  return out;
}

function stageMask(L: Bld[], buildAll: boolean): Uint32Array {
  const m = new Uint32Array(Math.max(1, (L.length + 31) >>> 5));
  L.forEach((b, i) => { if (buildAll || !b.planned) m[i >>> 5] |= 1 << (i & 31); });
  return m;
}

function stageSim(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, buildAll: boolean) {
  const bmask = stageMask(L, buildAll);
  const stage = stageOf(L, bmask);
  const field = new Field(ctx.gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const [ce, sm] = townBonuses(ctx.gd, L, stage);
  return { field, ce, sm, model: stockModel(ctx, L, tiles, buildAll), bmask };
}

/** sum(V.get(k, 0.0) * u for k, u in collected.items()) + V["bp"] * bp (+ gold), with Python's sum(). */
const valueOf = (V: Record<string, number>, r: { collected: Record<string, number>; bp: number; gold: number }, gold: boolean) => {
  const s = pySum(Object.entries(r.collected).map(([k, u]) => (V[k] ?? 0.0) * u));
  const v = s + V.bp * r.bp;
  return gold ? v + r.gold : v;
};

/** layout.harvest_value: gold equivalents of one harvest (units x values + build points + gold) over the launches. */
export function harvestValue(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, launches: LaunchXY[], buildAll = false): number {
  const V = values(ctx).V;
  const { field, ce, sm, model, bmask } = stageSim(ctx, L, tiles, buildAll);
  const r = ensembleStock(field, stageCrew(ctx, L, bmask, launch), [launch.x, launch.aim], model, launches.length, 5, ce, sm, launches);
  return valueOf(V, r, true);
}

// ---------------------------------------------------------------- staff

/**
 * layout.available_char: a character that can be sent to work: unlocked and in the harvest order, or levelled, or
 * played. The save marks kInfluencer (the False Messiah, the Twitch-streaming character) unlocked at level 0, but it
 * cannot be selected in the game.
 */
export function availableChar(town: Town, c: Town["chars"][number]): boolean {
  const order = (town.char_worker_order ?? []).map(String);
  return !!c.unlocked && (order.includes(String(c.type)) || (c.lvl ?? 0) > 0 || (c.num_battles ?? 0) > 0);
}

/** layout.unstaffed_mines: Gold Mines (built or planned, not scaffolds) with no worker in the save. */
export function unstaffedMines(town: Town, L: Bld[]): Bld[] {
  const workers = new Map(town.buildings.map((b) => [b.id, b.worker_char]));
  return L.filter((b) => b.type === "kGoldMine" && b.state !== "kScaffold" && !workers.get(b.id));
}

/** layout.pick_staff: the idle character whose absence from the harvest costs least. */
export function pickStaff(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, taken: Set<string> = new Set()):
  { char: string | null; rows: [number, number, string][] } {
  const V = values(ctx).V;
  const bmask = stageMask(L, false);
  const stage = stageOf(L, bmask);
  const field = new Field(ctx.gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const model = stockModel(ctx, L, tiles);
  const [ce, mult] = townBonuses(ctx.gd, L, stage);
  const runs = scoreRuns(ctx);
  const order = launch.order && launch.order.length ? launch.order : null;
  const val = (excl: string[]) => {
    const crew = crewFromSave(ctx.town, excl, order);
    const r = ensembleStock(field, crew, [launch.x, launch.aim], model, runs, 0, ce, mult, scoreLaunches(ctx, launch, runs));
    return valueOf(V, r, false);
  };
  const v0 = val([]);
  const rows: [number, number, string][] = [];
  for (const c of ctx.town.chars) {
    const t = String(c.type);
    if (!availableChar(ctx.town, c) || c.state !== "kIdle" || taken.has(t)) continue;
    const gdig = (c.harvest_upgrades ?? {}).kExtraGoldMined ?? 0;
    rows.push([v0 - val([t]), -gdig, t]);
  }
  rows.sort((a, b) => a[0] - b[0] || a[1] - b[1] || (a[2] < b[2] ? -1 : a[2] > b[2] ? 1 : 0));
  return { char: rows.length ? rows[0][2] : null, rows };
}

/**
 * layout.assign_staff: staff every Gold Mine, built or planned, without a worker in the save (want: {type: char}, else
 * pick_staff); that character stays home from the harvest. Returns the decisions (also logged).
 */
export function assignStaff(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, want: Record<string, string> = {},
  log: (m: string) => void = () => {}): string[] {
  const staff = { ...ctx.staff };
  const taken = new Set(Object.values(staff));
  const lines: string[] = [];
  for (const b of unstaffedMines(ctx.town, L)) {
    if (b.id in staff) continue;
    const name = `${ctx.gd.buildings[b.type].name} #${b.id}`;
    const what = b.planned ? "planned" : "built, no worker in the save";
    let ch: string | null = want[b.type] ?? null;
    if (ch) {
      const c = ctx.town.chars.find((x) => String(x.type) === ch);
      if (!c || !availableChar(ctx.town, c)) {
        lines.push(`${name} (${what}): --staff ${ch} is not an available character; picking instead`);
        ch = null;
      } else {
        lines.push(`${name} (${what}) staffed by ${ch} (--staff); ${ch} stays home from the harvest`);
      }
    }
    if (!ch) {
      const r = pickStaff(ctx, L.filter((x) => !x.planned), tiles, launch, taken);
      ch = r.char;
      lines.push(ch ? `${name} (${what}) staffed by ${ch} (harvest value each idle character's absence costs, `
        + "gold equivalents per harvest: " + r.rows.map(([loss, , t]) => `${t} ${pyFmtF(loss, 1)}`).join(", ") + ")"
        : `${name} (${what}): no idle character to staff it: it mines 0 gold`);
    }
    if (ch) {
      staff[b.id] = ch;
      taken.add(ch);
    }
  }
  for (const l of lines) log(l);
  if (JSON.stringify(staff) !== JSON.stringify(ctx.staff)) {
    ctx.staff = staff;
    ctx.cache.clear();
    ctx.hcache.clear();
  }
  return lines;
}

// ---------------------------------------------------------------- best launch (--launch-only)

/** layout.best_launch: launch x, aim and worker order with the most harvest value on L as it stands. */
export function bestLaunch(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, stepTiles = 0.25, stepDeg = 5.0,
  runs: number | null = null, log: (m: string) => void = () => {}): { launch: Launch; value: number; given: number } {
  const V = values(ctx).V;
  const n = runs ?? scoreRuns(ctx);
  const bmask = stageMask(L, false);
  const stage = stageOf(L, bmask);
  const field = new Field(ctx.gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const [ce, sm] = townBonuses(ctx.gd, L, stage);
  const model = stockModel(ctx, L, tiles);
  const val = (ln: Launch) => {
    const crew = stageCrew(ctx, L, bmask, ln);
    const r = ensembleStock(field, crew, [ln.x, ln.aim], model, n, 0, ce, sm, scoreLaunches(ctx, ln, n));
    return valueOf(V, r, true);
  };
  const cur = fullLaunch(ctx.town, launch);
  const vGiven = val(cur);
  const xr = launchRange(tiles);
  let best = cur;
  let bv = vGiven;
  let x = xr[0];
  while (x <= xr[1]) {
    for (let k = 0; k < Math.trunc((AIM_MAX_DEG - AIM_MIN_DEG) / stepDeg) + 1; k++) {
      const a = radians(AIM_MIN_DEG + k * stepDeg);
      const ln: Launch = { x, aim: [cos(a), sin(a)], order: cur.order };
      const v = val(ln);
      if (v > bv) { best = ln; bv = v; }
    }
    x += stepTiles * TILE;
  }
  log(`  grid: best ${pyFmtF(bv, 1)} at x ${pyFmtF(best.x, 2)}, ${pyFmtF(degrees(atan2(best.aim[1], best.aim[0])), 1)} deg`);
  for (const [dx, dd] of [[0.1, 2.0], [0.04, 0.7]]) {
    for (let it = 0; it < 3; it++) {
      const a0 = atan2(best.aim[1], best.aim[0]);
      for (const ddx of [-dx, 0, dx]) {
        for (const dda of [-dd, 0, dd]) {
          const a = a0 + radians(dda);
          const xx = Math.min(Math.max(best.x + ddx, xr[0]), xr[1]);
          const ln: Launch = { x: xx, aim: [cos(a), sin(a)], order: best.order };
          const v = val(ln);
          if (v > bv) { best = ln; bv = v; }
        }
      }
    }
  }
  let order = [...(best.order ?? [])];
  let improved = true;
  while (improved && order.length > 1) {
    improved = false;
    for (let i = 0; i < order.length; i++) {
      for (let j = i + 1; j < order.length; j++) {
        const o = order.slice();
        [o[i], o[j]] = [o[j], o[i]];
        const ln: Launch = { x: best.x, aim: best.aim, order: o };
        const v = val(ln);
        if (v > bv) { best = ln; bv = v; order = o; improved = true; }
      }
    }
  }
  return { launch: best, value: bv, given: vGiven };
}

/** layout.HELPER_DX_TILES / HELPER_DEG: helperLaunch's grid of x offsets (tiles) and aim offsets (degrees). */
export const HELPER_DX_TILES = [-0.5, -0.25, 0.0, 0.25, 0.5];
export const HELPER_DEG = Array.from({ length: 17 }, (_, i) => i - 8);

export interface HelperLaunch {
  launch: Launch;
  /** total score in scripted aim at `launch` */
  score: number;
  /** total score in scripted aim at the launch it started from */
  given: number;
}

/**
 * layout.helper_launch: the best launch for the helper (scripted aim) near `launch`. A launch tuned for a person aiming
 * by eye can sit on a dip of the exact-aim score; this searches x offsets HELPER_DX_TILES x aim offsets HELPER_DEG, then
 * two passes of +-0.1 tile / +-0.5 degrees around the best, and when that is still below `human` (the by-hand total)
 * the launches the by-hand score averages over, so the helper is never scored below a person. Worker order kept.
 */
export function helperLaunch(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, base: Bld[], launch: Launch, human: number | null = null): HelperLaunch {
  const val = (ln: Launch) => withAim(ctx, "scripted", () => totalScore(ctx, L, tiles, base, ln).s);
  const cur = fullLaunch(ctx.town, launch);
  const given = val(cur);
  let best = cur;
  let bv = given;
  const xr = launchRange(tiles);
  const a0 = atan2(cur.aim[1], cur.aim[0]);
  const at = (x: number, a: number): Launch => ({ x: Math.min(Math.max(x, xr[0]), xr[1]), aim: [cos(a), sin(a)], order: cur.order });
  for (const dx of HELPER_DX_TILES) {
    for (const dd of HELPER_DEG) {
      if (dx === 0 && dd === 0) continue;
      const ln = at(cur.x + dx * TILE, a0 + radians(dd));
      const v = val(ln);
      if (v > bv) { best = ln; bv = v; }
    }
  }
  for (let it = 0; it < 2; it++) {
    const b0 = best;
    const ab = atan2(b0.aim[1], b0.aim[0]);
    for (const dx of [-0.1, 0.0, 0.1]) {
      for (const dd of [-0.5, 0.0, 0.5]) {
        if (dx === 0 && dd === 0) continue;
        const ln = at(b0.x + dx * TILE, ab + radians(dd));
        const v = val(ln);
        if (v > bv) { best = ln; bv = v; }
      }
    }
  }
  if (human !== null && bv < human) {
    const hs = withAim(ctx, "human", () => aimSet(ctx, cur, scoreRuns(ctx), "human"));
    for (const [x, aim] of hs) {
      const ln: Launch = { x, aim: [aim[0], aim[1]], order: cur.order };
      const v = val(ln);
      if (v > bv) { best = ln; bv = v; }
    }
  }
  return { launch: best, score: bv, given };
}

// ---------------------------------------------------------------- reports

export interface HarvestCheck {
  /** Mean units per harvest by resource name (wheat, wood, stone, crystal). */
  collected: Record<string, number>;
  bp: number;
  gold: number;
  /** Mean bounces per layout index (wheat fields: pickup touches). */
  bounces: number[];
  took: number[];
  /** Share of the runs each resource tile, scaffold or effect building was bounced on, by "Name#id". */
  hit: Record<string, number>;
  unreached_wheat: string[];
  planned: string[];
  runs: number;
}

const RES_KEY: Record<string, string> = { kWheat: "wheat", kWood: "wood", kStone: "stone", kGem: "crystal", kGold: "gold" };
const lab = (ctx: ScoreCtx, b: Bld) => `${ctx.gd.buildings[b.type].name}#${b.id}`;

/** layout.harvest_check: `runs` independent harvests (seed 7, unstratified launches, sampled stock). */
export function harvestCheck(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, buildAll = false, runs = 64, seed = 7,
  mode?: AimMode): HarvestCheck {
  const bmask = stageMask(L, buildAll);
  const stage = stageOf(L, bmask);
  const field = new Field(ctx.gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const crew = stageCrew(ctx, L, bmask, launch);
  const [ce, sm] = townBonuses(ctx.gd, L, stage);
  const model = stockModel(ctx, L, tiles, buildAll);
  const launches = aimSet(ctx, launch, runs, mode, seed, false);
  const P = pack(field, crew, null, ce, sm);
  const n = field.n;
  const hit = new Array(n).fill(0);
  const acc: HarvestCheck = { collected: {}, bp: 0.0, gold: 0.0, bounces: new Array(n).fill(0.0), took: new Array(n).fill(0.0),
    hit: {}, unreached_wheat: [], planned: [], runs };
  const held = new Int32Array(n);
  launches.forEach(([lx, [ax, ay]], k) => {
    const stock = sampleStock(model, new PyRandom(seed * 1000 + k + 1));
    for (let i = 0; i < n; i++) held[i] = stock.has(i) ? Math.max(0, Math.trunc(stock.get(i)!)) : P.held[i];
    const r = run(P, lx, ax, ay, seed * 1000 + k, false, held);
    let bpSum = 0;
    for (let i = 0; i < n; i++) {
      hit[i] += r.bounces[i] > 0 ? 1 : 0;
      acc.bounces[i] += r.bounces[i] / runs;
      if (r.took[i]) {
        acc.took[i] += r.took[i] / runs;
        const rr = RES_KEY[field.res[i]!] ?? field.res[i]!;
        acc.collected[rr] = (acc.collected[rr] ?? 0.0) + r.took[i] / runs;
      }
      bpSum += r.bp[i];
    }
    acc.bp += bpSum / runs;
    acc.gold += r.gold / runs;
  });
  for (let i = 0; i < n; i++) {
    if (field.kind[i] !== null && (field.res[i] || field.bpState[i] || field.effect[i])) acc.hit[lab(ctx, L[i])] = pyRoundTo(hit[i] / runs, 2);
  }
  acc.unreached_wheat = field.wheat.filter((i) => hit[i] === 0).map((i) => lab(ctx, L[i]));
  L.forEach((b, i) => {
    if (!b.planned || !bit(bmask, i)) return;
    const res = field.res[i];
    acc.planned.push(`${lab(ctx, b)}: ${pyFmtF(acc.bounces[i], 1)} bounces, `
      + (b.type === "kGoldMine" ? `${pyFmtF(acc.gold, 1)} gold` : res ? `${pyFmtF(acc.took[i], 2)} ${RES_KEY[res] ?? res} taken` : "no yield"));
  });
  return acc;
}

/** layout.turned: the launch with the aim turned by deg degrees. */
export function turned(launch: Launch, deg: number): Launch {
  const a = atan2(launch.aim[1], launch.aim[0]) + radians(deg);
  return { x: launch.x, aim: [cos(a), sin(a)], order: launch.order };
}

/** layout.aim_sensitivity: value of one harvest with the aim off by a fixed angle, and under human spreads of +-w. */
export function aimSensitivity(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, buildAll = false, runs = 24):
  { off: [number, number][]; spread: [number, number][] } {
  const off = [-8, -6, -4, -2, 0, 2, 4, 6, 8].map((d) => [d, harvestValue(ctx, L, tiles, launch,
    aimSet(ctx, turned(launch, d), runs, "scripted", 3), buildAll)] as [number, number]);
  const spread = [2, 4, 6, 8].map((w) => [w, harvestValue(ctx, L, tiles, launch,
    aimLaunches([launch.x, launch.aim], runs, { deg: w, x: 0.5 * TILE, dist: "uniform" }, 3), buildAll)] as [number, number]);
  return { off, spread };
}

function bbox(gd: ScoreCtx["gd"], b: Bld): [number, number, number, number] {
  const cs = cellsOf(gd, b);
  return [Math.min(...cs.map((c) => c[0])), Math.min(...cs.map((c) => c[1])), Math.max(...cs.map((c) => c[0])), Math.max(...cs.map((c) => c[1]))];
}

const pct0 = (v: number) => pyFmtF(v * 100, 0) + "%";

export interface FarPoint {
  world: [number, number];
  tile: [number, number];
  landmark: string;
  dist_world: number;
  dist_tiles: number;
  deg_per_tile: number;
  deg_per_10px: number;
  first_dist_tiles: number | null;
  first_deg_per_tile: number | null;
  first_deg_per_10px: number | null;
  px_per_tile: number;
}

export interface Landmark {
  stand: string;
  target: string;
  angle_deg: number;
  window_deg: [number, number];
  then: string[];
  /** Where to put the cursor: the farthest point of the aim line on the town (layout.aim_far_point). */
  far: FarPoint | null;
}

/** layout.PX_PER_TILE: screen pixels per tile in the harvest view (2560 x 1509 game monitor). */
export const PX_PER_TILE = 78.0;

/** layout._bld_label: 'on <name> #id', or '<d> tiles <side> (of) <name> #id', for the point at tile coordinates (cx, cy). */
function bldLabel(ctx: ScoreCtx, b: Bld, cx: number, cy: number): string {
  const gd = ctx.gd;
  const name = gd.buildings[b.type].name;
  const fx = Math.floor(cx + 0.5), fy = Math.floor(cy + 0.5);
  if (cellsOf(gd, b).some(([x, y]) => x === fx && y === fy)) return `on ${name} #${b.id}`;
  const [bx0, by0, bx1, by1] = bbox(gd, b);
  const dx = bx0 - 0.5 <= cx && cx <= bx1 + 0.5 ? 0.0 : cx > bx1 ? cx - bx1 - 0.5 : cx - bx0 + 0.5;
  const dy = by0 - 0.5 <= cy && cy <= by1 + 0.5 ? 0.0 : cy > by1 ? cy - by1 - 0.5 : cy - by0 + 0.5;
  const v = dy > 0 ? "above" : dy < 0 ? "below" : "";
  const h = dx > 0 ? "right" : dx < 0 ? "left" : "";
  const side = (v + " " + h).trim();
  return `${pyFmtF(pyHypot(dx, dy), 1)} tiles ${side}${h ? " of" : ""} ${name} #${b.id}`;
}

/**
 * layout.aim_far_point: the farthest point of the aim line (from the player) on an owned tile before the line leaves the
 * town's bounding box, the building it is on or nearest to, and the angle a 1-tile and a 10-pixel cursor error cause there
 * and at the first-hit point.
 */
export function aimFarPoint(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, bmask: Uint32Array, playerY: number,
  firstPt: [number, number] | null, step = 0.01): FarPoint | null {
  const x0 = launch.x;
  const [ax, ay] = launch.aim;
  const nrm = Math.sqrt(ax * ax + ay * ay);
  const dx = ax / nrm, dy = ay / nrm;
  let minx = Infinity, maxx = -Infinity, maxy = -Infinity;
  for (const k of tiles) {
    minx = Math.min(minx, tx(k)); maxx = Math.max(maxx, tx(k)); maxy = Math.max(maxy, ty(k));
  }
  const wx0 = (minx - 0.5) * TILE, wx1 = (maxx + 0.5) * TILE, wy1 = (maxy + 0.5) * TILE;
  let best: [number, number, number] | null = null;
  for (let k = 0; ; k++) {
    const t = k * step;
    const px = x0 + dx * t, py = playerY + dy * t;
    if (px < wx0 || px > wx1 || py > wy1 || py < playerY - 1e-9) break;
    if (tiles.has(tkey(Math.floor(px / TILE + 0.5), Math.floor(py / TILE + 0.5)))) best = [t, px, py];
  }
  if (!best) return null;
  const [t, px, py] = best;
  const cx = px / TILE, cy = py / TILE;
  const built = L.filter((_, i) => bit(bmask, i));
  let lm = "on an empty tile";
  if (built.length) {
    const dist = (b: Bld) => Math.min(...cellsOf(ctx.gd, b).map(([x, y]) => pyHypot(x - cx, y - cy)));
    let bb = built[0], bd = dist(bb);
    for (const b of built.slice(1)) {
      const d = dist(b);
      if (d < bd || (d === bd && b.id < bb.id)) { bb = b; bd = d; }
    }
    lm = bldLabel(ctx, bb, cx, cy);
  }
  const ppt = ctx.pxPerTile || PX_PER_TILE;
  const deg = (off: number, d: number) => (d > 0 ? degrees(atan2(off, d)) : 90.0);
  const d1 = firstPt ? pyHypot(firstPt[0] - x0, firstPt[1] - playerY) : null;
  return {
    world: [pyRoundTo(px, 3), pyRoundTo(py, 3)], tile: [pyRoundTo(cx, 2), pyRoundTo(cy, 2)], landmark: lm,
    dist_world: pyRoundTo(t, 3), dist_tiles: pyRoundTo(t / TILE, 2),
    deg_per_tile: pyRoundTo(deg(TILE, t), 3), deg_per_10px: pyRoundTo(deg((10 * TILE) / ppt, t), 3),
    first_dist_tiles: d1 !== null ? pyRoundTo(d1 / TILE, 2) : null,
    first_deg_per_tile: d1 !== null ? pyRoundTo(deg(TILE, d1), 3) : null,
    first_deg_per_10px: d1 !== null ? pyRoundTo(deg((10 * TILE) / ppt, d1), 3) : null,
    px_per_tile: ppt,
  };
}

/** layout.aim_landmark: where to stand and what the aim preview line must touch, plus the angle window. */
export function aimLandmark(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, buildAll = false): { text: string; data: Landmark } {
  const gd = ctx.gd;
  const bmask = stageMask(L, buildAll);
  const stage = stageOf(L, bmask);
  const field = new Field(gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const crew = stageCrew(ctx, L, bmask, launch);
  const P = pack(field, crew.slice(0, 1), null);
  const alive0 = aliveOf(P);
  const x = launch.x;
  const y = P.player_y;
  const first = (aimDeg: number): [number, string, number, number] | null => {
    const a = radians(aimDeg);
    const h = raycastPack(P, Uint8Array.from(alive0), x, y, cos(a), sin(a), 1e9);
    if (h === null) return null;
    const [th, nx, ny, sh] = h;
    const face = ny < -0.5 ? "bottom" : ny > 0.5 ? "top" : nx < 0 ? "left" : "right";
    return [sh, face, x + cos(a) * th, y + sin(a) * th];
  };
  const ang = degrees(atan2(launch.aim[1], launch.aim[0]));
  const f0 = first(ang);
  let y0 = Infinity;
  for (const k of tiles) y0 = Math.min(y0, ty(k));
  const col = x / TILE;
  const cell = tkey(Math.floor(col + 0.5), y0);
  const under = L.filter((b, i) => bit(bmask, i) && cellsOf(gd, b).some(([cx, cy]) => tkey(cx, cy) === cell));
  let stand: string;
  if (under.length) {
    const [bx0, , bx1] = bbox(gd, under[0]);
    stand = `under ${gd.buildings[under[0].type].name} #${under[0].id}, ${pct0((col - (bx0 - 0.5)) / (bx1 - bx0 + 1))} of the way from its `
      + "left edge to its right edge";
  } else {
    stand = "under an empty bottom-row tile";
  }
  let lo = 0.0;
  let hi = 0.0;
  let target: string;
  if (f0) {
    const same = (r: ReturnType<typeof first>) => r !== null && r[0] === f0[0] && r[1] === f0[1];
    while (lo > -15 && same(first(ang + lo - 0.1))) lo -= 0.1;
    while (hi < 15 && same(first(ang + hi + 0.1))) hi += 0.1;
    const [sh, face, hx, hy] = f0;
    if (sh >= 0) {
      const b = L[sh];
      const [bx0, by0, bx1, by1] = bbox(gd, b);
      let frac: number, end: string;
      if (face === "bottom" || face === "top") {
        frac = (hx / TILE - (bx0 - 0.5)) / (bx1 - bx0 + 1);
        end = "left";
      } else {
        frac = (hy / TILE - (by0 - 0.5)) / (by1 - by0 + 1);
        end = "bottom";
      }
      target = `${gd.buildings[b.type].name} #${b.id} on its ${face} face, ${pct0(frac)} of the way from its ${end} end`;
    } else {
      target = sh !== BOTTOM ? "the town wall" : "the bottom edge";
    }
  } else {
    target = "nothing";
  }
  const names = new Map(L.map((b) => [`${b.type}#${b.id}`, `${gd.buildings[b.type].name} #${b.id}`]));
  const nxt = firstHits(field, crew, [launch.x, launch.aim], null, 3)
    .map((h) => names.get(h) ?? (h === "wall" || h === "bottom" ? "the " + h : h));
  const wlo = lo <= -15 ? "more than 15 degrees" : `${pyFmtF(-lo, 1)} degrees`;
  const whi = hi >= 15 ? "more than 15 degrees" : `${pyFmtF(hi, 1)} degrees`;
  const far = aimFarPoint(ctx, L, tiles, launch, bmask, y, f0 ? [f0[2], f0[3]] : null);
  let text = `Stand at x ${pyFmtF(x, 2)} world units (tile column ${pyFmtF(col, 2)}), ${stand}. Aim ${pyFmtF(ang, 1)} degrees (0 = right, `
    + `90 = straight up): the aim preview line first touches ${target}. The first worker then hits `
    + `${nxt.slice(1).join(", then ") || "nothing more"}. The aim can be off by ${wlo} clockwise and ${whi} `
    + "anticlockwise and still first touch that same face.";
  if (far) {
    text += ` Put the cursor far along the line, at tile (${pyFmtF(far.tile[0], 1)}, ${pyFmtF(far.tile[1], 1)}), `
      + `${far.landmark}: ${pyFmtF(far.dist_tiles, 1)} tiles from the player, where a 10-pixel cursor slip `
      + `turns the aim ${pyFmtF(far.deg_per_10px, 2)} degrees`
      + (far.first_deg_per_10px !== null ? ` (at the first-hit point ${pyFmtF(far.first_deg_per_10px, 2)} degrees).` : ".");
  }
  return { text, data: { stand, target, angle_deg: ang, window_deg: [pyRoundTo(lo, 1), pyRoundTo(hi, 1)], then: nxt.slice(1), far } };
}

export interface LaunchInfo {
  x_world: number;
  x_tile: number;
  aim: [number, number];
  angle_deg: number;
  order: string[];
}

/** layout.launch_info: the launch as it is set in the game (rounded). */
export function launchInfo(ctx: ScoreCtx, launch: Launch): LaunchInfo {
  return {
    x_world: pyRoundTo(launch.x, 3), x_tile: pyRoundTo(launch.x / TILE, 2),
    aim: [pyRoundTo(launch.aim[0], 4), pyRoundTo(launch.aim[1], 4)],
    angle_deg: pyRoundTo(degrees(atan2(launch.aim[1], launch.aim[0])), 1),
    order: launch.order && launch.order.length ? [...launch.order] : (ctx.town.char_worker_order ?? []).map(String),
  };
}

export interface LaunchExact {
  x_world: number;
  aim: [number, number];
  /** Degrees from +x, counterclockwise, y up. */
  angle_deg: number;
  player_y_world: number;
  order: string[];
}

/** layout.launch_exact: the launch at full precision for the helper. */
export function launchExact(ctx: ScoreCtx, tiles: Set<number>, launch: Launch): LaunchExact {
  let y0 = Infinity;
  for (const k of tiles) y0 = Math.min(y0, ty(k));
  return { x_world: launch.x, aim: [launch.aim[0], launch.aim[1]], angle_deg: degrees(atan2(launch.aim[1], launch.aim[0])),
    player_y_world: (y0 - 1) * TILE + 0.28125, order: launchInfo(ctx, launch).order };
}

export interface AimReport {
  landmark: Landmark;
  text: string;
  /** [degrees off, value of one harvest in gold equivalents] (scripted precision around the turned aim). */
  offset_value: [number, number][];
  /** [human spread +- degrees, mean value of one harvest]. */
  spread_value: [number, number][];
  /** The same as layout.py's "## Aim" markdown section. */
  markdown: string;
}

/** layout.aim_report: exact launch, landmark instruction and sensitivity tables. */
export function aimReport(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, buildAll = false): AimReport {
  const { text, data } = aimLandmark(ctx, L, tiles, launch, buildAll);
  const { off, spread } = aimSensitivity(ctx, L, tiles, launch, buildAll);
  const v0 = off.find(([d]) => d === 0)![1];
  const sgn = (d: number) => (d >= 0 ? "+" : "") + String(d);
  const orderRepr = "[" + launchInfo(ctx, launch).order.map((o) => `'${o}'`).join(", ") + "]";
  const lines = ["", "## Aim", "",
    `Exact launch (scripted, for the helper): x ${pyFmtF(launch.x, 4)} world units, angle `
    + `${pyFmtF(degrees(atan2(launch.aim[1], launch.aim[0])), 3)} degrees, aim vector `
    + `(${pyFmtF(launch.aim[0], 5)}, ${pyFmtF(launch.aim[1], 5)}), worker order ${orderRepr}. The game keeps it `
    + "for the next harvest (MetaSaveData.LastHarvestX / LastHarvestAim).", "",
    "By eye: " + text, "",
    ...(data.far && data.far.first_dist_tiles !== null ? [
      `Cursor target: tile (${pyFmtF(data.far.tile[0], 1)}, ${pyFmtF(data.far.tile[1], 1)}), world (${pyFmtF(data.far.world[0], 2)}, `
      + `${pyFmtF(data.far.world[1], 2)}), ${data.far.landmark}, ${pyFmtF(data.far.dist_tiles, 1)} tiles along the line. A cursor `
      + `error of 1 tile turns the aim ${pyFmtF(data.far.deg_per_tile, 2)} degrees there and `
      + `${pyFmtF(data.far.first_deg_per_tile!, 2)} at the first-hit point (${pyFmtF(data.far.first_dist_tiles, 1)} tiles); 10 `
      + `pixels (at ${pyFmtG(data.far.px_per_tile)} px per tile): ${pyFmtF(data.far.deg_per_10px, 2)} against `
      + `${pyFmtF(data.far.first_deg_per_10px!, 2)} degrees.`, ""] : []),
    "| aim off by (degrees) | " + off.map(([d]) => sgn(d)).join(" | ") + " |",
    "|---|" + "---|".repeat(off.length),
    "| value of one harvest (gold equivalents) | " + off.map(([, v]) => pyFmtF(v, 0)).join(" | ") + " |",
    "| share of the exact aim | " + off.map(([, v]) => (v0 ? pct0(v / v0) : "-")).join(" | ") + " |", "",
    "| human spread, uniform +- (degrees; x +- half a tile) | " + spread.map(([w]) => String(w)).join(" | ") + " |",
    "|---|" + "---|".repeat(spread.length),
    "| mean value of one harvest | " + spread.map(([, v]) => pyFmtF(v, 0)).join(" | ") + " |"];
  return { landmark: data, text, offset_value: off, spread_value: spread, markdown: lines.join("\n") + "\n" };
}
