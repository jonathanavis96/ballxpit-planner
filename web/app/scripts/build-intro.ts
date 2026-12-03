// Builds src/data/intro.json, the start page's opening animation: a real town's buildings laid out the way a learning
// player might (BEFORE, scripts/novice-town.ts, rebuilt from the seed the plan keeps) and after a plan the real search
// accepted, started from that layout (AFTER), with a traced harvest of each. Positions, footprints and worker paths
// only: no player names, paths or save bytes. A plan without `novice` shows the save's own layout as BEFORE.
//
// The plan comes from tools/layout.py, the search with every rule (resource-tile rule, build first, no pocket: a final
// layout is acceptable only if 0 of 12 simulated harvests trap a worker). scripts/build-intro.sh runs that search and
// then this script; to refresh after a rule or simulator change, run it again:
//   web/app/scripts/build-intro.sh [--seconds 120]
// This script alone rebuilds the scene from the kept plan (scripts/intro-plan.json) with the current simulator:
//   cd web && npx tsx app/scripts/build-intro.ts [--plan PLAN.json] [--dry] [--town-out TOWN.json] [SAVE.json]
// It refuses (exit 1) a plan the search did not accept, a BEFORE or AFTER whose harvests trap a worker (the pocket check,
// engine-rs pocket.rs, the port of tools/layout.py's), or an AFTER whose shown harvest does not beat BEFORE: more bounces,
// and building hits, stone and gold each up by at least MARGIN (src/lib/intro.ts; with a novice BEFORE, otherwise just
// more building hits); exit 3 when the workers cross fewer of the town's tiles than before (they crowd a corner:
// build-intro.sh then searches again); exit 4 when the AFTER harvest leaves a resource tile with stock or a build site
// unfinished (layout.py's search does not aim for that: scripts/intro-clear.sh searches the shown harvest for a plan
// that clears the town).
import { readFileSync, writeFileSync } from 'node:fs';
import { basename, dirname, isAbsolute, join, relative, resolve, sep } from 'node:path';
import { fileURLToPath } from 'node:url';
import { evaluate, harvestView, loadSave, mapInfo, townFromSave } from '../src/engine/core';
import type { Launch, Town as EngineTown } from '../src/engine/engine-types';
import { gd, newEngine } from './engine-node';
import { coverage, MARGIN } from '../src/lib/intro';
import { toReplay } from '../src/lib/replay';
import { NOVICE_SAVE, noviceTown } from './novice-town';
import type { BuildingView, HarvestViewResult, Layout, MapInfo, Rot, ScoreOpts, WorldLaunch } from '../src/engine/types';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const opt = (n: string) => (args.includes(n) ? args[args.indexOf(n) + 1] : undefined);
const planPath = resolve(opt('--plan') ?? join(here, 'intro-plan.json'));
const dry = args.includes('--dry'); // run every check, write nothing

/** The plan as tools/layout.py writes it (plan.json), or the slim copy kept in scripts/intro-plan.json. */
interface PlanFile {
  save?: string;
  final: { id: number; type: string; pos: [number, number, number]; planned: boolean }[];
  launch_exact: { x_world: number; aim: [number, number]; order: string[] };
  staff?: Record<string, string>;
  acceptable?: boolean;
  check_score?: number;
  pocket_text?: string;
  aim_mode?: string;
  goal?: string;
  search?: { harvests_per_hour?: number } & Record<string, unknown>;
  /** BEFORE is scripts/novice-town.ts's town from this seed and attempt (build-intro.sh records them) */
  novice?: { generator?: string; seed: number; attempt: number };
}
const plan = JSON.parse(readFileSync(planPath, 'utf8')) as PlanFile;
// the town: as given, else the save the plan was searched on, else the 3 Dec fixture
const savePath = resolve(args.find((a) => a.endsWith('.json') && a !== opt('--plan') && a !== opt('--town-out')) ?? join(root, plan.save ?? NOVICE_SAVE));
const fail = (m: string): never => { console.error(`build-intro: ${m}`); process.exit(1); };
if (plan.acceptable !== true) fail(`${planPath}: the search did not accept this plan (acceptable: ${plan.acceptable})`);
if (plan.final.some((f) => f.planned)) fail('the plan places buildings the save does not have; the intro shows built ones only');

