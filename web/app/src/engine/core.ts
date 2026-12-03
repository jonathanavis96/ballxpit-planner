// What the app's engine does, on web/engine (the TypeScript port of tools/), with no adapter and no network. Runs in
// a Web Worker (./engine.worker.ts); ./local.ts is the AppEngine over it. Every shape is the one the Python adapter
// (./adapter.ts over web/app/adapter/adapter.py and tools/planner.py) returns, built the same way, so the numbers
// match `python3 tools/layout.py --report` (tools/parity_check.py checks the engine against the Python tools).
// Added on top (only here): the simulated harvest (Evaluation.sim, harvestView, aimView, bestLaunch).

import {
  type Bld, type GameData, type Launch, type Town as EngineTown, type HarvestSummary as EngineHarvestSummary,
  aimReport, assignStaff, cellsOf, centre, ctxFor, firstHit, footprint, fullLaunch, harvestCheck, harvestViewBlds,
  launchExact, launchInfo, launchOnly, moved, occupancy, ownedTiles, pyHypot, pyRound, pyRoundTo, rangeWorld,
  readSaveWithLaunch, roles, scoreBlds, search as engineSearch, simMode, totalScore, townFromSave, values, validateBlds, W, MOVE_COST,
  withAim, GOAL_SITE_MIN_BP, harvestCadence, helperLaunch, buyNext as engineBuyNext,
} from '@ballxpit/engine';
import type { BuyResult, HarvestCadence, HarvestView, ScoreCtx, SearchRun } from '@ballxpit/engine';
import type {
  AimViewResult, BestLaunchResult, BuildingView, EconInfo, Evaluation, HarvestCheck, HarvestSummary, HarvestViewResult,
  Layout, MapInfo, Metric, PlannedBuilding, Ray, RangeBox, Rot, RuleProblem, ScoreOpts, ScoreResult, SimInfo, Town, TypeDef, WorldLaunch,
  BuyDetail, BuyNextRequest, BuyNextView, BuySide, Cell,
} from './types';

const TILE = 1.125;
/** World units -> map units (tile x spans [x, x + 1]), planner._tu. */
const tu = (w: number) => w / TILE + 0.5;

// ---------------------------------------------------------------- loaded save

export interface Loaded {
  gd: GameData;
  town: EngineTown;
  /** the save's last launch (LastHarvestX / LastHarvestAim), world units */
  launch: Launch;
  tiles: Set<number>;
  /** harvests per hour of play estimated from the save (layout.harvest_cadence, the lifetime average): the default rate */
  cadence: HarvestCadence;
}

const DEFAULT_LAUNCH: Launch = { x: 18.98130226135254, aim: [0.9053872227668762, 0.42458686232566833] };

export function loadSave(gd: GameData, bytes: Uint8Array): Loaded {
  let r;
  try {
    // a decoded save (data/fixtures/*.json, tools/decode_save.py's shape) loads too: tests and screenshots use them
    r = bytes[0] === 0x7b ? decodedSave(bytes) : readSaveWithLaunch(bytes, gd);
  } catch (e) {
    throw new Error('This file could not be read as a BALL x PIT save (meta1.yankai). ' + (e as Error).message);
  }
  const launch = r.launch && r.launch.x ? r.launch : DEFAULT_LAUNCH;
  const town = { ...r.town, last_harvest: launch } as EngineTown;
  return { gd, town, launch, tiles: ownedTiles(town), cadence: harvestCadence(town) };
}

function decodedSave(bytes: Uint8Array): { town: EngineTown; launch: Launch | null } {
  const town = JSON.parse(new TextDecoder().decode(bytes)) as EngineTown & { last_harvest?: Launch | null };
  if (!Array.isArray(town.buildings) || !Array.isArray(town.chunks)) throw new Error('not a decoded save');
  return { town, launch: town.last_harvest ?? null };
}

// ---------------------------------------------------------------- map (planner.state_payload)

const ROLE_ORDER_HOUSE = 'kHousing';

/** planner.role_of: one display role per building. */
function roleOf(gd: GameData, b: Bld): BuildingView['role'] {
  if (b.state === 'kScaffold') return 'scaffold';
  const ro = roles(gd, b.type);
  if ('resource' in ro) return 'resource';
  if (ro.harvest && ro.harvest[1] === 'workstation') return 'workstation';
  if (ro.aura || 'regrow' in ro) return 'aura';
  if (ro.cat === ROLE_ORDER_HOUSE || gd.buildings[b.type].cat === ROLE_ORDER_HOUSE) return 'house';
  return 'wall';
}

