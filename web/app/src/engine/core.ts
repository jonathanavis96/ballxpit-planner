// What the app's engine does, on engine-rs compiled to WebAssembly (engine-rs/wasm, app.rs), with no adapter and no
// network. Runs in a Web Worker (./engine.worker.ts); ./local.ts is the AppEngine over it. Every shape is the one the
// Python adapter (./adapter.ts over web/app/adapter/adapter.py and tools/planner.py) returns, built the same way, so
// the numbers match `python3 tools/layout.py --report` (it asks engine-rs too). Every number comes from engine-rs; this file builds the layout the editor shows (planner.build_layout) and
// labels what the engine returns. Added on top (only here): the simulated harvest (Evaluation.sim, harvestView,
// aimView, bestLaunch).

import { staffPlanOf, type Leaves, type StaffPlan } from './types';
import type { Engine } from '@ballxpit/engine-wasm';
import type {
  Bld, BuyNextOut, BuyResult, GameData, HarvestCadence, HarvestCheck as EngineCheck, HarvestSummary as EngineHarvestSummary,
  HarvestView, Launch, SearchRun, Town as EngineTown,
} from './engine-types';
import type {
  AimViewResult, BestLaunchResult, BuildingView, BuyOrder, EconInfo, Evaluation, FoundLayout, HarvestCheck, HarvestSummary, HarvestViewResult,
  Layout, MapInfo, Metric, MoveOrder, MoveStep, PlannedBuilding, Ray, RangeBox, Rot, RuleProblem, ScoreOpts, ScoreResult, SimInfo, Town, TypeDef, WorldLaunch,
  BuyDetail, BuyNextRequest, BuyNextView, BuySide, Cell, PlayOut, PlayRow, RerollOut,
} from './types';
import { pyRoundTo } from '../lib/pyround';

const TILE = 1.125;
/** World units -> map units (tile x spans [x, x + 1]), planner._tu. */
const tu = (w: number) => w / TILE + 0.5;

// ---------------------------------------------------------------- loaded save

interface Constants {
  W: Record<string, number>;
  MOVE_COST: number;
  GOAL_SITE_MIN_BP: Record<string, number>;
}

/** One building type's roles (planner._roles) and footprint per rotation, from the engine (typeDefs). */
interface TypeShape { roles: Record<string, unknown>; fp: { cells: Cell[]; w: number; h: number }[] }

export interface Loaded {
  eng: Engine;
  gd: GameData;
  town: EngineTown;
  /** the save's last launch (LastHarvestX / LastHarvestAim), world units */
  launch: Launch;
  /** the purchased tiles, (x + 1024) * 4096 + (y + 1024) */
  tiles: Set<number>;
  /** harvests per hour of play estimated from the save (layout.harvest_cadence, the lifetime average): the default rate */
  cadence: HarvestCadence;
  shapes: Record<string, TypeShape>;
  K: Constants;
}

const DEFAULT_LAUNCH: Launch = { x: 18.98130226135254, aim: [0.9053872227668762, 0.42458686232566833] };

const tkey = (x: number, y: number) => (x + 1024) * 4096 + (y + 1024);

/** The save in `bytes` on the engine `eng` (its town becomes the engine's cached one: setTown). */
export function loadSave(eng: Engine, gd: GameData, bytes: Uint8Array): Loaded {
  let r;
  try {
    // a decoded save (data/fixtures/*.json, tools/decode_save.py's shape) loads too: tests and screenshots use them
    r = bytes[0] === 0x7b ? decodedSave(bytes) : eng.readSaveWithLaunch(bytes);
  } catch (e) {
    throw new Error('This file is not a BALL x PIT save, or it is damaged. Open meta1.yankai from the save folder (Copy folder, under Manual, gives the path). '
      + `Details: ${(e as Error).message}`);
  }
  const launch: Launch = r.launch && r.launch.x ? r.launch : DEFAULT_LAUNCH;
  const town = { ...r.town, last_harvest: launch } as EngineTown;
  eng.setTown(town);
  const tiles = new Set(eng.ownedTiles('').map(([x, y]) => tkey(x, y)));
  return { eng, gd, town, launch, tiles, cadence: eng.harvestCadence(''), shapes: eng.typeDefs(), K: eng.constants() };
}