// the harvests per hour the search assumed (layout.py estimates it from the save's history): it sets the tiles' mean stock
const harvestsPerHour = plan.search?.harvests_per_hour ?? 0.5;
type SaveTown = EngineTown & { last_harvest?: { x: number; aim: [number, number] } };
const saved = JSON.parse(readFileSync(savePath, 'utf8')) as SaveTown;
const novice = plan.novice ? noviceTown(gd, saved, plan.novice.seed, { attempt: plan.novice.attempt, harvestsPerHour }) : null;
if (novice) console.error(`BEFORE: the learning player's town, seed ${novice.seed}, attempt ${novice.attempt}`);
const town = (novice ? novice.town : saved) as SaveTown;
const saveLaunch: Launch = town.last_harvest && town.last_harvest.x
  ? town.last_harvest : { x: 18.98130226135254, aim: [0.9053872227668762, 0.42458686232566833] };
const eng = newEngine();
const S = loadSave(eng, gd, new TextEncoder().encode(JSON.stringify({ ...town, last_harvest: saveLaunch } as EngineTown)));
// --town-out FILE: the town exactly as loaded here (the BEFORE layout and its launch), for `bxp intro-search --save`
if (opt('--town-out')) writeFileSync(resolve(opt('--town-out')!), JSON.stringify({ ...town, last_harvest: saveLaunch }));
const POCKET_SECS = eng.constants().POCKET_SECS as number;

const le = plan.launch_exact;
const launch: WorldLaunch = { x: le.x_world, aim: [le.aim[0], le.aim[1]], order: le.order };
const staff = Object.fromEntries(Object.entries(plan.staff ?? {}).map(([k, v]) => [Number(k), v]));
const after: Layout = Object.fromEntries(plan.final.map((f) => [f.id, { x: f.pos[0], y: f.pos[1], rot: f.pos[2] as Rot }]));
const optsBefore: ScoreOpts = { aim: 'human', harvestsPerHour };
const optsAfter: ScoreOpts = { aim: 'human', harvestsPerHour, launch, staff };

// the pocket check on both layouts (12 harvests over the human aim spread, the tiles' mean stock)
type Pocket = { trapped: number; text: string; runs: number };
const pocketOf = (L: unknown, o: Record<string, unknown>, ln: unknown) =>
  eng.pocketCheck('', L, { aim: 'human', goal: 'build', harvestsPerHour, ...o }, ln, 12, 'human', false) as Pocket;
const base = townFromSave(S.town);
const placed = base.map((b) => (after[b.id] ? { ...b, x: after[b.id].x, y: after[b.id].y, rot: after[b.id].rot } : b));
const pocket = {
  before: pocketOf(base, {}, saveLaunch),
  after: pocketOf(placed, { staff }, { x: launch.x, aim: launch.aim, order: launch.order }),
};
console.error(`pocket check, before: ${pocket.before.text}\npocket check, after: ${pocket.after.text}`);
if (pocket.after.trapped) fail('the planned layout traps a worker (pocket check); search again');
if (novice && pocket.before.trapped) fail('the novice town traps a worker (pocket check): BEFORE must be bad, not broken');

// the harvests the intro plays: the exact launch, the tiles at their typical (mean) stock, as the pocket check
const evBefore = evaluate(S, {}, [], optsBefore);
const evAfter = evaluate(S, after, [], optsAfter);
const hvBefore = harvestView(S, {}, [], { ...optsBefore, replayStock: 'model' });
const hvAfter = harvestView(S, after, [], { ...optsAfter, replayStock: 'model' });

const r3 = (v: number) => Math.round(v * 1000) / 1000;
const slimB = (bs: BuildingView[]) => bs.map((b) => ({ ...b, card: [] as string[] }));

/** Times to 1/10000 s (the page draws at most 120 frames a second): the after harvest's replay is half the bytes. */
const r4 = (v: number) => Math.round(v * 10000) / 10000;

