// The opening animation's clock and moves (components/Intro.tsx): when each scene starts, and where every moved
// building is drawn part way through the move scene.
import type { BuildingView, HarvestViewResult, MapInfo } from '../engine';
import type { Replay } from './replay';
import { centre, type Pose } from './scene';

/** A launch in world units: the lift's x, the aim vector and the worker order. */
export interface IntroLaunch { x: number; aim: [number, number]; order?: string[] }

export interface IntroData {
  moved: number;
  map: MapInfo;
  /** the decoded save the town comes from (data/fixtures/...) */
  source?: string;
  /** the plan tools/layout.py accepted, and the pocket check's trapped runs on both layouts */
  plan?: {
    acceptable: boolean; harvestsPerHour?: number; pocket: { before: number; after: number; runs: number };
    /** BEFORE is a learning player's layout of the town's buildings (web/app/scripts/novice-town.ts) */
    novice?: { seed: number; attempt: number } | null;
  };
  before: { buildings: BuildingView[]; harvest: HarvestViewResult; launch?: IntroLaunch };
  after: { buildings: BuildingView[]; harvest: HarvestViewResult; launch?: IntroLaunch };
}

/** How much of the town a shown harvest's workers cross: the owned tiles their paths pass through (map units, tile x
 *  spans [x, x + 1]), sampled every 1/8 tile along each leg; a sample within 0.05 tile of an edge counts for neither
 *  side (bounces sit on edges). A layout that keeps the workers in one corner or one strip covers few. */
export function coverage(h: Pick<HarvestViewResult, 'paths'>, tiles: [number, number][]): number {
  const own = new Set(tiles.map(([x, y]) => `${x},${y}`));
  const seen = new Set<string>();
  const inner = (v: number) => { const f = v - Math.floor(v); return f > 0.05 && f < 0.95; };
  for (const p of h.paths) {
    for (let i = 1; i < p.points.length; i++) {
      const [x0, y0] = p.points[i - 1], [x1, y1] = p.points[i];
      const n = Math.max(1, Math.floor(Math.max(Math.abs(x1 - x0), Math.abs(y1 - y0)) * 8));
      for (let k = 0; k <= n; k++) {
        const x = x0 + ((x1 - x0) * k) / n, y = y0 + ((y1 - y0) * k) / n;
        const key = `${Math.floor(x)},${Math.floor(y)}`;
        if (inner(x) && inner(y) && own.has(key)) seen.add(key);
      }
    }
  }
  return seen.size;
}

/** What one shown harvest did, from its replay's last frame (lib/replay replayFrame: bounces and got). */
export interface Totals { bounces: number; bp: number; kWheat: number; kWood: number; kStone: number; kGold: number }
export const RESOURCES = ['kWheat', 'kWood', 'kStone', 'kGold'] as const;
const RES_WORD: Record<(typeof RESOURCES)[number], string> = { kWheat: 'wheat', kWood: 'wood', kStone: 'stone', kGold: 'gold' };
export const totals = (f: { bounces: number; got: Record<string, number> }): Totals => ({
  bounces: f.bounces, bp: f.got.bp ?? 0, kWheat: f.got.kWheat ?? 0, kWood: f.got.kWood ?? 0, kStone: f.got.kStone ?? 0, kGold: f.got.kGold ?? 0,
});
/** How clearly AFTER must beat the learning player's town (BEFORE) on the shown harvest: building hits, stone and gold
 *  each at least 20 % more (build-intro.ts refuses a plan below it, intro.test.ts checks the shipped data). */
export const MARGIN = 0.2;

/** The resources the new layout's harvest brings in more of. */
export const gains = (b: Totals, a: Totals) => RESOURCES.filter((r) => a[r] > b[r]);

/** The before scene's line for a learning player's town: its habits and what its harvest got, in its own numbers. */
export function beforeLine(b: Totals): string {
  const hits = b.bp === 1 ? 'hit' : 'hits';
  return `Each kind in its own block, houses wherever they fit: ${b.bp} building ${hits}, ${b.kStone} stone, ${b.kGold} gold.`;
}

/** The after scene's line: what the new layout does better on this harvest, in its own numbers. Only gains are named;
 *  the build points lead (every build site must be reached: the search's build-first rule). */
export function afterLine(b: Totals, a: Totals): string {
  const hits = (n: number) => `${n} building ${n === 1 ? 'hit' : 'hits'}`;
  const parts = [`${hits(a.bp)} instead of ${b.bp}`, ...gains(b, a).map((r) => `${a[r]} ${RES_WORD[r]} instead of ${b[r]}`)];
  return `The workers spread over the town: ${parts.join(', ')}.`;
}

/** The intro map's width over its height (MapView, compact: the land's columns plus 0.35 + 0.35 of margin over its rows
 *  plus 0.3 + 0.9), for the bundled town. The start page reserves the map's box from it before intro.json arrives, so
 *  nothing moves when it does; introSize.test.ts checks it against the data. */
export const INTRO_AR = 18.7 / 20.2;

/** Replay speed in the intro: a 14 s harvest plays in about 6 s. */
export const RATE = 2.4;
export const MOVE = 4.2;
export const HOLD = 2.6;

export interface Timeline { a: number; b: number; c: number; d: number; total: number }
export function timeline(before: Replay, after: Replay): Timeline {
  const a = before.duration / RATE + 0.6;
  const b = a + MOVE;
  const c = b + after.duration / RATE + 0.6;
  return { a, b, c, d: c + HOLD, total: c + HOLD };
}