/** planner._roles: layout.roles(t) as plain JSON. */
function rolesJson(gd: GameData, t: string): Record<string, unknown> {
  const ro = roles(gd, t) as unknown as Record<string, unknown>;
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(ro)) if (v !== undefined) out[k] = Array.isArray(v) ? [...v] : v;
  return out;
}

function typeDef(gd: GameData, t: string): TypeDef & { range: unknown; build_cost: Record<string, number> } {
  const rec = gd.buildings[t];
  return {
    name: rec.name ?? t, cat: rec.cat, roles: rolesJson(gd, t), range: rec.range, build_cost: rec.build_cost ?? {},
    fp: [0, 1, 2, 3].map((r) => {
      const f = footprint(gd, t, r);
      return { cells: f.cells.map((c) => [c[0], c[1]] as [number, number]), w: f.w, h: f.h };
    }),
  };
}

/** Plain labels for the description numbers, for data without the game's wording (tools/strip_game_text.py). */
const PARAM_LABEL: Record<string, string> = {
  bonus: 'Bonus', capacity: 'Holds', time: 'Timer', num: 'Amount', limit: 'Limit', total: 'Total',
  harvest_length: 'Harvest length',
};

/** A description number with the unit the game's own template gives it (BuildingDef.units): "5 min", "25%". */
function withUnit(v: string, unit: string | undefined): string {
  if (!unit) return v;
  return unit === '%' ? `${v}%` : `${v} ${unit}`;
}

/**
 * The building's card text at its level: data/buildings.json desc + upgrade_desc with that level's numbers when the
 * data has them, otherwise one line of the level's numbers with their units ("Bonus 2 · Timer 5 min"). A timer whose
 * unit the game does not state is left out rather than guessed.
 */
export function cardText(gd: GameData, t: string, lvl: number): string[] {
  const d = gd.buildings[t];
  const lv = d.levels ?? [];
  const row = lv[Math.min(Math.max(lvl, 0), lv.length - 1)];
  if (!row) return [];
  if (row.text.length) return [...row.text];
  const units = d.units ?? {};
  const nums = Object.entries(row.params ?? {})
    .filter(([k, v]) => PARAM_LABEL[k] && v !== null && v !== '' && v !== '?' && (k !== 'time' || units.time))
    .map(([k, v]) => `${PARAM_LABEL[k]} ${withUnit(v, units[k])}`);
  return nums.length ? [nums.join(' · ')] : [];
}

function bldView(gd: GameData, b: Bld): BuildingView {
  const f = footprint(gd, b.type, b.rot);
  return {
    id: b.id, type: b.type, name: gd.buildings[b.type].name ?? b.type, x: b.x, y: b.y, rot: (((b.rot % 4) + 4) % 4) as Rot,
    w: f.w, h: f.h, lvl: b.lvl, state: b.state, planned: b.planned, role: roleOf(gd, b),
    cells: cellsOf(gd, b).map((c) => [c[0], c[1]] as [number, number]), card: cardText(gd, b.type, b.lvl),
  };
}

export function mapInfo(S: Loaded, scaffold: number[] = []): MapInfo {
  const { gd, town } = S;
  const base = townFromSave(town, scaffold);
  const plannable = Object.keys(gd.buildings)
    .filter((t) => gd.buildings[t].in_game && gd.buildings[t].tile_size && footprint(gd, t, 0).cells.length)
    .sort((a, b) => cmpStr(gd.buildings[a].name ?? a, gd.buildings[b].name ?? b));
  const types = new Set([...base.map((b) => b.type), ...plannable]);
  const tiles = [...S.tiles].map((k) => [Math.floor(k / 4096) - 1024, (k % 4096) - 1024] as [number, number])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  return {
    grid: [40, 30], tiles,
    chunks: town.chunks.map((c) => ({ cx: c.cx, cy: c.cy, owned: c.purchased })),
    launch: { x: tu(S.launch.x), aim: [S.launch.aim[0], S.launch.aim[1]] },
    defs: Object.fromEntries([...types].map((t) => [t, typeDef(gd, t)])),
    plannable: plannable.map((t) => ({ type: t, name: gd.buildings[t].name ?? t, cat: gd.buildings[t].cat })),
    buildings: base.map((b) => bldView(gd, b)),
  };
}

const cmpStr = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

// ---------------------------------------------------------------- the Rust engine (engine-rs in WebAssembly)

/** One stage's relations as the Rust engine returns them (evaluateBlds): metrics and reach [[source id, ids]]. */
interface RustRel { metrics: Record<string, unknown>; reach: [number, number[]][] }
/** evaluateBlds: layout.total_score of the layout and of the base, and with the simulated harvest the other aim mode's
 *  scores and score_blds' harvest summaries (engine-rs/wasm/src/lib.rs). */