/** The harvest as lib/replay's toReplay reads it, with only what the replay draws. Point and event times are rounded
 *  by the same r4, so a bounce event still meets its path point (toReplay matches them by time; sameHits checks it). */
function slimH(v: HarvestViewResult) {
  const t = v.traced;
  return {
    launchFrom: v.launchFrom.map(r3),
    paths: v.paths.map((p) => ({ char: p.char, end: p.end, points: p.points.map(([x, y, tt]) => [r3(x), r3(y), r4(tt)]) })),
    traced: {
      duration: t.duration, speed: t.speed, stock: t.stock, need: t.need, stockFrom: t.stockFrom,
      events: (t.events ?? []).map(([te, ...rest]) => [r4(te), ...rest]),
      collected: t.collected, gold: t.gold,
    },
  };
}

/** The slim harvest tags the same path points with the same hits as the exact one (no bounce lost or moved). */
function sameHits(v: HarvestViewResult, name: string) {
  const tags = (h: HarvestViewResult) => toReplay(h, null).workers.map((w) => w.path.map((q, i) => (q[3] === null ? '' : `${i}:${q[3]}`)).join());
  const a = tags(v), b = tags(slimH(v) as unknown as HarvestViewResult);
  const bad = a.findIndex((x, i) => x !== b[i]);
  if (bad >= 0) fail(`${name}: rounding the replay's times moves a bounce of worker ${bad}`);
}
sameHits(hvBefore, 'before');
sameHits(hvAfter, 'after');

const shownStay = (v: HarvestViewResult) => Math.max(0, ...eng.pocketSpans(v.paths.map((p) => p.points), null, 2).map((s) => s[0]));
const stay = { before: shownStay(hvBefore), after: shownStay(hvAfter) };
if (stay.after > POCKET_SECS) fail(`the shown harvest keeps a worker in one spot for ${stay.after.toFixed(1)} s`);

const sum = (v: HarvestViewResult) => {
  const bp = (v.traced.events ?? []).reduce((a, e) => a + (e[3] === 2 ? e[4] : 0), 0);
  return { bounces: v.paths.reduce((a, p) => a + Math.max(0, p.points.length - 2), 0), bp, stone: v.traced.collected.kStone ?? 0, gold: v.traced.gold };
};
const sB = sum(hvBefore), sA = sum(hvAfter);
console.error(`shown harvest, before: ${JSON.stringify(sB)}; after: ${JSON.stringify(sA)}`);
if (!(sA.bp > sB.bp)) fail('the planned layout does not earn more build points than BEFORE');
if (!(sA.bounces > sB.bounces)) fail('the planned layout gives fewer bounces than BEFORE');
if (novice) {
  // a clear win over the learning player's town: building hits, stone and gold each up by MARGIN
  for (const k of ['bp', 'stone', 'gold'] as const) {
    if (!(sA[k] >= (1 + MARGIN) * sB[k] && sA[k] > sB[k])) {
      console.error(`build-intro: ${k} ${sA[k]} against ${sB[k]} before: not up by ${MARGIN * 100} %`);
      process.exit(3);
    }
  }
}
// AFTER clears the town in the harvest the page shows (3 Dec: "gathers every resource visible on the screen
// and builds every building visible"): every wheat field, forest and boulder that starts with stock ends empty and
// every build site gets all its points, counted from the replay data as the page plays it (lib/replay replayFrame)
function leftOf(v: HarvestViewResult) {
  const t = v.traced, held = new Map<number, number>(), bp = new Map<number, number>();
  // the tiles that start with stock (one already empty has nothing to gather)
  for (const [id, st] of Object.entries(t.stock ?? {})) if (st.held > 0) held.set(Number(id), st.held);
  for (const [, , id, kind, a] of t.events ?? []) {
    if (typeof id !== 'number') continue;
    if (kind === 1 && held.has(id)) held.set(id, Math.max(0, held.get(id)! - a));
    if (kind === 2) bp.set(id, (bp.get(id) ?? 0) + a);
  }
  const need = Object.entries(t.need ?? {}).map(([id, n]) => [Number(id), n] as const);
  return {
    tiles: held.size, tilesLeft: [...held].filter(([, h]) => h > 0).map(([id]) => id),
    sites: need.length, sitesLeft: need.filter(([id, n]) => (bp.get(id) ?? 0) < n).map(([id]) => id),
  };
}
const left = { before: leftOf(hvBefore), after: leftOf(hvAfter) };
for (const k of ['before', 'after'] as const) {
  const l = left[k];
  console.error(`${k}: ${l.tiles - l.tilesLeft.length} of ${l.tiles} resource tiles emptied, ${l.sites - l.sitesLeft.length} of ${l.sites} build sites finished`
    + (l.tilesLeft.length || l.sitesLeft.length ? ` (left: tiles ${l.tilesLeft.join(', ') || 'none'}; sites ${l.sitesLeft.join(', ') || 'none'})` : ''));
}
if (left.after.tilesLeft.length || left.after.sitesLeft.length) {
  console.error('build-intro: the AFTER harvest leaves resource tiles with stock or build sites unfinished (scripts/intro-clear.sh searches for one that clears them)');
  process.exit(4);
}