/** Each moved building's share of the move scene: about 20 % of the town in the air at once (0.42 put 40 of 96 up
 *  together, too many bitmaps turning each frame for a phone without a GPU canvas: 4 Dec, 50-110 ms frames at 4x). */
export const SPAN = 0.2;
const ease = (x: number) => (x <= 0 ? 0 : x >= 1 ? 1 : x < 0.5 ? 2 * x * x : 1 - (-2 * x + 2) ** 2 / 2);

/** Every moved building slides (lifted, turning) from where it stood to where the plan puts it, a few at a time. */
export function movePoses(before: BuildingView[], after: BuildingView[], u: number): { buildings: BuildingView[]; poses: Map<number, Pose> } {
  if (u >= 1) return { buildings: after, poses: new Map() };
  const to = new Map(after.map((b) => [b.id, b]));
  const moving = before.filter((b) => { const a = to.get(b.id); return a && (a.x !== b.x || a.y !== b.y || a.rot !== b.rot); });
  const order = new Map(moving.map((b, i) => [b.id, i]));
  const poses = new Map<number, Pose>();
  const n = Math.max(1, moving.length);
  const span = SPAN; // each building's share of the move scene
  const buildings = before.map((b) => {
    const i = order.get(b.id);
    if (i == null) return b;
    const a = to.get(b.id)!;
    const e = ease((u - (i / n) * (1 - span)) / span);
    if (e >= 1) return a; // landed: its own footprint and turn at the new spot
    if (e > 0) {
      const [bx, by] = centre(b.cells), [ax, ay] = centre(a.cells);
      const turn = (((a.rot - b.rot) % 4) + 4) % 4;
      poses.set(b.id, { dx: (ax - bx) * e, dy: (ay - by) * e, angle: (turn === 3 ? -90 : turn * 90) * e, lift: Math.sin(Math.PI * e) });
    }
    return b;
  });
  return { buildings, poses };
}

/** The scene at intro time t: 0 BEFORE's harvest, 1 the move, 2 AFTER's harvest, 3 the before/after still. */
export const sceneAt = (T: Timeline, t: number): 0 | 1 | 2 | 3 => (t < T.a ? 0 : t < T.b ? 1 : t < T.c ? 2 : 3);

/** Where a moved building stands at share u of the move scene (movePoses' clock): its pose drawn on its BEFORE cells,
 *  and whether it has landed (movePoses then draws it on its new cells instead). A landed building's pose is the full
 *  slide and turn, set down (no lift): the intro draws that until the map is drawn again with the new cells. */
export interface MoveStep { id: number; from: BuildingView; to: BuildingView; i: number }
export function moveSteps(before: BuildingView[], after: BuildingView[]): MoveStep[] {
  const to = new Map(after.map((b) => [b.id, b]));
  const moving = before.filter((b) => { const a = to.get(b.id); return a && (a.x !== b.x || a.y !== b.y || a.rot !== b.rot); });
  return moving.map((b, i) => ({ id: b.id, from: b, to: to.get(b.id)!, i }));
}
/** A moved building's progress at share u of the move scene: 0 before it lifts, 1 once landed (movePoses' formula). */
export function moveShare(step: MoveStep, n: number, u: number): number {
  if (u >= 1) return 1;
  return ease((u - (step.i / Math.max(1, n)) * (1 - SPAN)) / SPAN);
}
export function poseOf(step: MoveStep, e: number): Pose {
  const [bx, by] = centre(step.from.cells), [ax, ay] = centre(step.to.cells);
  const turn = (((step.to.rot - step.from.rot) % 4) + 4) % 4;
  const k = Math.min(1, Math.max(0, e));
  return { dx: (ax - bx) * k, dy: (ay - by) * k, angle: (turn === 3 ? -90 : turn * 90) * k, lift: k >= 1 ? 0 : Math.sin(Math.PI * k) };
}

/** What a shown harvest cleared (replayFrame's stock and built shares): the wheat fields, forests and boulders with
 *  stock and how many end empty, the build sites and how many end finished. */
export interface Cleared { tiles: number; empty: number; sites: number; done: number }
type StockBuilt = { layers: { stock?: Map<number, number>; built?: Map<number, number> } };
/** What a harvest cleared, from its first and last frames: the tiles that start with stock (a tile already empty has
 *  nothing to gather) and how many of them end empty; the sites unfinished at the start and how many end finished. */
export function cleared(first: StockBuilt, last: StockBuilt): Cleared {
  const tiles = [...(first.layers.stock ?? [])].filter(([, v]) => v > 1e-9).map(([id]) => id);
  const sites = [...(first.layers.built ?? [])].filter(([, v]) => v < 1 - 1e-9).map(([id]) => id);
  const end = (m: Map<number, number> | undefined, id: number, v0: number) => m?.get(id) ?? v0;
  return {
    tiles: tiles.length, empty: tiles.filter((id) => end(last.layers.stock, id, 1) <= 1e-9).length,
    sites: sites.length, done: sites.filter((id) => end(last.layers.built, id, 0) >= 1 - 1e-9).length,
  };
}
/** The still's line on what each harvest cleared: every field, forest and boulder and every site when it did. */
export function clearedLine(b: Cleared, a: Cleared): string {
  const sites = (c: Cleared) => `${c.done} of ${c.sites} building ${c.sites === 1 ? 'site' : 'sites'} finished`;
  const all = a.empty === a.tiles && a.done === a.sites;
  const after = all
    ? `every field, forest and boulder emptied and every building site finished`
    : `${a.empty} of ${a.tiles} fields, forests and boulders emptied, ${sites(a)}`;
  return `Before: ${b.empty} of ${b.tiles} fields, forests and boulders emptied, ${sites(b)}. After: ${after}.`;
}
