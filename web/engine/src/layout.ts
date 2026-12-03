/**
 * The contract's scoring entry points (docs/contracts.md section 1): `score`, `relations`, `search`, plus the
 * simulated-harvest views `harvestView`, `aimView` and `launchOnly`, over a Town and a Layout, with the options of
 * tools/layout.py (ScoreOpts). They wrap src/score.ts (full score), src/fastscore.ts (incremental score),
 * src/search.ts (annealing), src/harvest.ts (the simulator) and src/sim.ts (aim modes, staff, reports), the way
 * layout.py's main() does:
 *   build_start (planned buildings first, scaffolds, reserved house blueprints, extra chunks, --start-from) -> staff
 *   planned Gold Mines -> search with FastScore (launch tuned with the layout) -> place the planned buildings that did
 *   not fit in the room left and search the planned ones alone (seed + 99) -> score the best layout in both aim modes,
 *   with the exact launch and the aim report.
 */
import type {
  AimMode, GameData, HarvestSummary, Launch, Layout, MetricRow, Rot, ScoreOpts, ScoreResult, SearchOpts, SearchProgress,
  SearchResult, Town,
} from "../types.js";
import { bit } from "./bits.js";
import { FastScore } from "./fastscore.js";
import { type Bld, centre, firstHit, occupancy, placeFree, rangeWorld, roles, tx, ty, validateBlds } from "./geometry.js";
import { type Ensemble, type HarvestRun, type RunEvent, Field, sampleStock, simulate, stockFromSave, townBonuses } from "./harvest.js";
import { Rng } from "./rng.js";
import { pyMod } from "./py.js";
import { LABELS, type Rel, type ScoreCtx, buildStart, makeCtx, moved, relations as rel, repairInfo, totalScore } from "./score.js";
import { type AnnealResult, type Scorer, anneal, fullScorer, screenSet } from "./search.js";
import {
  type AimReport, type HarvestCheck, type LaunchExact, type LaunchInfo, aimReport, assignStaff, bestLaunch, fullLaunch,
  harvestCheck, helperLaunch, launchExact, launchInfo, launchMove, launchRange, scoreRuns, simMode, stageCrew, stockModel, unstaffedMines, withAim,
} from "./sim.js";

export function ctxFor(gd: GameData, town: Town, opts: ScoreOpts = {}): ScoreCtx {
  const ctx = makeCtx(gd, town, {
    launch: opts.launch, saveLaunch: opts.saveLaunch, lookaheadLevels: opts.lookaheadLevels, harvestsPerHour: opts.harvestsPerHour, values: opts.values,
    goal: opts.goal, goalWeight: opts.goalWeight, siteMinBp: opts.siteMinBp,
    harvestModel: opts.harvestModel, harvestRuns: opts.harvestRuns, aim: opts.aim, aimDeg: opts.aimDeg,
    aimXTiles: opts.aimXTiles, aimDist: opts.aimDist, staff: opts.staff, wheatTouch: opts.wheatTouch,
  });
  if (opts.noReuse) ctx.reuse = false;
  if (opts.noScreen) ctx.screen = false;
  if (opts.pxPerTile) ctx.pxPerTile = opts.pxPerTile;
  return ctx;
}

/** layout.search's screen default: on when the score averages at least 2 x 3 simulated runs (human aim), runs reused. */
export function screenOf(ctx: ScoreCtx, z = 2.0): { runs: number[]; z: number; cal: number } | null {
  if (ctx.screen === false || ctx.reuse === false || !simMode(ctx)) return null;
  const runs = scoreRuns(ctx);
  return runs >= 6 ? { runs: screenSet(runs), z, cal: 30 } : null;
}

const POINTS = new Set(["v_production", "v_xp", "v_bp", "v_structure", "v_wheat_penalty", "v_dead_penalty"]);
const LABEL = new Map(LABELS);