function decodedSave(bytes: Uint8Array): { town: EngineTown; launch: Launch | null } {
  const town = JSON.parse(new TextDecoder().decode(bytes)) as EngineTown & { last_harvest?: Launch | null };
  if (!Array.isArray(town.buildings) || !Array.isArray(town.chunks)) throw new Error('not a decoded save');
  return { town, launch: town.last_harvest ?? null };
}

/** layout.town_from_save: the save's buildings as the layout's Bld list (scaffold ids as scaffolds). */
export function townFromSave(town: EngineTown, scaffold: Iterable<number> = []): Bld[] {
  const sc = new Set(scaffold);
  return town.buildings.map((b) => ({
    id: b.id, type: String(b.type), x: b.x, y: b.y, rot: b.rotation, lvl: b.upgrade_lvl as number,
    state: sc.has(b.id) ? 'kScaffold' : String(b.state), planned: false,
  }));
}

const fpOf = (S: Loaded, t: string, rot: number) => S.shapes[t].fp[((rot % 4) + 4) % 4];
const cellsOf = (S: Loaded, b: Bld): Cell[] => fpOf(S, b.type, b.rot).cells.map(([a, c]) => [b.x + a, b.y + c]);

// ---------------------------------------------------------------- map (planner.state_payload)

const ROLE_ORDER_HOUSE = 'kHousing';

/** planner.role_of: one display role per building. */
function roleOf(S: Loaded, b: Bld): BuildingView['role'] {
  if (b.state === 'kScaffold') return 'scaffold';
  const ro = S.shapes[b.type].roles as { harvest?: [string, string]; aura?: string; cat?: string };
  if ('resource' in ro) return 'resource';
  if (ro.harvest && ro.harvest[1] === 'workstation') return 'workstation';
  if (ro.aura || 'regrow' in ro) return 'aura';
  if (ro.cat === ROLE_ORDER_HOUSE || S.gd.buildings[b.type].cat === ROLE_ORDER_HOUSE) return 'house';
  return 'wall';
}