export interface RustEval {
  s: number; r1: RustRel; r2: RustRel | null; s0: number; b1: RustRel; sim: boolean;
  so?: number; so0?: number; harvest?: { stage1: EngineHarvestSummary | null; stage2: EngineHarvestSummary | null } | null;
}
/** The scoring and harvest calls the worker can run on engine-rs (the default, flags.ts): the same numbers as web/engine
 *  bit for bit (tools/parity_check.py --engines ts,rust), several times faster. The town is the loaded save's. */
export interface RustCore {
  evaluateBlds(L: Bld[], base: Bld[], opts: Record<string, unknown>, launch: Launch): RustEval;
  harvestViewBlds(L: Bld[], base: Bld[], opts: Record<string, unknown>, launch: Launch, buildAll: boolean,
    replay: 'save' | 'model' | null): HarvestView;
}

/** The options the Rust engine builds the same scoring context from: engineOpts with the staff assignStaff settled on.
 *  extraChunks is left out: core.ts scores on the save's own tiles (loadSave), and so does the Rust call. */
function rustOpts(S: Loaded, o: ScoreOpts, ctx: ScoreCtx): Record<string, unknown> {
  const { extraChunks: _x, ...eo } = engineOpts(S, o);
  return { ...eo, staff: { ...ctx.staff } };
}

const relOf = (r: RustRel) => ({ metrics: r.metrics, reach: new Map(r.reach) });

// ---------------------------------------------------------------- scoring context

function engineOpts(S: Loaded, o: ScoreOpts) {
  return {
    scaffold: o.scaffold, extraChunks: o.extraChunks, noReserve: o.noReserve,
    lookaheadLevels: o.lookaheadLevels ?? 0, harvestsPerHour: o.harvestsPerHour ?? S.cadence.rate, values: o.values ?? {},
    launch: o.launch ? { x: o.launch.x, aim: o.launch.aim, order: o.launch.order } : S.launch, saveLaunch: S.launch,
    aim: o.aim ?? 'human', wheatTouch: o.wheatTouch, staffTypes: o.staffTypes, harvestRuns: o.harvestRuns, staff: o.staff,
    goal: o.goal ?? 'build', siteMinBp: GOAL_SITE_MIN_BP[o.goal ?? 'build'],
  };
}

function ctxOf(S: Loaded, o: ScoreOpts): ScoreCtx {
  return ctxFor(S.gd, S.town, engineOpts(S, o));
}

/** planner.build_layout: the editor's layout and planned buildings over the save's town (base). */
function buildLayout(S: Loaded, layout: Layout, planned: PlannedBuilding[], scaffold: number[] = []): { base: Bld[]; L: Bld[] } {
  const base = townFromSave(S.town, scaffold);
  const by = new Map(base.map((b) => [b.id, b]));
  const out: Bld[] = [];
  const seen = new Set<number>();
  const items = [
    ...Object.entries(layout).map(([id, p]) => ({ id: Number(id), x: p.x, y: p.y, rot: p.rot, type: undefined as string | undefined, planned: false })),
    ...planned.map((p) => ({ id: p.id, x: p.x, y: p.y, rot: p.rot, type: p.type as string | undefined, planned: true })),
  ];
  for (const it of items) {
    const b0 = by.get(it.id);
    let b: Bld;
    if (b0) b = { ...b0, x: it.x, y: it.y, rot: ((it.rot % 4) + 4) % 4 };
    else if (it.planned && it.type && S.gd.buildings[it.type]) {
      b = { id: it.id, type: it.type, x: it.x, y: it.y, rot: ((it.rot % 4) + 4) % 4, lvl: 0, state: 'kNormal', planned: true };
    } else continue;
    seen.add(it.id);
    out.push(b);
  }
  for (const b of base) if (!seen.has(b.id)) out.push({ ...b });
  return { base, L: out };
}

// ---------------------------------------------------------------- evaluation (planner.score_payload + adapter)