function summary(L: Bld[], r: Rel | null): HarvestSummary | null {
  const hv = r?.harvest;
  if (!r || !hv) return null;
  const res = (b: Bld): string | null => {
    const t: Record<string, string> = { kWheatField: "kWheat", kForest: "kWood", kBoulder: "kStone", kCrystalMonolith: "kGem" };
    return t[b.type] ?? null;
  };
  const buildings = L.map((b, i) => ({ id: b.id, type: b.type, bounces: hv.bounces[i], took: hv.took[i], bp: hv.bp_by[i], res: res(b) }))
    .filter((x) => x.bounces || x.took || x.bp);
  return { collected: { ...hv.collected }, gold: hv.gold, bp: hv.bp, runs: hv.runs, buildings,
    wheatUntouched: (r.metrics.wheat_untouched as number) ?? 0, deadTiles: (r.metrics.dead as number[]) ?? [] };
}

/** ScoreResult of a layout of Bld (layout.total_score with its metric tables; both aim modes when simulated). */
export function scoreBlds(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, base: Bld[], launch: Launch = ctx.launch,
  bothModes = true): ScoreResult {
  const { s, r1, r2 } = totalScore(ctx, L, tiles, base, launch);
  const metrics: MetricRow[] = Object.entries(r1.metrics).map(([key, value]) => ({
    key, label: LABEL.get(key) ?? key, value, points: POINTS.has(key) ? (value as number) : 0,
  }));
  const out: ScoreResult = { total: s, metrics, stage1: r1.metrics, stage2: r2 ? r2.metrics : null,
    moved: moved(ctx.gd, L, base).map((b) => b.id), aimMode: ctx.aim, launch: fullLaunch(ctx.town, launch) };
  if (simMode(ctx)) {
    out.harvest = { stage1: summary(L, r1), stage2: summary(L, r2) };
    if (bothModes) {
      const other: AimMode = ctx.aim === "human" ? "scripted" : "human";
      const so = withAim(ctx, other, () => totalScore(ctx, L, tiles, base, launch).s);
      out.scores = ctx.aim === "human" ? { human: s, scripted: so } : { human: so, scripted: s };
    }
  }
  return out;
}

/** The start layout of ScoreOpts (save + planned buildings + reserved houses) with `layout`'s positions applied. */
export function layoutBlds(ctx: ScoreCtx, layout: Layout | null, opts: ScoreOpts = {}): { L: Bld[]; base: Bld[]; tiles: Set<number> } {
  const { base, start, tiles, plan: late } = buildStart(ctx, { scaffold: opts.scaffold, startFrom: opts.startFrom,
    extraChunks: opts.extraChunks, noReserve: opts.noReserve, planned: opts.planned });
  const L = start;
  if (layout) {
    for (const b of L) {
      const p = layout[b.id];
      if (p) [b.x, b.y, b.rot] = [p.x, p.y, p.rot];
    }
  }
  let nid = 2100; // planned types that found no room at the start (layout.py main() places them after the search)
  for (const t of late) {
    if (layout && layout[nid]) {
      const p = layout[nid];
      L.push({ id: nid, type: t, x: p.x, y: p.y, rot: p.rot, lvl: 0, state: "kNormal", planned: true });
    } else {
      const b = placeFree(ctx.gd, L, tiles, t, nid);
      if (b) L.push(b);
    }
    nid++;
  }
  return { L, base, tiles };
}

/** Staff planned Gold Mines the options leave unstaffed (layout.assign_staff), when the score simulates the harvest. */
function staffPlanned(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, opts: ScoreOpts, launch: Launch, log?: (m: string) => void): void {
  if (simMode(ctx) && unstaffedMines(ctx.town, L).length) assignStaff(ctx, L, tiles, launch, opts.staffTypes ?? {}, log);
}

/** score(gd, town, layout, opts): the layout's value in gold equivalents per hour, its metric table, both aim scores. */
export function score(gd: GameData, town: Town, layout: Layout, opts: ScoreOpts = {}): ScoreResult {
  const ctx = ctxFor(gd, town, opts);
  const { L, base, tiles } = layoutBlds(ctx, layout, opts);
  staffPlanned(ctx, L, tiles, opts, ctx.launch);
  return scoreBlds(ctx, L, tiles, base);
}