// the workers must spread over the town, not crowd one corner: their paths cross at least as many tiles as before
const tilesOwned = mapInfo(S).tiles;
// measured on the paths as written (rounded to 1/1000 tile, as the page and the test read them): bounces sit on tile edges
const cover = { before: coverage(slimH(hvBefore), tilesOwned), after: coverage(slimH(hvAfter), tilesOwned) };
console.error(`tiles the workers cross: before ${cover.before}, after ${cover.after} of ${tilesOwned.length}`);
if (cover.after < cover.before) {
  console.error(`build-intro: the workers cross fewer tiles than before (${cover.after} < ${cover.before}): they crowd one part of the town`);
  process.exit(3);
}

const ids = new Set([...evBefore.buildings, ...evAfter.buildings].map((b) => b.type));
const full: MapInfo = mapInfo(S);
const map: MapInfo = {
  grid: full.grid, tiles: full.tiles, chunks: full.chunks, launch: full.launch,
  defs: Object.fromEntries(Object.entries(full.defs).filter(([k]) => ids.has(k)).map(([k, d]) => [k, { ...d, roles: {} }])),
  plannable: [], buildings: [],
};
const moved = evAfter.buildings.filter((b) => {
  const o = evBefore.buildings.find((x) => x.id === b.id);
  return !o || o.x !== b.x || o.y !== b.y || o.rot !== b.rot;
}).length;

// a path inside the checkout is kept repo-relative; any other (a private save or plan elsewhere) is reduced to its file
// name, so the scene never carries a local directory
const rel = (p: string) => {
  const r = relative(root, p);
  return r && !r.startsWith('..') && !isAbsolute(r) ? r.split(sep).join('/') : basename(p);
};
const out = {
  note: 'Generated by web/app/scripts/build-intro.ts from a decoded save and a plan tools/layout.py accepted: positions and traced harvests only.',
  source: rel(savePath),
  plan: {
    file: rel(planPath), acceptable: plan.acceptable, check_score: plan.check_score, aim: plan.aim_mode, goal: plan.goal,
    search: plan.search ?? null, harvestsPerHour,
    novice: plan.novice ? { generator: 'web/app/scripts/novice-town.ts', seed: plan.novice.seed, attempt: plan.novice.attempt } : null,
    pocket: { before: pocket.before.trapped, after: pocket.after.trapped, runs: pocket.after.runs },
  },
  stock: 'model',
  moved,
  map,
  before: { buildings: slimB(evBefore.buildings), harvest: slimH(hvBefore), launch: { x: saveLaunch.x, aim: saveLaunch.aim } },
  after: { buildings: slimB(evAfter.buildings), harvest: slimH(hvAfter), launch },
};
const file = join(here, '../src/data/intro.json');
if (dry) { console.error('dry run: every check passed; nothing written'); process.exit(0); }
writeFileSync(file, JSON.stringify(out));
console.error(`moved ${moved}; longest stay in one spot: before ${stay.before.toFixed(1)} s, after ${stay.after.toFixed(1)} s`);
console.error(`wrote ${file} (${(JSON.stringify(out).length / 1024).toFixed(0)} KB)`);