const METRICS: [string, string][] = [
  ['value', 'Town value per hour (gold equivalents, tools/economy.py)'],
  ['wheat_h', 'Wheat per hour (idle harvesters + harvests)'],
  ['wood_h', 'Wood per hour (idle harvesters + harvests)'],
  ['stone_h', 'Stone per hour (idle harvesters + harvests)'],
  ['gold_h', 'Gold per hour from the town'],
  ['xp_h', 'Bonus XP per hour from active XP auras'],
  ['bp_h', 'Build points per hour on scaffolds the workers reach'],
  ['ws_cover', 'Resource tiles a workstation reaches (Farm, Lumberyard ...)'],
  ['aura_house', "Houses inside the Veteran's Hut XP range"],
  ['regrow_cover', 'Harvested tiles inside a regrowth booster (Villa)'],
  ['house_cover', 'Tiles a harvesting house reaches (Cozy Home, Single Family Home)'],
  ['house_extra', '... of those, tiles no workstation reaches (extra yield)'],
  ['aura_stat', 'Stat buildings inside a stat aura'],
  ['aura_any', "Buildings inside a 'for each nearby building' aura"],
  ['aura_scaffold', 'Scaffolds inside a build-points aura'],
  ['launch_reach', 'Some launch spot hits the launch-lane house first (1 = yes)'],
  ['launch_first', "The save's own launch hits the launch-lane house first (1 = yes)"],
  ['launch_row0', 'Launch-lane house touches the bottom row (1 = yes)'],
  ['has_entry', 'Harvest area opens onto the launch edge (1 = yes)'],
  ['scaffold_exposed', 'Scaffolds with a side on the harvest area'],
  ['wall_exposed', 'Bouncing resource tiles with a side on the harvest area'],
  ['empty_in_field', 'Empty tiles inside the harvest area'],
  ['v_production', 'Resources produced, in gold equivalents per hour'],
  ['v_xp', 'XP from active auras, in gold equivalents per hour'],
  ['v_bp', 'Build points on reachable scaffolds, in gold equivalents per hour'],
  ['v_structure', 'Layout shape (harvest area, launch lane), in gold equivalents per hour'],
];
const INFO: [string, string][] = [
  ['first_hit', 'First building the launch hits'],
  ['launch_x', 'Nearest launch x that hits the launch-lane house'],
  ['n_houses', 'Other houses (for the XP aura)'],
  ['n_walls', 'Bouncing resource tiles'],
  ['n_scaffolds', 'Scaffolds'],
  ['field_cells', 'Harvest-area cells'],
  ['empty_total', 'Empty owned tiles'],
];
const RATES = new Set(['wheat_h', 'wood_h', 'stone_h', 'gold_h', 'xp_h', 'bp_h']);
const MOVED_LABEL = 'Buildings moved (each move costs a little, so the search keeps changes few)';

/** planner.ray: the launch line from below row 0 to the first bouncing building or the edge (map units). */
function ray(S: Loaded, L: Bld[], x0: number, aim: [number, number]): Ray {
  const gd = S.gd;
  const fh = firstHit(gd, occupancy(gd, L), S.tiles, x0, aim);
  const n = pyHypot(aim[0], aim[1]);
  const dx = aim[0] / n;
  const dy = aim[1] / n;
  let x = x0;
  let y = -0.5 * TILE - 0.01;
  let end: [number, number] | null = null;
  const hit = fh.hit;
  const hitCells = new Set(hit && hit !== 'edge' ? cellsOf(gd, hit).map((c) => `${c[0]},${c[1]}`) : []);
  for (let i = 0; i < 400; i++) {
    x += dx * 0.1;
    y += dy * 0.1;
    const c: [number, number] = [pyRound(x / TILE), pyRound(y / TILE)];
    if (c[1] < 0) continue;
    if (hitCells.has(`${c[0]},${c[1]}`) || !S.tiles.has((c[0] + 1024) * 4096 + (c[1] + 1024))) {
      end = [x, y];
      break;
    }
  }
  if (end === null) end = [x, y];
  return { from: [tu(x0), tu(-0.5 * TILE)], to: [tu(end[0]), tu(end[1])], hit: hit && hit !== 'edge' ? hit.id : hit,
    path: fh.path.map((c) => [c[0], c[1]] as [number, number]) };
}

const plain = (v: unknown) => (typeof v === 'number' && !Number.isInteger(v) ? pyRoundTo(v, 2) : v);

function summary(s: EngineHarvestSummary | null | undefined): HarvestSummary | null {
  return s ? { ...s, buildings: s.buildings.map((b) => ({ ...b })) } : null;
}