export interface SourceOverlay {
  id: number;
  type: string;
  kind: string;
  /** Range square in world units [x0, y0, x1, y1]. */
  square: [number, number, number, number];
  /** Ids of the targets in range. */
  hits: number[];
}

export interface Relations {
  sources: SourceOverlay[];
  /** Launch line: the launch x and aim, the tiles the ray passes and the first building hit. */
  launch: { x: number; aim: [number, number]; path: [number, number][]; firstHit: number | "edge" | null };
  /** Built resource tiles no harvester reaches. */
  uncovered: number[];
  /** Planned (not yet built) buildings left out, as in the score's first stage. */
  metrics: Record<string, unknown>;
  /** Resources per hour, harvest burst, XP/h, build points/h (economy.evaluate's info, without detail). */
  economy: { hourly: Record<string, number>; burst: Record<string, number>; xp_h: number; gold_h: number; stat: number; bp_h: number };
  /** The simulated harvest the score used (means over its launches), per building. */
  harvest?: HarvestSummary | null;
}

/** relations(gd, town, layout, opts): what the overlays draw for the layout as built now. */
export function relations(gd: GameData, town: Town, layout: Layout, opts: ScoreOpts = {}): Relations {
  const ctx = ctxFor(gd, town, opts);
  const { L, tiles } = layoutBlds(ctx, layout, opts);
  staffPlanned(ctx, L, tiles, opts, ctx.launch);
  const r = rel(ctx, L, tiles);
  const srcs: SourceOverlay[] = r.active.map(([k, h]) => {
    const [i, kind] = r.model.src[k];
    const b = L[i];
    const [sx, sy] = centre(gd, b);
    const rr = rangeWorld(gd, b);
    const hits: number[] = [];
    L.forEach((t, j) => { if ((h[j >>> 5] >>> (j & 31)) & 1) hits.push(t.id); });
    return { id: b.id, type: b.type, kind, square: [sx - rr, sy - rr, sx + rr, sy + rr], hits };
  });
  const harvested = new Set(srcs.filter((s) => s.kind === "ws" || s.kind === "house").flatMap((s) => s.hits));
  const fh = firstHit(gd, occupancy(gd, L), tiles, ctx.launch.x, ctx.launch.aim);
  const { per_src: _a, per_tile: _b, harvest: _c, ...eco } = r.economy;
  return {
    sources: srcs,
    launch: { x: ctx.launch.x, aim: ctx.launch.aim, path: fh.path,
      firstHit: fh.hit === null || fh.hit === "edge" ? fh.hit : fh.hit.id },
    uncovered: L.filter((b) => !b.planned && "resource" in roles(gd, b.type) && !harvested.has(b.id)).map((b) => b.id),
    metrics: r.metrics,
    economy: eco,
    harvest: summary(L, r),
  };
}

// ---------------------------------------------------------------- simulated-harvest views

export interface WorkerPath {
  char: string;
  /** [x, y, t] in world units and seconds: the launch point, every bounce, the end. Tile (cx, cy) has its centre at (cx, cy) x 1.125. */
  points: [number, number, number][];
  bounces: number;
  end: "returned" | "clock";
  took: Record<string, number>;
}