function typeDef(S: Loaded, t: string): TypeDef & { range: unknown; build_cost: Record<string, number> } {
  const rec = S.gd.buildings[t];
  const sh = S.shapes[t];
  return {
    name: rec.name ?? t, cat: rec.cat, roles: sh.roles, range: rec.range, build_cost: rec.build_cost ?? {},
    fp: sh.fp.map((f) => ({ cells: f.cells.map((c) => [c[0], c[1]] as [number, number]), w: f.w, h: f.h })),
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

function bldView(S: Loaded, b: Bld): BuildingView {
  const f = fpOf(S, b.type, b.rot);
  return {
    id: b.id, type: b.type, name: S.gd.buildings[b.type].name ?? b.type, x: b.x, y: b.y, rot: (((b.rot % 4) + 4) % 4) as Rot,
    w: f.w, h: f.h, lvl: b.lvl, state: b.state, planned: b.planned, role: roleOf(S, b),
    cells: cellsOf(S, b), card: cardText(S.gd, b.type, b.lvl),
  };
}

export function mapInfo(S: Loaded, scaffold: number[] = []): MapInfo {
  const { gd, town } = S;
  const base = townFromSave(town, scaffold);
  const plannable = Object.keys(gd.buildings)
    .filter((t) => gd.buildings[t].in_game && gd.buildings[t].tile_size && S.shapes[t]?.fp[0].cells.length)
    .sort((a, b) => cmpStr(gd.buildings[a].name ?? a, gd.buildings[b].name ?? b));
  const types = new Set([...base.map((b) => b.type), ...plannable]);
  const tiles = [...S.tiles].map((k) => [Math.floor(k / 4096) - 1024, (k % 4096) - 1024] as [number, number])
    .sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  return {
    grid: [40, 30], tiles,
    chunks: town.chunks.map((c) => ({ cx: c.cx, cy: c.cy, owned: c.purchased })),
    launch: { x: tu(S.launch.x), aim: [S.launch.aim[0], S.launch.aim[1]] },
    defs: Object.fromEntries([...types].map((t) => [t, typeDef(S, t)])),
    plannable: plannable.map((t) => ({ type: t, name: gd.buildings[t].name ?? t, cat: gd.buildings[t].cat })),
    buildings: base.map((b) => bldView(S, b)),
  };
}

const cmpStr = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

// ---------------------------------------------------------------- scoring options

/** The options the engine builds the scoring context from (layout.py's flags; engine-rs ScoreOpts::from_json).
 *  extraChunks is left out: the app scores on the save's own tiles (loadSave). */
function engineOpts(S: Loaded, o: ScoreOpts) {
  return {
    scaffold: o.scaffold, noReserve: o.noReserve,
    lookaheadLevels: o.lookaheadLevels ?? 0, harvestsPerHour: o.harvestsPerHour ?? S.cadence.rate, values: o.values ?? {},
    launch: o.launch ? { x: o.launch.x, aim: o.launch.aim, order: o.launch.order } : S.launch, saveLaunch: S.launch,
    aim: o.aim ?? 'human', oneRun: o.oneRun, wheatTouch: o.wheatTouch, staffTypes: o.staffTypes, harvestRuns: o.harvestRuns, staff: o.staff,
    ...(o.staffing ? { staffing: o.staffing } : {}),
    ...(o.hutAim && Object.keys(o.hutAim).length ? { hutAim: o.hutAim } : {}),
    goal: o.goal ?? 'build', siteMinBp: S.K.GOAL_SITE_MIN_BP[o.goal ?? 'build'],
    // the player's frame rate (state.simFps: the helper's report, or this screen's rate): every simulated harvest runs
    // at it. TODO(fps audit): if the code audit finds the score too sensitive to the frame rate (bounce paths that change
    // between e.g. 144 and 165 fps), score each layout as the mean over several rates around this one (the player's
    // rate and its neighbours, or 60 / 144 / 240 when it is unknown) instead of at one rate.
    fps: o.fps, frameJitter: o.frameJitter, frameDouble: o.frameDouble, frameTriple: o.frameTriple, frameDt: o.frameDt ?? undefined,
    launchSecs: o.launchSecs, offlineSecs: o.offlineSecs,
  };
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

/** One stage's relations as the engine returns them: metrics and reach [[source id, ids]]. */
interface RustRel { metrics: Record<string, unknown>; reach: [number, number[]][] }
/** appEvaluate (engine-rs/wasm/src/app.rs): the scores, ranges, rays, problems and launch of a layout. */
interface AppEval {
  s: number; r1: RustRel; r2: RustRel | null; s0: number; b1: RustRel; sim: boolean; aim: 'human' | 'scripted';
  problems: string[]; moved: number[]; V: Record<string, number>; hourly: Record<string, number>;
  ranges: { id: number; kind: RangeBox['kind']; sub: string | null; centre: [number, number]; r: number }[];
  rays: { from: [number, number]; to: [number, number]; hit: number | 'edge' | null; path: [number, number][]; alt?: boolean }[];
  so?: number; so0?: number; harvest?: { stage1?: EngineHarvestSummary | null; stage2?: EngineHarvestSummary | null } | null;
  launch?: Launch; launchExact?: SimInfo['launchExact']; launchInfo?: SimInfo['launchInfo']; staff?: Record<number, string>;
  staffing?: SimInfo['staffing']; staffingChanges?: SimInfo['staffingChanges']; crew?: string[];
}

const plain = (v: unknown) => (typeof v === 'number' && !Number.isInteger(v) ? pyRoundTo(v, 2) : v);

function summary(s: EngineHarvestSummary | null | undefined): HarvestSummary | null {
  return s ? { ...s, buildings: s.buildings.map((b) => ({ ...b })) } : null;
}

const toRay = (r: AppEval['rays'][number]): Ray => ({
  from: [tu(r.from[0]), tu(r.from[1])], to: [tu(r.to[0]), tu(r.to[1])], hit: r.hit, path: r.path,
  ...(r.alt ? { alt: true } : {}),
});

export function evaluate(S: Loaded, layout: Layout, planned: PlannedBuilding[], o: ScoreOpts): Evaluation {
  const { base, L } = buildLayout(S, layout, planned, o.scaffold ?? []);
  const e: AppEval = S.eng.appEvaluate('', L, base, engineOpts(S, o));
  const { s, s0, sim } = e;
  const r1 = { metrics: e.r1.metrics, reach: new Map(e.r1.reach) };
  const b1 = e.b1;
  // ranges: every harvester, booster and aura, with what it reaches (stage 1, then stage 2's extra sources)
  const reach = new Map(r1.reach);
  if (e.r2) for (const [k, v] of e.r2.reach) if (!reach.has(k)) reach.set(k, v);
  const ranges: RangeBox[] = e.ranges.map(({ id, kind, sub, centre: [sx, sy], r }) => ({
    id, kind, sub, box: [tu(sx - r), tu(sy - r), tu(sx + r), tu(sy + r)], reach: reach.get(id) ?? [], centre: [tu(sx), tu(sy)],
  }));
  // metric rows with their points (adapter.with_points); with the simulated harvest the structural terms are 0
  const V = e.V;
  const perUnit: Record<string, number> = { wheat_h: V.kWheat, wood_h: V.kWood, stone_h: V.kStone, gold_h: V.kGold, xp_h: V.xp, bp_h: V.bp };
  const Wt = S.K.W;
  const siteMin = S.K.GOAL_SITE_MIN_BP[o.goal ?? 'build']; // = the engine's site_min_bp (engineOpts)
  const pick = (m1: Record<string, unknown>, total: number, nMoved: number): ScoreResult => {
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
    metrics.push({ key: 'moved', label: MOVED_LABEL, value: nMoved, points: nMoved ? -nMoved * S.K.MOVE_COST : 0, group: 'structure' });
    return { total, metrics, town: townValue(m1), rules: ruleProblems(m1, siteMin) };
  };
  const info = INFO.map(([k, label]) => ({ key: k, label, now: plain(r1.metrics[k]), save: plain(b1.metrics[k]) }));
  const ev: Evaluation = {
    score: pick(r1.metrics, s, e.moved.length), save: pick(b1.metrics, s0, 0), info, valid: !e.problems.length,
    buildings: L.map((b) => bldView(S, b)), econ: true, hourly: e.hourly,
    relations: { ranges, rays: e.rays.map(toRay), uncovered: [], moved: e.moved, problems: e.problems },
  };
  const reached = new Set<number>();
  for (const r of ranges) if (r.kind === 'harvest') r.reach.forEach((id) => reached.add(id));
  ev.relations.uncovered = ev.buildings.filter((b) => b.role === 'resource' && !b.planned && !reached.has(b.id)).map((b) => b.id);
  if (sim) {
    const both = (a: number, b: number) => (e.aim === 'human' ? { human: a, scripted: b } : { human: b, scripted: a });
    ev.sim = {
      aimMode: e.aim, scores: both(s, e.so!), saveScores: both(s0, e.so0!), launch: worldLaunch(e.launch!),
      launchExact: e.launchExact!, launchInfo: e.launchInfo!,
      harvest: { stage1: summary(e.harvest?.stage1), stage2: summary(e.harvest?.stage2) }, staff: { ...e.staff },
      ...staffPlanOf(e),
    } satisfies SimInfo;
  }
  return ev;
}

/** How the final pick ranks a layout (engine-rs keep.rs): [build sites never reached, character unlocks left open, minus
 *  the check score]; compared in order, lower is better. */
export function assess(S: Loaded, layout: Layout, planned: PlannedBuilding[], o: ScoreOpts): { rank: [number, number, number]; ring?: number; leaves?: Leaves } {
  const { base, L } = buildLayout(S, layout, planned, o.scaffold ?? []);
  const a = S.eng.appAssess('', L, base, engineOpts(S, o));
  return { rank: a.rank, ring: a.ring ?? 0, leaves: a.leaves };
}

/** The order of moves from the save to `layout` (engine-rs order.rs), found within `budgetMs`. */
export function moveOrder(S: Loaded, layout: Layout, budgetMs: number): MoveOrder {
  const { base, L } = buildLayout(S, layout, []);
  const name = new Map(base.map((b) => [b.id, bldView(S, b).name]));
  const r = S.eng.moveOrder('', L, base, budgetMs);
  return { ok: r.ok, steps: r.steps.map((s) => ({ ...s, name: name.get(s.id) ?? '' })) as MoveStep[], shortest: !!r.shortest, ...(r.error ? { error: r.error } : {}) };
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

const worldLaunch = (l: Launch & { order?: string[] }): WorldLaunch => ({ x: l.x, aim: [l.aim[0], l.aim[1]], order: l.order ? [...l.order] : undefined });

// ---------------------------------------------------------------- econ (adapter.econ_info)

export function econ(S: Loaded, o: ScoreOpts): EconInfo {
  const { values, rows, gold_range } = S.eng.appEcon('', engineOpts(S, o));
  return {
    values, rows, gold_range,
    opts: { lookahead_levels: 0, harvests_per_hour: S.cadence.rate, harvests_per_hour_from: S.cadence.from, harvests_per_hour_source: S.cadence.source,
      harvests_in_save: Number(S.town.num_harvests) || 0, play_hours: (Number((S.town.stats ?? {}).PlayTime) || 0) / 3600 },
  };
}

// ---------------------------------------------------------------- simulated-harvest views

function checkOut(c: EngineCheck, L: Bld[]): HarvestCheck {
  const bounces: Record<number, number> = {};
  const took: Record<number, number> = {};
  L.forEach((b, i) => {
    if (c.bounces[i]) bounces[b.id] = c.bounces[i];
    if (c.took[i]) took[b.id] = c.took[i];
  });
  return { collected: c.collected, bp: c.bp, gold: c.gold, bounces, took, hit: c.hit, unreached_wheat: c.unreached_wheat,
    planned: c.planned, runs: c.runs };
}

export function harvestView(S: Loaded, layout: Layout, planned: PlannedBuilding[], o: ScoreOpts, buildAll = false): HarvestViewResult {
  const { base, L } = buildLayout(S, layout, planned, o.scaffold ?? []);
  const v: HarvestView = S.eng.appHarvestView('', L, base, engineOpts(S, o), buildAll, o.replayStock ?? null);
  return {
    launch: worldLaunch(v.launch), launchFrom: [tu(v.launch.x), tu(v.playerY)],
    paths: v.paths.map((p) => ({ ...p, points: p.points.map(([x, y, t]) => [tu(x), tu(y), t] as [number, number, number]) })),
    traced: v.traced, mean: { stage1: summary(v.mean.stage1), stage2: summary(v.mean.stage2) },
    check: { human: checkOut(v.check.human, L), scripted: checkOut(v.check.scripted, L) },
  };
}

export function aimView(S: Loaded, layout: Layout, planned: PlannedBuilding[], o: ScoreOpts): AimViewResult {
  const { base, L } = buildLayout(S, layout, planned, o.scaffold ?? []);
  const r = S.eng.appAimView('', L, base, engineOpts(S, o));
  return { aimMode: r.aimMode, scores: r.scores, launch: worldLaunch(r.launch), launchExact: r.launchExact,
    launchInfo: r.launchInfo, aim: r.aim,
    helper: { launch: worldLaunch(r.helper.launch), launchExact: r.helper.launchExact, launchInfo: r.helper.launchInfo,
      score: r.helper.score, given: r.helper.given } };
}

export function bestLaunch(S: Loaded, layout: Layout, o: ScoreOpts): BestLaunchResult {
  const lay = Object.fromEntries(Object.entries(layout).map(([id, p]) => [id, { x: p.x, y: p.y, rot: p.rot }]));
  const r = S.eng.launchOnly(S.town, lay, { ...engineOpts(S, o), noReserve: true, planned: [] });
  const ids = townFromSave(S.town);
  return { aimMode: r.aimMode, asSaved: r.asSaved, best: r.best, launch: worldLaunch(r.launch), launchExact: r.launchExact,
    valuePerHarvest: r.valuePerHarvest, checkAsSaved: checkOut(r.checkAsSaved, ids), checkBest: checkOut(r.checkBest, ids), aim: r.aim };
}

// ---------------------------------------------------------------- search (one per Web Worker)

export interface SearchArgs {
  start: Layout;
  planned: PlannedBuilding[];
  /** iters: a fixed budget of trial moves instead of seconds (phase 2, the planned buildings, gets a third of it); the
   *  same seed then gives the same result on every machine (scripts/engine-check.mjs). */
  opts: ScoreOpts & { seed: number; seconds: number; iters?: number; startFromEdits?: boolean };
  /** This search's place among the ones run side by side: the one search's k-th seed (engine-rs onesearch.rs, as layout.py
   *  builds its seeds: the win-rate list of zoned, funnel, top-block, pack, Fortress-hub, random and polish starts and the
   *  current layout; ScoreOpts strategySeeds true: the strategy seeds in turn, the Iron Fortress hub, the Gold Mine pocket,
   *  compact stone, the piece table, the current layout, a random layout; off, notes/search-options-off.md). Left out:
   *  the current layout, the usual moves. */
  mix?: number;
  /** The base searches of the run (layout.py --jobs): which seed `mix` is depends on it. */
  mixBase?: number;
  /** Engine options passed on as they are, after every other (engine-rs rounds.rs: a round's clockScale, handover, a round-2
   *  search's startLayout, ownStart, launch, t0, t1, pocket). */
  engine?: Record<string, unknown>;
  /** Wall-clock ends (Date.now() ms) set by the page: the main search, and the planned-building search after it. The
   *  search stops on them, so worker start-up and set-up come out of the budget instead of adding to it. */
  endAt?: number;
  planEndAt?: number;
}

/** planner.optimise_job for one seed: layout.py --seconds S [--plan T --plan-seconds max(5, S/3)] [--no-reserve]
 *  [--start-from the edits]: the search options engine-rs takes. */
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
  return { ...engineOpts(S, o), staffMoves: true, seed: o.seed, ...budget, planned: plan, noReserve: !!o.noReserve, startFrom, mix: a.mix, mixBase: a.mixBase, ...(a.engine ?? {}) };
}

/** What engine-rs rounds.rs says about a search run as `jobs` searches (wasm roundsPlan). */
export interface RoundsPlan { on: boolean; why: string; relay: number[]; cont: number[]; round1: Record<string, Record<string, unknown>>; share: number; iters2?: number | null }
/** The rounds of the search these arguments start, run as `jobs` searches (engine-rs rounds.rs plan_json): auto goes by the
 *  budget asked for (opts.seconds). */
export function roundsPlan(S: Loaded, a: SearchArgs, jobs: number): RoundsPlan {
  return S.eng.roundsPlan('', { ...searchOptions(S, a), budgetSeconds: a.opts.seconds }, jobs);
}
/** Round 2's searches from round 1's hand-over rows (engine-rs rounds.rs next_json). */
export function roundsNext(S: Loaded, req: Parameters<Loaded['eng']['roundsNext']>[0]) {
  return S.eng.roundsNext(req);
}

/** What engine-rs's search reports: `found` (the best layout so far) only when it changed since the last report with it. */
export interface EngineProgress {
  iters: number; best: number; current: number; elapsedMs: number; phase?: number; harvests?: number; changed?: number[];
  found?: Omit<FoundLayout, 'total'>;
  /** how the layout the search started from ranks (assess), known before it starts */
  currentRank?: [number, number, number];
  /** that layout, in the one report sent before the search (no search numbers in it) */
  start?: Omit<FoundLayout, 'total'>;
}

/** What one search gets (the WebAssembly search here, or the helper's native one, `bxp web-search`, with the town): its
 *  options, with the page's end times as seconds from now, and the time past which its reports stop it. */
export function searchRequest(S: Loaded, a: SearchArgs): { town: EngineTown; opts: Record<string, unknown>; hardEnd?: number } {
  let so: Record<string, unknown> = searchOptions(S, a);
  const fixedIters = !!(a.opts.iters && a.opts.iters > 0);
  const hardEnd = fixedIters ? undefined : a.planEndAt ?? a.endAt;
  if (a.endAt !== undefined && !fixedIters) {
    const now = Date.now();
    const left = Math.max(0.05, (a.endAt - now) / 1000);
    so = { ...so, seconds: left, wallSeconds: left, aimReport: false,
      ...(a.planEndAt !== undefined ? { planWallSeconds: Math.max(0.05, (a.planEndAt - now) / 1000) } : {}) };
  }
  return { town: S.town, opts: so, hardEnd };
}

/** One search on engine-rs. With the page's end times the whole call ends on them (wallSeconds: the checks of the best
 *  layout after the search come out of the time too), without the aim report (about a second of sensitivity runs: only
 *  the best seed's result is used and the app works out the aim itself, aimView), and a progress report past the last
 *  end stops it. A fixed trial-move budget (opts.iters) runs in full. */
export function searchOne(S: Loaded, a: SearchArgs, onProgress: (p: EngineProgress) => void):
  SearchRun & { staff?: Record<number, string> } & StaffPlan {
  const { opts: so, hardEnd } = searchRequest(S, a);
  const late = { aborted: false };
  return S.eng.search('', null, { ...so, signal: late }, (p) => {
    onProgress(p as EngineProgress);
    if (hardEnd !== undefined && Date.now() >= hardEnd + 250) late.aborted = true;
  });
}

// ---------------------------------------------------------------- buy next

/** One side of the before / after, by the independent check (64 harvests) the gains are measured with. */
function buySide(r: BuyResult): BuySide {
  const rates: BuySide['rates'] = {};
  const rr = r.checkRates ?? r.rates;
  for (const k of ['kGold', 'kWheat', 'kWood', 'kStone'] as const) rates[k] = rr[k] ?? 0;
  const hv = r.harvest;
  return { value: r.check ?? r.value, rates, harvest: hv ? { collected: { ...hv.collected }, gold: hv.gold, bp: hv.bp } : null,
    launch: { x: r.launch.x, aim: [r.launch.aim[0], r.launch.aim[1]] } };
}

const cellsKey = (c: [number, number][]) => c.map((x) => x.join(',')).sort().join(';');

/** The options Buy next runs with (the same object on the coordinator and every helper worker). */
export function buyOpts(req: BuyNextRequest): Record<string, unknown> {
  return {
    aim: req.aim, harvestsPerHour: req.harvestsPerHour, harvestsPerHourSource: req.harvestsPerHourSource,
    goldPerRun: req.goldPerRun ?? null, steps: req.steps ?? 5, fps: req.fps, frameJitter: req.frameJitter,
    frameDouble: req.frameDouble, frameTriple: req.frameTriple, frameDt: req.frameDt, fast: true,
    // a gain is what the town makes more; the tile rule's penalty (400 a dead tile) steers the layout search, it is no income
    deadPenalty: 0,
    layout: req.layout, launch: req.launch, harvestsPerDay: req.harvestsPerDay ?? null, harvestsPerDaySource: req.harvestsPerDaySource ?? null,
  };
}

/** tools/buy_next.py in the worker (engine-rs buynext.rs), with the before / after of every ranked row (and the
 *  dismantle options). One worker alone; local.ts runs the same job on several (buyNextStart, buyNextDone). */
export function buyNextView(S: Loaded, req: BuyNextRequest, progress: (done: number, what: string) => void): BuyNextView {
  return buyNextViewOf(S, S.eng.buyNext('', buyOpts(req), (done, _t, what) => progress(done, what)));
}

/** The Guild Hall re-rolls worth making per character (engine-rs buynext/reroll.rs), scored as Buy next scores. */
export function reroll(S: Loaded, req: BuyNextRequest & { chars?: string[] }, progress: (done: number, total: number, what: string) => void): RerollOut {
  return S.eng.reroll('', { ...buyOpts(req), chars: req.chars ?? null }, progress) as RerollOut;
}

/** Who to play next, ranked (engine-rs buynext/play.rs), scored as Buy next scores; chars: these characters alone. */
export function playOrder(S: Loaded, req: BuyNextRequest & { chars?: string[] }, progress: (done: number, total: number, what: string) => void): PlayOut {
  return S.eng.playOrder('', { ...buyOpts(req), chars: req.chars ?? null }, progress) as PlayOut;
}

/** The final pick between the searches' bests (engine-rs keep::pick_json, the one rule layout.py's `bxp pick` uses). */
export function pickRows(S: Loaded, req: Parameters<Loaded['eng']['pickRows']>[0]) {
  return S.eng.pickRows(req);
}

/** playOrder's rows from several workers, ranked again (engine-rs buynext/play.rs rank). */
export function rankPlay(S: Loaded, rows: PlayRow[]): PlayRow[] {
  return S.eng.rankPlay(rows) as PlayRow[];
}

/** One step of Buy next as a job (this worker its coordinator): start it (id null) or hand it batch id's results (the
 *  helpers' buyNextTask strings, one by one). {batches: the batches newly out (their JSON: S.eng.buyNextBatch(id)),
 *  log} while it runs, else {view, log}. */
export interface BuyNextStep {
  /** the ranking so far has a new row (buyNextSoFar) */
  row?: boolean;
  batches?: { id: number; phase: string; tasks: { w: number; what: string; buy: boolean }[] }[];
  ahead?: number; purchases?: number;
  log: string[];
  view?: BuyNextView;
}
const stepOf = (S: Loaded, { done, ...r }: ReturnType<Loaded['eng']['buyNextStart']>): BuyNextStep => (done !== undefined ? { ...r, view: buyNextViewOf(S, done) } : r);
export const buyNextStart = (S: Loaded, req: BuyNextRequest): BuyNextStep => stepOf(S, S.eng.buyNextStart('', buyOpts(req)));
/** One task's result (a helper's buyNextTask string; null: it was stopped, its purchase is left out). */
export const buyNextDone = (S: Loaded, id: number, i: number, done: string | null): BuyNextStep =>
  stepOf(S, done === null ? S.eng.buyNextSkip(id, i) : S.eng.buyNextDone(id, i, done));
/** The ranking so far: its rows, or (details) the whole view a stopped run keeps; null before there is one. */
export function buyNextSoFar(S: Loaded, details: boolean): BuyNextView | null {
  const r = S.eng.buyNextSoFar(details);
  if (r === null) return null;
  return details ? buyNextViewOf(S, r) : { out: r.out, details: {}, baseCells: null };
}

/** The time one ranked row's moves may take to order (engine-rs order.rs step_order; a few moves order at once), and
 *  all rows of one view together; an order found is kept by the row's moves, so a view shown again orders nothing. */
const ROW_ORDER_MS = 150;
const VIEW_ORDER_MS = 1500;
const rowOrders = new Map<string, BuyOrder>();

function buyNextViewOf(S: Loaded, raw: unknown): BuyNextView {
  const { out, results, base: baseResult } = raw as { out: BuyNextOut; results: Record<string, BuyResult>; base: BuyResult };
  const before = buySide(baseResult);
  // the rough rows (a fast run's first pass) are measured against their own, rougher base
  const roughBase = results['base:rough'] ? buySide(results['base:rough']) : before;
  const b0 = new Map(baseResult.town.buildings.map((b) => [b.id, b]));
  const details: Record<string, BuyDetail> = {};
  const orderEnd = performance.now() + VIEW_ORDER_MS;
  for (const row of [...out.rows, ...out.dismantle]) {
    const r = results[row.key];
    if (!r) continue;
    const b1 = new Map(r.town.buildings.map((b) => [b.id, b]));
    const removed: BuyDetail['removed'] = [];
    const added: BuyDetail['added'] = [], upgraded: number[] = [];
    const moves: BuyDetail['moves'] = [];
    for (const [id, b] of b1) {
      const a = b0.get(id);
      if (!a) added.push({ id, type: String(b.type), cells: b.cells as Cell[] });
      else if (cellsKey(a.cells) !== cellsKey(b.cells)) moves.push({ id, type: String(b.type), name: String(b.name), from: a.cells as Cell[], to: b.cells as Cell[] });
      if (a && a.upgrade_lvl !== b.upgrade_lvl) upgraded.push(id);
    }
    for (const [id, a] of b0) if (!b1.has(id)) removed.push({ id, type: String(a.type), cells: a.cells as Cell[] });
    // its moves in the game's order, removals and bought land first: engine-rs's, replay-checked (order.rs step_order)
    let order: BuyOrder | null = null;
    if (moves.length) {
      const k = JSON.stringify([row.key, moves.map((m) => [m.id, m.to]), removed.map((x) => x.id), row.chunk ?? null]);
      order = rowOrders.get(k) ?? null;
      const left = orderEnd - performance.now();
      if (!order && left > 0) {
        const o = S.eng.stepOrder(baseResult.town, r.town, Math.min(ROW_ORDER_MS, left));
        order = { ok: o.ok, steps: o.steps as BuyOrder['steps'], error: o.error };
        if (rowOrders.size > 2000) rowOrders.clear();
        rowOrders.set(k, order);
      }
    }
    details[row.key] = { key: row.key, added, moves, removed, upgraded, chunk: row.chunk ?? null, before: row.rough ? roughBase : before, after: buySide(r),
      order };
  }
  // the base's own cells: its layout may be the page's, not the save's the map was made from
  const baseCells = results && baseResult ? Object.fromEntries(baseResult.town.buildings.map((b) => [b.id, b.cells as Cell[]])) : null;
  return { out, details, baseCells };
}

export type { Town };