export function evaluate(S: Loaded, layout: Layout, planned: PlannedBuilding[], o: ScoreOpts, R: RustCore | null = null): Evaluation {
  const gd = S.gd;
  const ctx = ctxOf(S, o);
  const sim = simMode(ctx);
  const { base, L } = buildLayout(S, layout, planned, o.scaffold ?? []);
  if (sim && L.some((b) => b.planned && b.type === 'kGoldMine')) assignStaff(ctx, L, S.tiles, ctx.launch, o.staffTypes ?? {});
  const probs = validateBlds(gd, L, S.tiles).map((p) => p.message);
  const launch = ctx.launch;
  // the scores (every simulated harvest): on the Rust engine when the worker has it, else on web/engine
  let s: number, s0: number;
  let r1: { metrics: Record<string, unknown>; reach: Map<number, number[]> };
  let r2: typeof r1 | null;
  let b1: { metrics: Record<string, unknown> };
  let rs: RustEval | null = null;
  if (R) {
    rs = R.evaluateBlds(L, base, rustOpts(S, o, ctx), launch);
    ({ s, s0 } = rs);
    r1 = relOf(rs.r1);
    r2 = rs.r2 ? relOf(rs.r2) : null;
    b1 = rs.b1;
  } else {
    const t = totalScore(ctx, L, S.tiles, base, launch);
    const t0 = totalScore(ctx, base, S.tiles, base, launch);
    ({ s, r1 } = t);
    r2 = t.r2;
    s0 = t0.s;
    b1 = t0.r1;
  }
  const mv = moved(gd, L, base);
  // ranges: every harvester, booster and aura, with what it reaches (stage 1, then stage 2's extra sources)
  const reach = new Map(r1.reach);
  if (r2) for (const [k, v] of r2.reach) if (!reach.has(k)) reach.set(k, v);
  const ranges: RangeBox[] = [];
  for (const b of L) {
    const ro = roles(gd, b.type);
    const kind = ro.harvest ? 'harvest' : 'regrow' in ro ? 'regrow' : ro.aura ? 'aura' : null;
    if (!kind) continue;
    const [sx, sy] = centre(gd, b);
    const r = rangeWorld(gd, b);
    ranges.push({ id: b.id, kind, sub: ro.aura ?? (ro.harvest ? ro.harvest[0] : null) ?? ro.regrow ?? null,
      box: [tu(sx - r), tu(sy - r), tu(sx + r), tu(sy + r)], reach: reach.get(b.id) ?? [], centre: [tu(sx), tu(sy)] });
  }
  const rays = [ray(S, L, launch.x, launch.aim)];
  const lx = r1.metrics.launch_x as number | null;
  if (lx !== null && lx !== undefined && Math.abs(lx - launch.x) > 1e-6) rays.push({ ...ray(S, L, lx, launch.aim), alt: true });
  // metric rows with their points (adapter.with_points); with the simulated harvest the structural terms are 0
  const V = values(ctx).V;
  const perUnit: Record<string, number> = { wheat_h: V.kWheat, wood_h: V.kWood, stone_h: V.kStone, gold_h: V.kGold, xp_h: V.xp, bp_h: V.bp };
  const Wt = W as Record<string, number>;
  const siteMin = GOAL_SITE_MIN_BP[o.goal ?? 'build']; // = the engines' site_min_bp (engineOpts), on Rust and web/engine
  const pick = (which: 'now' | 'save', m1: Record<string, unknown>, total: number, nMoved: number): ScoreResult => {
    const metrics: Metric[] = [];
    for (const [k, label] of METRICS) {
      if (!(k in r1.metrics) || k === 'value') continue;
      const v = m1[k] as number;
      const f = !sim && k in Wt ? Wt[k] : k in perUnit ? perUnit[k] : null;
      let group: Metric['group'];
      if (RATES.has(k)) group = 'rate';
      else if (k.startsWith('v_')) group = 'part';
      else group = f != null ? 'structure' : 'reference';
      const pts = group === 'part' ? v : f != null && typeof v === 'number' ? pyRoundTo(v * f, 3) : 0;
      metrics.push({ key: k, label, value: v, points: Math.round(Number(pts) * 100) / 100, group, unitValue: f });
    }
    metrics.push({ key: 'moved', label: MOVED_LABEL, value: nMoved, points: nMoved ? -nMoved * MOVE_COST : 0, group: 'structure' });
    void which;
    return { total, metrics, town: townValue(m1), rules: ruleProblems(m1, siteMin) };
  };
  const info = INFO.map(([k, label]) => ({ key: k, label, now: plain(r1.metrics[k]), save: plain(b1.metrics[k]) }));
  const ev: Evaluation = {
    score: pick('now', r1.metrics, s, mv.length), save: pick('save', b1.metrics, s0, 0), info, valid: !probs.length,
    buildings: L.map((b) => bldView(gd, b)), econ: true,
    relations: { ranges, rays, uncovered: [], moved: mv.map((b) => b.id), problems: probs },
  };
  const reached = new Set<number>();
  for (const r of ranges) if (r.kind === 'harvest') r.reach.forEach((id) => reached.add(id));
  ev.relations.uncovered = ev.buildings.filter((b) => b.role === 'resource' && !b.planned && !reached.has(b.id)).map((b) => b.id);
  if (sim) ev.sim = simInfo(ctx, S, L, base, launch, s, s0, rs);
  return ev;
}