export interface HarvestView {
  /** The launch simulated (exact; worker order filled in). */
  launch: Launch;
  /** One traced harvest at exactly that launch, tiles holding what the economy model leaves in them on average. */
  paths: WorkerPath[];
  /** That harvest per building (bounces, units taken, build points) and its totals. */
  traced: { buildings: { id: number; type: string; bounces: number; took: number; bp: number }[]; collected: Record<string, number>;
    gold: number; wallBounces: number; clockStart: number; duration: number;
    /** The replay's timeline (only with `replay`): every bounce, take, build point and coin as
     *  [t, worker, building id (or "wall" / "bottom"), kind 0 bounce / 1 take / 2 build points / 3 gold, amount or speed]. */
    events?: [number, number, number | "wall" | "bottom", 0 | 1 | 2 | 3, number][];
    /** At launch, by building id: units held and capacity (resource tiles), build points still needed (scaffolds). */
    stock?: Record<number, { held: number; cap: number; res: string }>; need?: Record<number, number>;
    /** Each worker's speed at launch (world units per second). */
    speed?: number[];
    /** Where the traced harvest's tile stock came from. */
    stockFrom?: "model" | "save" };
  /** The score's own harvest (means over its harvest_runs launches in the aim mode), per stage. */
  mean: { stage1: HarvestSummary | null; stage2: HarvestSummary | null };
  /** 64 independent harvests in each aim mode (layout.harvest_check, seed 7): per building bounces, hit shares, gold. */
  check: { human: HarvestCheck; scripted: HarvestCheck };
  /** Player y in world units (the launch point's y). */
  playerY: number;
}

/**
 * harvestView(gd, town, layout, opts): the simulated harvest of a layout for the overlays: worker paths of one traced
 * harvest at the exact launch, per-building bounces and gold per harvest (the score's means and an independent check).
 * stage 2 (planned buildings built) when `buildAll`.
 */
export function harvestView(gd: GameData, town: Town, layout: Layout, opts: ScoreOpts = {}, buildAll = false): HarvestView {
  const ctx = ctxFor(gd, town, opts);
  const { L, base, tiles } = layoutBlds(ctx, layout, opts);
  staffPlanned(ctx, L, tiles, opts, ctx.launch);
  return harvestViewBlds(ctx, L, tiles, base, ctx.launch, buildAll);
}

/** replay: also record the traced harvest's timeline (events, stock at launch); stockFrom "save" traces it with what
 *  each tile holds in the save instead of the economy model's mean stock. Neither changes any score. */
export function harvestViewBlds(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, base: Bld[], launch: Launch, buildAll = false,
  replay: { stockFrom?: "model" | "save" } | null = null): HarvestView {
  const gd = ctx.gd;
  const full = fullLaunch(ctx.town, launch);
  const stage = L.map((b) => buildAll || !b.planned);
  const bmask = new Uint32Array(Math.max(1, (L.length + 31) >>> 5));
  stage.forEach((v, i) => { if (v) bmask[i >>> 5] |= 1 << (i & 31); });
  const field = new Field(gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const crew = stageCrew(ctx, L, bmask, full);
  const [ce, sm] = townBonuses(gd, L, stage);
  const fromSave = replay?.stockFrom === "save";
  const stock = fromSave ? stockFromSave(L, ctx.town) : sampleStock(stockModel(ctx, L, tiles, buildAll));
  const ev: RunEvent[] | null = replay ? [] : null;
  const h: HarvestRun = simulate(field, crew, [full.x, full.aim], stock, 0, true, ce, sm, ev);
  const tag = (s: number): number | "wall" | "bottom" => (s >= 0 ? L[s].id : s === -2 ? "bottom" : "wall");
  const extra = ev ? {
    events: ev.map(([t, w, s, k, a]) => [t, w, tag(s), k, a] as [number, number, number | "wall" | "bottom", 0 | 1 | 2 | 3, number]),
    stock: Object.fromEntries(L.flatMap((b, i) => (field.res[i] && bit(bmask, i) ? [[b.id, { held: h.held[i], cap: field.cap[i], res: field.res[i]! }]] : []))),
    need: Object.fromEntries(L.flatMap((b, i) => (h.need[i] > 0 && bit(bmask, i) ? [[b.id, h.need[i]]] : []))),
    speed: h.speed, stockFrom: (fromSave ? "save" : "model") as "save" | "model",
  } : {};
  const { r1, r2 } = totalScore(ctx, L, tiles, base, full);
  return {
    launch: full,
    paths: h.workers.map((w) => ({ char: w.char, points: w.path ?? [], bounces: w.bounces, end: w.end, took: w.took })),
    traced: {
      buildings: L.map((b, i) => ({ id: b.id, type: b.type, bounces: h.bounces[i], took: h.took[i], bp: h.bp[i] }))
        .filter((x, i) => bit(bmask, i) && (x.bounces || x.took || x.bp)),
      collected: h.collected, gold: h.gold, wallBounces: h.wallBounces, clockStart: h.clockStart, duration: h.duration,
      ...extra,
    },
    mean: { stage1: summary(L, r1), stage2: summary(L, r2) },
    check: {
      human: harvestCheck(ctx, L, tiles, full, buildAll, 64, 7, "human"),
      scripted: harvestCheck(ctx, L, tiles, full, buildAll, 64, 7, "scripted"),
    },
    playerY: field.player_y,
  };
}

export interface AimView {
  aimMode: AimMode;
  scores: { human: number; scripted: number };
  launch: Launch;
  launchExact: LaunchExact;
  launchInfo: LaunchInfo;
  aim: AimReport;
  /** The helper's own best launch near this one (layout.helper_launch), its exact launch and its score in scripted aim
   * (never below scores.human). */
  helper: { launch: Launch; launchExact: LaunchExact; launchInfo: LaunchInfo; score: number; given: number };
}

/** aimView(gd, town, layout, opts): both aim scores, the exact launch, the landmark instruction and sensitivity tables,
 * and the helper's own best launch. */
export function aimView(gd: GameData, town: Town, layout: Layout, opts: ScoreOpts = {}): AimView {
  const ctx = ctxFor(gd, town, opts);
  const { L, base, tiles } = layoutBlds(ctx, layout, opts);
  staffPlanned(ctx, L, tiles, opts, ctx.launch);
  const sc = scoreBlds(ctx, L, tiles, base);
  const full = fullLaunch(ctx.town, ctx.launch);
  const h = helperLaunch(ctx, L, tiles, base, full, sc.scores!.human);
  return { aimMode: ctx.aim, scores: sc.scores!, launch: full, launchExact: launchExact(ctx, tiles, full),
    launchInfo: launchInfo(ctx, full), aim: aimReport(ctx, L, tiles, full, !!sc.stage2),
    helper: { launch: h.launch, launchExact: launchExact(ctx, tiles, h.launch), launchInfo: launchInfo(ctx, h.launch), score: h.score, given: h.given } };
}

export interface LaunchOnlyResult {
  aimMode: AimMode;
  asSaved: LaunchInfo;
  best: LaunchInfo;
  launch: Launch;
  launchExact: LaunchExact;
  valuePerHarvest: { asSaved: number; best: number };
  checkAsSaved: HarvestCheck;
  checkBest: HarvestCheck;
  aim: AimReport;
}

/** layout.py --launch-only: the best launch x, aim and worker order for the layout as it stands (no moves). */
export function launchOnly(gd: GameData, town: Town, layout: Layout | null, opts: ScoreOpts = {}, log?: (m: string) => void,
  stepTiles = 0.25, stepDeg = 5.0): LaunchOnlyResult {
  const ctx = ctxFor(gd, town, opts);
  const { L, tiles } = layoutBlds(ctx, layout, { ...opts, planned: [] });
  const base = L.filter((b) => !b.planned);
  const r = bestLaunch(ctx, base, tiles, ctx.launch, stepTiles, stepDeg, null, log);
  return {
    aimMode: ctx.aim, asSaved: launchInfo(ctx, ctx.launch), best: launchInfo(ctx, r.launch), launch: r.launch,
    launchExact: launchExact(ctx, tiles, r.launch), valuePerHarvest: { asSaved: r.given, best: r.value },
    checkAsSaved: harvestCheck(ctx, base, tiles, ctx.launch), checkBest: harvestCheck(ctx, base, tiles, r.launch),
    aim: aimReport(ctx, base, tiles, r.launch),
  };
}

// ---------------------------------------------------------------- search

/** A Scorer for L: FastScore, or the full score when FastScore cannot model the layout (layout.py's fallback). */
export function makeScorer(ctx: ScoreCtx, tiles: Set<number>, base: Bld[]): (L: Bld[]) => Scorer {
  return (L) => {
    const fs = new FastScore(ctx, L, tiles, base);
    return fs.supported ? fs : fullScorer(L, (X, l) => totalScore(ctx, X, tiles, base, l ?? ctx.launch).s);
  };
}

export interface SearchRun extends SearchResult {
  buildings: Bld[];
  /** Trial moves and time of the main search (without the planned-building phase). */
  main: { iters: number; elapsedMs: number; score: number };
  /** The main search's simulated runs asked for / reused, and trials its screen rejected. */
  harvest?: { runs: number; reused: number; evals: number };
  screened?: number;
}

/**
 * search(gd, town, start, opts, onProgress): layout.py's search for the town (no early stop: the whole `iters` /
 * `seconds` budget is used). `start` positions (e.g. the user's edits) seed the search; moves are counted against the
 * save (or against opts.startFrom, which moves the base as layout.py --start-from does).
 */
export function search(gd: GameData, town: Town, start: Layout | null, opts: SearchOpts,
  onProgress?: (p: SearchProgress) => void, log: (m: string) => void = () => {}): SearchRun {
  const ctx = ctxFor(gd, town, opts);
  const { base, start: L0, tiles, plan: late } = buildStart(ctx, { scaffold: opts.scaffold, startFrom: opts.startFrom,
    extraChunks: opts.extraChunks, noReserve: opts.noReserve, planned: opts.planned });
  if (start) {
    for (const b of L0) {
      const p = start[b.id];
      if (p) [b.x, b.y, b.rot] = [p.x, p.y, p.rot];
    }
  }
  const launch = ctx.launch;
  const plan = late.length > 0 || L0.some((b) => b.planned && b.id >= 2000);
  staffPlanned(ctx, L0, tiles, opts, launch, log); // every Gold Mine without a worker, built or planned
  const sim = simMode(ctx);
  const tuneOf = (l: Launch) => (sim && opts.tuneLaunch !== false
    ? { launch: fullLaunch(town, l), xr: launchRange(tiles), move: launchMove } : undefined);
  const mk = makeScorer(ctx, tiles, base);
  let best: Bld[];
  let res: AnnealResult | null = null;
  let launchBest = launch;
  if (!opts.iters && !(opts.seconds && opts.seconds > 0) && opts.deadline === undefined) {
    best = L0.map((b) => ({ ...b }));
  } else {
    res = anneal(gd, L0, tiles, base, mk, { seed: opts.seed, iters: opts.iters || undefined,
      seconds: opts.iters ? undefined : opts.seconds, deadline: opts.iters ? undefined : opts.deadline, signal: opts.signal,
      tune: tuneOf(launch), screen: screenOf(ctx, opts.screenZ), repair: repairInfo(ctx, L0) },
    onProgress && ((p) => onProgress({ iters: p.iters, best: p.best, current: p.current, elapsedMs: p.elapsedMs, phase: 1, harvests: p.harvests, changed: p.changed })));
    best = res.layout;
    launchBest = res.launch ?? launch;
  }
  let iters = res?.iters ?? 0;
  let ms = res?.elapsedMs ?? 0;
  const main = { iters, elapsedMs: ms, score: res?.score ?? NaN };
  if (plan) { // phase 2: place what did not fit at the start in the room left, then optimise only the planned ones
    let nid = 2100;
    for (const t of late) {
      const b = placeFree(gd, best, tiles, t, nid);
      nid++;
      if (b) best.push(b);
      else log(`note: no room left for planned ${gd.buildings[t].name}`);
    }
    staffPlanned(ctx, best, tiles, opts, launchBest, log);
    const ids = best.filter((b) => b.planned).map((b) => b.id);
    if (ids.length) { // (layout.py stops with an error when nothing is planned; skipped here)
      const r2 = anneal(gd, best, tiles, base, mk, { seed: opts.seed + 99, movable: ids,
        iters: opts.planIters, seconds: opts.planIters ? undefined : (opts.planSeconds ?? 30),
        deadline: opts.planIters ? undefined : opts.planDeadline, signal: opts.signal,
        tune: tuneOf(launchBest), screen: screenOf(ctx, opts.screenZ), repair: repairInfo(ctx, best) },
      onProgress && ((p) => onProgress({ iters: p.iters, best: p.best, current: p.current, elapsedMs: p.elapsedMs, phase: 2, harvests: p.harvests, changed: p.changed })));
      best = r2.layout;
      launchBest = r2.launch ?? launchBest;
      iters += r2.iters;
      ms += r2.elapsedMs;
    }
  }
  const layout: Layout = {};
  const planned: SearchResult["planned"] = [];
  for (const b of best) {
    const rot = pyMod(b.rot, 4) as Rot;
    if (b.planned) planned.push({ id: b.id, type: b.type, x: b.x, y: b.y, rot });
    else layout[b.id] = { x: b.x, y: b.y, rot };
  }
  const sc = scoreBlds(ctx, best, tiles, base, launchBest);
  const out: SearchRun = { layout, planned, score: sc, iters, movesPerSec: iters / Math.max(ms / 1000, 1e-9), buildings: best, main,
    harvest: res?.harvest, screened: res?.screened };
  if (sim) {
    const full = fullLaunch(town, launchBest);
    out.launch = full;
    out.launchExact = launchExact(ctx, tiles, full);
    out.aim = opts.aimReport === false ? null : aimReport(ctx, best, tiles, full, !!sc.stage2);
    out.staff = { ...ctx.staff };
  }
  return out;
}

/**
 * layout.selftest_fast's check: seeded random valid moves (relocations and swaps of built, reserved and planned
 * buildings, 30 % undone as a rejected search step is), FastScore.total() === the full total score after each.
 */
export function fastcheck(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, base: Bld[], moves: number, seed: number) {
  const gd = ctx.gd;
  const fs = new FastScore(ctx, L, tiles, base);
  if (!fs.supported) return { supported: false, checked: 0, compared: 0, bad: 1, maxAbsDiff: 0, min: 0, max: 0 };
  const rnd = new Rng(seed);
  const tl = [...tiles].sort((a, b) => tx(a) - tx(b) || ty(a) - ty(b));
  let checked = 0, compared = 0, bad = 0, maxAbsDiff = 0, min = Infinity, max = -Infinity;
  const cmp = () => {
    const a = fs.total();
    const b = totalScore(ctx, L, tiles, base).s;
    compared++;
    if (a !== b) bad++;
    maxAbsDiff = Math.max(maxAbsDiff, Math.abs(a - b));
    min = Math.min(min, b);
    max = Math.max(max, b);
  };
  while (checked < moves) {
    const a = rnd.choice(L);
    let grp: [Bld, [number, number, number]][];
    if (rnd.random() < 0.6) {
      const k = rnd.choice(tl);
      grp = [[a, [tx(k), ty(k), rnd.randint(0, 3)]]];
    } else {
      const b = rnd.choice(L);
      grp = b !== a ? [[a, [b.x, b.y, b.rot]], [b, [a.x, a.y, a.rot]]] : [[a, [a.x, a.y, a.rot]]];
    }
    const old = grp.map(([b]) => [b, [b.x, b.y, b.rot]] as [Bld, [number, number, number]]);
    for (const [b, p] of grp) [b.x, b.y, b.rot] = p;
    if (validateBlds(gd, L, tiles).length) {
      for (const [b, p] of old) [b.x, b.y, b.rot] = p;
      continue;
    }
    const idx = grp.map(([b]) => L.indexOf(b));
    fs.update(idx);
    cmp();
    checked++;
    if (rnd.random() < 0.3) {
      for (const [b, p] of old) [b.x, b.y, b.rot] = p;
      fs.update(idx);
      cmp();
    }
  }
  return { supported: true, checked, compared, bad, maxAbsDiff, min, max };
}

export type { Ensemble };