/** What the town makes per hour, in gold equivalents: resources + XP + build points (economy value), without the
 *  layout rules' penalties and the layout-shape term, which only steer the search. */
export function townValue(m: Record<string, unknown>): number {
  const n = (k: string) => (typeof m[k] === 'number' ? (m[k] as number) : 0);
  return n('v_production') + n('v_xp') + n('v_bp');
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/** The layout rules the stage breaks (layout.py's site, dead-tile and wheat-touch penalties), in plain words. */
export function ruleProblems(m: Record<string, unknown>, siteMinBp: number): RuleProblem[] {
  const out: RuleProblem[] = [];
  const pts = (k: string) => (typeof m[k] === 'number' ? (m[k] as number) : 0);
  const sites = Number(m.sites_short) || 0;
  if (sites && pts('v_site_penalty')) {
    out.push({ key: 'sites', count: sites, points: pts('v_site_penalty'),
      text: `${plural(sites, 'building site gets', 'building sites get')} fewer than ${siteMinBp} build points from a harvest` });
  }
  const dead = Number(m.dead_tiles) || 0;
  if (dead && pts('v_dead_penalty')) {
    out.push({ key: 'tiles', count: dead, points: pts('v_dead_penalty'),
      text: `${plural(dead, 'wheat field, forest or boulder is', 'wheat fields, forests or boulders are')} not harvested enough (out of every harvester's range, or too few hits)` });
  }
  const wheat = Number(m.wheat_untouched) || 0;
  if (wheat && pts('v_wheat_penalty')) {
    out.push({ key: 'wheat', count: wheat, points: pts('v_wheat_penalty'), text: `${plural(wheat, 'wheat field is', 'wheat fields are')} never touched by a harvest` });
  }
  return out;
}

function simInfo(ctx: ScoreCtx, S: Loaded, L: Bld[], base: Bld[], launch: Launch, s: number, s0: number,
  rs: RustEval | null): SimInfo {
  const other = ctx.aim === 'human' ? 'scripted' : 'human';
  let so: number, so0: number;
  let hv: { stage1?: EngineHarvestSummary | null; stage2?: EngineHarvestSummary | null } | null | undefined;
  if (rs) {
    so = rs.so!;
    so0 = rs.so0!;
    hv = rs.harvest;
  } else {
    [so, so0] = withAim(ctx, other, () => [totalScore(ctx, L, S.tiles, base, launch).s, totalScore(ctx, base, S.tiles, base, launch).s]);
    hv = scoreBlds(ctx, L, S.tiles, base, launch, false).harvest;
  }
  const both = (a: number, b: number) => (ctx.aim === 'human' ? { human: a, scripted: b } : { human: b, scripted: a });
  const full = fullLaunch(S.town, launch);
  return {
    aimMode: ctx.aim, scores: both(s, so), saveScores: both(s0, so0), launch: worldLaunch(full),
    launchExact: launchExact(ctx, S.tiles, full), launchInfo: launchInfo(ctx, full),
    harvest: { stage1: summary(hv?.stage1), stage2: summary(hv?.stage2) }, staff: { ...ctx.staff },
  };
}

const worldLaunch = (l: Launch): WorldLaunch => ({ x: l.x, aim: [l.aim[0], l.aim[1]], order: l.order ? [...l.order] : undefined });

// ---------------------------------------------------------------- econ (adapter.econ_info)

export function econ(S: Loaded, o: ScoreOpts): EconInfo {
  const ctx = ctxOf(S, o);
  const { V, why } = values(ctx);
  return {
    values: { ...V }, rows: why.rows.map((r) => ({ ...r, value: r.value ?? 0 })),
    opts: { lookahead_levels: 0, harvests_per_hour: S.cadence.rate, harvests_per_hour_from: S.cadence.from,
      harvests_in_save: Number(S.town.num_harvests) || 0, play_hours: (Number((S.town.stats ?? {}).PlayTime) || 0) / 3600 },
  };
}

// ---------------------------------------------------------------- simulated-harvest views

function checkOut(c: ReturnType<typeof harvestCheck>, L: Bld[]): HarvestCheck {
  const bounces: Record<number, number> = {};
  const took: Record<number, number> = {};
  L.forEach((b, i) => {
    if (c.bounces[i]) bounces[b.id] = c.bounces[i];
    if (c.took[i]) took[b.id] = c.took[i];
  });
  return { collected: c.collected, bp: c.bp, gold: c.gold, bounces, took, hit: c.hit, unreached_wheat: c.unreached_wheat,
    planned: c.planned, runs: c.runs };
}

export function harvestView(S: Loaded, layout: Layout, planned: PlannedBuilding[], o: ScoreOpts, buildAll = false,
  R: RustCore | null = null): HarvestViewResult {
  const ctx = ctxOf(S, o);
  const { base, L } = buildLayout(S, layout, planned, o.scaffold ?? []);
  if (L.some((b) => b.planned && b.type === 'kGoldMine')) assignStaff(ctx, L, S.tiles, ctx.launch, o.staffTypes ?? {});
  const v = R ? R.harvestViewBlds(L, base, rustOpts(S, o, ctx), ctx.launch, buildAll, o.replayStock ?? null)
    : harvestViewBlds(ctx, L, S.tiles, base, ctx.launch, buildAll, o.replayStock ? { stockFrom: o.replayStock } : null);
  return {
    launch: worldLaunch(v.launch), launchFrom: [tu(v.launch.x), tu(v.playerY)],
    paths: v.paths.map((p) => ({ ...p, points: p.points.map(([x, y, t]) => [tu(x), tu(y), t] as [number, number, number]) })),
    traced: v.traced, mean: { stage1: summary(v.mean.stage1), stage2: summary(v.mean.stage2) },
    check: { human: checkOut(v.check.human, L), scripted: checkOut(v.check.scripted, L) },
  };
}

export function aimView(S: Loaded, layout: Layout, planned: PlannedBuilding[], o: ScoreOpts): AimViewResult {
  const ctx = ctxOf(S, o);
  const { base, L } = buildLayout(S, layout, planned, o.scaffold ?? []);
  if (L.some((b) => b.planned && b.type === 'kGoldMine')) assignStaff(ctx, L, S.tiles, ctx.launch, o.staffTypes ?? {});
  const sc = scoreBlds(ctx, L, S.tiles, base, ctx.launch);
  const full = fullLaunch(S.town, ctx.launch);
  const h = helperLaunch(ctx, L, S.tiles, base, full, sc.scores!.human);
  return { aimMode: ctx.aim, scores: sc.scores!, launch: worldLaunch(full), launchExact: launchExact(ctx, S.tiles, full),
    launchInfo: launchInfo(ctx, full), aim: aimReport(ctx, L, S.tiles, full, !!sc.stage2),
    helper: { launch: worldLaunch(h.launch), launchExact: launchExact(ctx, S.tiles, h.launch), launchInfo: launchInfo(ctx, h.launch),
      score: h.score, given: h.given } };
}

export function bestLaunch(S: Loaded, layout: Layout, o: ScoreOpts): BestLaunchResult {
  const lay = Object.fromEntries(Object.entries(layout).map(([id, p]) => [id, { x: p.x, y: p.y, rot: p.rot }]));
  const r = launchOnly(S.gd, S.town, lay, { ...engineOpts(S, o), noReserve: true, planned: [] });
  const ids = townFromSave(S.town);
  return { aimMode: r.aimMode, asSaved: r.asSaved, best: r.best, launch: worldLaunch(r.launch), launchExact: r.launchExact,
    valuePerHarvest: r.valuePerHarvest, checkAsSaved: checkOut(r.checkAsSaved, ids), checkBest: checkOut(r.checkBest, ids), aim: r.aim };
}

// ---------------------------------------------------------------- search (one per Web Worker)

export interface SearchArgs {
  start: Layout;
  planned: PlannedBuilding[];
  /** iters: a fixed budget of trial moves instead of seconds (phase 2, the planned buildings, gets a third of it); the
   *  same seed then gives the same result on every engine and machine (scripts/engine-check.mjs compares the two). */
  opts: ScoreOpts & { seed: number; seconds: number; iters?: number; startFromEdits?: boolean };
  /** Wall-clock ends (Date.now() ms) set by the page: the main search, and the planned-building search after it. The
   *  search stops on them, so worker start-up and set-up come out of the budget instead of adding to it. */
  endAt?: number;
  planEndAt?: number;
}

/** A Date.now() time on this thread's performance.now() clock (the engine's). */
const onEngineClock = (epochMs: number) => performance.now() + (epochMs - Date.now());

/** planner.optimise_job for one seed: layout.py --seconds S [--plan T --plan-seconds max(5, S/3)] [--no-reserve]
 *  [--start-from the edits]: the search options both engines take (web/engine's search, engine-rs's WebAssembly one). */
export function searchOptions(S: Loaded, a: SearchArgs) {
  const o = a.opts;
  const secs = Math.max(5, Math.min(3600, o.seconds));
  const plan = (o.planned ?? []).filter((t) => t in S.gd.buildings);
  let startFrom;
  if (o.startFromEdits) {
    const { L } = buildLayout(S, a.start, a.planned, o.scaffold ?? []);
    startFrom = { final: L.map((b) => ({ id: b.id, pos: [b.x, b.y, b.rot] as [number, number, number], planned: b.planned })) };
  }
  const budget = o.iters && o.iters > 0
    ? { iters: Math.round(o.iters), planIters: Math.max(1, Math.round(o.iters / 3)) }
    : { seconds: secs, planSeconds: Math.max(5, Math.round(secs / 3)) };
  return { ...engineOpts(S, o), seed: o.seed, ...budget, planned: plan, noReserve: !!o.noReserve, startFrom };
}

export function searchOne(S: Loaded, a: SearchArgs, onProgress: (p: { iters: number; best: number; current: number; elapsedMs: number; phase?: number }) => void,
  signal: { aborted: boolean }): SearchRun {
  // with the page's end times, the aim report (about a second of sensitivity runs) is left out: one search per seed
  // runs here and only the best one's result is used, and the app works out the aim itself (aimView)
  const timed = a.endAt !== undefined;
  return engineSearch(S.gd, S.town, null, {
    ...searchOptions(S, a), signal,
    ...(timed ? { deadline: onEngineClock(a.endAt!), aimReport: false } : {}),
    ...(a.planEndAt !== undefined ? { planDeadline: onEngineClock(a.planEndAt) } : {}),
  }, onProgress);
}

// ---------------------------------------------------------------- buy next

/** One side of the before / after, by the independent check (64 harvests) the gains are measured with. */
function buySide(r: BuyResult): BuySide {
  const rates: BuySide['rates'] = {};
  const rr = r.checkRates ?? r.rates;
  for (const k of ['kGold', 'kWheat', 'kWood', 'kStone'] as const) rates[k] = rr[k] ?? 0;
  const hv = (r.checkRel ?? r.rel).harvest;
  return { value: r.check ?? r.value, rates, harvest: hv ? { collected: { ...hv.collected }, gold: hv.gold, bp: hv.bp } : null,
    launch: { x: r.launch.x, aim: [r.launch.aim[0], r.launch.aim[1]] } };
}

const cellsKey = (c: [number, number][]) => c.map((x) => x.join(',')).sort().join(';');

/** tools/buy_next.py in the worker, with the before / after of every ranked row (and the dismantle options). */
export function buyNextView(S: Loaded, req: BuyNextRequest, progress: (done: number, what: string) => void): BuyNextView {
  const out = engineBuyNext(S.gd, S.town, { aim: req.aim, harvestsPerHour: req.harvestsPerHour, harvestsPerHourSource: req.harvestsPerHourSource,
    goldPerRun: req.goldPerRun ?? null, steps: req.steps ?? 5, progress: (done, _t, what) => progress(done, what) });
  const base = out.baseResult!;
  const before = buySide(base);
  const b0 = new Map(base.town.buildings.map((b) => [b.id, b]));
  const details: Record<string, BuyDetail> = {};
  for (const row of [...out.rows, ...out.dismantle]) {
    const r = out.results?.[row.key];
    if (!r) continue;
    const b1 = new Map(r.town.buildings.map((b) => [b.id, b]));
    let removed: BuyDetail['removed'] = null;
    const added: BuyDetail['added'] = [], upgraded: number[] = [];
    const moves: BuyDetail['moves'] = [];
    for (const [id, b] of b1) {
      const a = b0.get(id);
      if (!a) added.push({ id, type: String(b.type), cells: b.cells as Cell[] });
      else if (cellsKey(a.cells) !== cellsKey(b.cells)) moves.push({ id, type: String(b.type), name: String(b.name), from: a.cells as Cell[], to: b.cells as Cell[] });
      if (a && a.upgrade_lvl !== b.upgrade_lvl) upgraded.push(id);
    }
    for (const [id, a] of b0) if (!b1.has(id)) removed = { id, type: String(a.type), cells: a.cells as Cell[] };
    details[row.key] = { key: row.key, added, moves, removed, upgraded, chunk: row.chunk ?? null, before, after: buySide(r) };
  }
  const baseCells = out.relayout?.used ? Object.fromEntries(base.town.buildings.map((b) => [b.id, b.cells as Cell[]])) : null;
  delete out.results;
  delete out.baseTown;
  delete out.nowTown;
  delete out.baseResult;
  return { out, details, baseCells };
}

export type { Town };
