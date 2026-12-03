/**
 * Buy next: one ranked list of what to buy for the town (new buildings, upgrades, land) and in what order. A port of
 * tools/buy_next.py (the docstring there explains every rule); tools/parity_check.py buynext checks the two equal.
 *
 * Every candidate is scored on a copy of the save with the purchase made (built, staffed, levelled, land bought), by
 * the layout score (src/score.ts relations: the economy model plus the simulated harvest in the chosen aim mode), at
 * values derived from the real save and held fixed. New buildings are tried at every spot, making room by moving up to
 * MAX_DISPLACE one-tile buildings aside; the best spots get a small launch re-tune and a pocket check.
 */
import type { GameData, Launch, ResourceMap, Town, TownBuilding, TownChar } from "../types.js";
import { GOAL_SITE_MIN_BP, type Goal, ratesPerHour, RES_NAME, type Values, type ValuesWhy } from "./economy.js";
import { atan2, cos, radians, sin } from "./fdlibm.js";
import { type Bld, distinctRots, footprint, inRange, roles, tkey } from "./geometry.js";
import { aimLaunches, BOTTOM, crewFromSave, EXCLUDED_WORKSTATIONS, Field, pack, run as runHarvest, sampleStock, townBonuses } from "./harvest.js";
import { pyFmtF } from "./py.js";
import { makeScorer, screenOf } from "./layout.js";
import { makeCtx, relations, type Rel, type ScoreCtx, values } from "./score.js";
import { anneal } from "./search.js";
import { AIM_MAX_DEG, AIM_MIN_DEG, availableChar, CHECK_RUNS, fullLaunch, launchMove, launchRange, pickStaff, stageCrew, stockModel } from "./sim.js";
import { canUpgrade, nextCost } from "./upgrades.js";
import { DEFAULT_LAUNCH, TILE } from "./decode.js";

export const CHUNK_W = 8, CHUNK_H = 6, GRID_CHUNKS = 5;
export const NEW_ID = 5000;
export const MAX_DISPLACE = 3;
export const SCREEN_RUNS = 3;
export const SCREEN_KEEP = 6;
export const TOP_TUNE = 2;
export const TUNE_DX = [-0.25, 0.0, 0.25];
export const TUNE_DA = [-2.0, 0.0, 2.0];
export const MIN_GAIN = 0.5;
export const BUNDLE_TYPES = 3;
export const POOL = 6;
export const RES4 = ["kGold", "kWheat", "kWood", "kStone"] as const;
export const POCKET_BOX = 2 * TILE;
export const POCKET_SECS = 4.0;

export interface BuyNextOpts {
  aim?: "human" | "scripted";
  harvestsPerHour: number;
  harvestsPerHourSource?: string;
  goal?: Goal;
  /** The gold a run pays, for the income (affordability and the order) instead of total gold ever / battles (the
   *  web app's "Gold per run" setting; tools/buy_next.py --gold-per-run). The values stay derived from the save. */
  goldPerRun?: number | null;
  /** The base purchases are weighed on: undefined: re-lay the town out first (the layout search, RELAYOUT_SEEDS x
   *  RELAYOUT_ITERS trial moves); a found re-layout (tools/buy_next.py --relayout-out); null: the town as it stands. */
  relayout?: RelayoutFound | null;
  steps?: number;
  log?: (m: string) => void;
  /** Called after each candidate is scored (for a progress bar): done, total so far. */
  progress?: (done: number, total: number, what: string) => void;
}

export interface Move { id: number; type: string; name: string; from: [number, number, number]; to: [number, number, number] }

export interface BuyRow {
  key: string;
  kind: "upgrade" | "build" | "land" | "bundle";
  type: string | null;
  name: string;
  label?: string;
  id?: number;
  level?: number;
  at?: [number, number];
  chunk?: [number, number] | null;
  cost: ResourceMap;
  cost_ge?: number;
  unlock?: boolean;
  build_points?: number | null;
  staff?: string | null;
  staff_loss_h?: number;
  staff_table?: [string, number][];
  place?: [number, number, number];
  moves?: Move[];
  dismantled?: { id: number; type: string } | null;
  spots?: number;
  bounces?: number | null;
  value?: number;
  gain_h?: number;
  /** The gain on the runs the spot was picked with (biased up by the pick; gain_h is the independent check's). */
  screen_gain_h?: number;
  rates_delta?: Record<string, number>;
  payback_h?: number | null;
  launch?: [number, [number, number]];
  trapped?: number | null;
  afford_now?: boolean;
  afford_harvests?: number | null;
  wait_h?: number | null;
  short?: Record<string, number>;
  why?: string;
  skip?: string;
  /** Not valued by the economy model (combat and stat buildings): listed with its card text, never scored. */
  unvalued?: boolean;
  /** The card text of the level it builds or reaches (cards.card_text). */
  text?: string[];
  /** A harvester bundle: tiles added (0: its tiles in range upgraded), their spots, what it is made of. */
  tiles_added?: number;
  places?: [number, number, number, number][];
  parts?: string[];
  upgraded?: number[];
  tile_type?: string;
}

export interface BuyStep {
  step: number; key: string; label: string; cost: ResourceMap; gain_h: number; payback_h: number | null; wait_h: number;
  harvests: number | null; at_h: number; why: string; stock_after: Record<string, number>; value_after: number;
  place: [number, number, number] | null; places: [number, number, number, number][] | null; moves: Move[] | null; staff: string | null;
  chunk: [number, number] | null;
  /** The other candidates scored at this step (the town after the steps before it). */
  also: { key: string; label: string; gain_h: number; payback_h: number | null; wait_h: number | null }[];
}

/** Before / after of one candidate, for the app's detail view. */
export interface BuyResult {
  town: Town;
  launch: Launch;
  value: number;
  rates: Record<string, number>;
  rel: Rel;
  trapped: number | null;
  /** The independent check (64 harvests, seed 7) of the same town and launch: what gains are measured with. */
  check?: number;
  checkRates?: Record<string, number>;
  checkRel?: Rel;
}

export interface BuyNextOut {
  aim: string; goal: string; harvests_per_hour: number; harvests_per_hour_source: string;
  values: Record<string, number>; market: boolean; stock: Record<string, number>; income_h: Record<string, number>;
  run_gold_h: number;
  base: { value: number; rates: Record<string, number>; launch: [number, [number, number]]; trapped: number };
  /** The town as it stands (the base is its re-layout when one is used). */
  now: { value: number; rates: Record<string, number>; launch: [number, [number, number]]; trapped: number };
  relayout: RelayoutInfo | null;
  rows: BuyRow[]; dismantle: BuyRow[]; unvalued: BuyRow[]; unranked: BuyRow[]; order: BuyStep[];
  /** Per harvester of the town now: saturated (its tiles drawn as fast as they regrow) or not. */
  harvesters: Harvester[];
  seconds: number;
  /** Not in the Python JSON: the towns behind the rows (by key) and the town now, for before/after views. */
  results?: Record<string, BuyResult>;
  /** The base every row is scored on (its re-layout when one is used): baseResult.town. */
  baseTown?: Town;
  /** The town as it stands (baseResult is the base: its re-layout when one is used). */
  nowTown?: Town;
  baseResult?: BuyResult;
}

interface State { vs: Town; launch: Launch; value: number; rates: Record<string, number>; rel: Rel; trapped: number;
  check: number; checkRates: Record<string, number>; checkRel: Rel }

/** The fixed context (tools/buy_next.py G). */
interface G {
  gd: GameData;
  V: Values;
  why: ValuesWhy;
  hph: number;
  aim: "human" | "scripted";
  goal: Goal;
  runGoldH: number;
  pocket0: number;
  opts: Parameters<typeof makeCtx>[2];
  ctxs: WeakMap<Town, ScoreCtx>;
  results: Map<string, BuyResult>;
  progress?: BuyNextOpts["progress"];
  done: number;
}

const str = (v: unknown) => String(v);

// ---------------------------------------------------------------- the virtual save

export function clone(town: Town): Town {
  return {
    ...town,
    buildings: town.buildings.map((b) => ({ ...b })),
    chars: town.chars.map((c) => ({ ...c })),
    chunks: town.chunks.map((c) => ({ ...c })),
    char_worker_order: [...(town.char_worker_order ?? [])],
    resources: { ...town.resources },
  };
}

function setPos(gd: GameData, sb: TownBuilding, x: number, y: number, rot: number): void {
  const fp = footprint(gd, str(sb.type), rot);
  sb.x = x; sb.y = y; sb.rotation = rot; sb.w = fp.w; sb.h = fp.h;
  sb.cells = fp.cells.map(([a, b]) => [x + a, y + b]);
  sb.world = [(x + (fp.w - 1) / 2) * TILE, (y + (fp.h - 1) / 2) * TILE];
}

function addBuilding(gd: GameData, vs: Town, t: string, bid: number, x: number, y: number, rot: number, staff: string | null): TownBuilding {
  const d = gd.buildings[t];
  const sb: TownBuilding = {
    id: bid, type: t, name: d.name ?? t, cat: d.cat ?? undefined, x, y, w: 1, h: 1, world: [0, 0], rotation: rot,
    upgrade_lvl: 0, upgrade_pts: 0, state: "kNormal", held_resources: {}, worker_char: staff, cells: [],
  };
  setPos(gd, sb, x, y, rot);
  vs.buildings.push(sb);
  const chars = new Map(vs.chars.map((c) => [str(c.type), c]));
  if (staff) {
    const c = chars.get(staff)!;
    c.state = "kWorking"; c.worker_building_id = bid; c.worker_building_type = t;
  }
  const hc = d.houses_char;
  if (d.cat === "kHousing" && hc) {
    let c = chars.get(hc);
    if (!c) {
      c = { type: hc, name: hc, unlocked: false, lvl: 0, cur_xp: 0, num_battles: 0, state: "kIdle", worker_building_id: null,
        worker_building_type: null, harvest_upgrades: {}, bonus_stats: {}, num_times_rerolled: 0 } as TownChar;
      vs.chars.push(c);
    }
    if (!c.unlocked) {
      c.unlocked = true; c.lvl = 0; c.state = "kIdle";
      if (!vs.char_worker_order.map(str).includes(hc)) vs.char_worker_order.push(hc);
    }
  }
  return sb;
}

const ck = (c: readonly [number, number]) => `${c[0]},${c[1]}`;

export function ownedChunks(vs: Town): Set<string> {
  return new Set(vs.chunks.filter((c) => c.purchased).map((c) => ck([c.cx, c.cy])));
}

/** BaseGridMgr.IsValidExpansionTgt: inside the 5 x 5 grid, not owned, next to an owned chunk; in (cy, cx) order. */
export function buyableChunks(vs: Town): [number, number][] {
  const own = ownedChunks(vs);
  const out = new Map<string, [number, number]>();
  for (const c of vs.chunks) {
    if (!c.purchased) continue;
    for (const n of [[c.cx + 1, c.cy], [c.cx - 1, c.cy], [c.cx, c.cy + 1], [c.cx, c.cy - 1]] as [number, number][]) {
      if (n[0] >= 0 && n[0] < GRID_CHUNKS && n[1] >= 0 && n[1] < GRID_CHUNKS && !own.has(ck(n))) out.set(ck(n), n);
    }
  }
  return [...out.values()].sort((a, b) => a[1] - b[1] || a[0] - b[0]);
}

/** BaseGridMgr.GetExpansionCost: (MetaSaveData.GetNumPurchasedChunks() + 1) x 100 gold, from the save in hand. */
export function chunkPrice(vs: Pick<Town, "chunks">): number {
  return (vs.chunks.filter((c) => c.purchased).length + 1) * 100;
}

function chunkCells(c: [number, number]): Set<number> {
  const out = new Set<number>();
  for (let y = c[1] * CHUNK_H; y < c[1] * CHUNK_H + CHUNK_H; y++)
    for (let x = c[0] * CHUNK_W; x < c[0] * CHUNK_W + CHUNK_W; x++) out.add(tkey(x, y));
  return out;
}

function buyChunk(vs: Town, c: [number, number]): void {
  for (const ch of vs.chunks) if (ch.cx === c[0] && ch.cy === c[1]) ch.purchased = true;
}

// ---------------------------------------------------------------- scoring

function ctxOf(g: G, vs: Town): ScoreCtx {
  let ctx = g.ctxs.get(vs);
  if (!ctx) {
    ctx = makeCtx(g.gd, vs, g.opts);
    ctx.cache.set("v", { V: g.V, why: g.why });
    g.ctxs.set(vs, ctx);
  }
  return ctx;
}

function layoutOf(vs: Town): Bld[] {
  return vs.buildings.map((b) => ({ id: b.id, type: str(b.type), x: b.x, y: b.y, rot: b.rotation ?? 0, lvl: (b.upgrade_lvl as number) ?? 0,
    state: str(b.state), planned: false }));
}

function tilesOf(vs: Town): Set<number> {
  const out = new Set<number>();
  for (const c of vs.chunks) if (c.purchased) for (const k of chunkCells([c.cx, c.cy])) out.add(k);
  return out;
}

function fitLaunch(vs: Town, launch: Launch): Launch {
  const order = (vs.char_worker_order ?? []).map(str);
  const cur = (launch.order ?? []).filter((c) => order.includes(c));
  return { x: launch.x, aim: [launch.aim[0], launch.aim[1]], order: [...cur, ...order.filter((c) => !cur.includes(c))] };
}

/** runs_as: score with other simulated-harvest options for the duration of fn (the harvest cache keys on them). */
function withRuns<T>(ctx: ScoreCtx, patch: { harvest_runs?: number; scripted_runs?: number; checkRuns?: number }, fn: () => T): T {
  const saved = ctx.opts, savedCheck = ctx.checkRuns;
  if (patch.checkRuns) ctx.checkRuns = patch.checkRuns;
  else ctx.opts = { ...saved, harvest_runs: patch.harvest_runs!, scripted_runs: patch.scripted_runs! };
  try {
    return fn();
  } finally {
    ctx.opts = saved;
    ctx.checkRuns = savedCheck;
  }
}

function evaluate(g: G, vs: Town, launch: Launch): { v: number; rates: Record<string, number>; rel: Rel } {
  const ctx = ctxOf(g, vs);
  if (!ctx.cache.has("v")) ctx.cache.set("v", { V: g.V, why: g.why });
  const r = relations(ctx, layoutOf(vs), tilesOf(vs), false, undefined, fitLaunch(vs, launch));
  return { v: r.metrics.value as number, rates: ratesPerHour(r.economy, g.hph), rel: r };
}

function tune(g: G, vs: Town, launch0: Launch, byCheck = false): { launch: Launch; v: number; rates: Record<string, number>; rel: Rel } {
  const ev = byCheck ? check : evaluate;
  const tiles = tilesOf(vs);
  const xr = launchRange(tiles);
  const launch = fitLaunch(vs, launch0);
  const e0 = ev(g, vs, launch);
  let best = { launch, v: e0.v, rates: e0.rates, rel: e0.rel };
  const a0 = atan2(launch.aim[1], launch.aim[0]);
  const lo = radians(AIM_MIN_DEG), hi = radians(AIM_MAX_DEG);
  for (const dx of TUNE_DX) {
    for (const da of TUNE_DA) {
      if (dx === 0.0 && da === 0.0) continue;
      const a = Math.min(Math.max(a0 + radians(da), lo), hi);
      const x = Math.min(Math.max(launch.x + dx * TILE, xr[0]), xr[1]);
      const ln: Launch = { x, aim: [cos(a), sin(a)], order: launch.order };
      const e = ev(g, vs, ln);
      if (e.v > best.v) best = { launch: ln, v: e.v, rates: e.rates, rel: e.rel };
    }
  }
  return best;
}

/** buy_next.check: the independent check's value, rates and relations (64 harvests, seed 7). */
function check(g: G, vs: Town, launch: Launch): { v: number; rates: Record<string, number>; rel: Rel } {
  return withRuns(ctxOf(g, vs), { checkRuns: CHECK_RUNS }, () => evaluate(g, vs, launch));
}

/** harvest_sim.pocket_spans: per worker [secs, t0, t1, shapes] of the longest stretch inside a box x box square. */
export function pocketSpans(at: [number, number, number, number, number][], nw: number, box = POCKET_BOX): [number, number, number, number[]][] {
  const pts: [number, number, number, number][][] = Array.from({ length: nw }, () => []);
  for (const [t, w, s, x, y] of at) pts[w].push([t, x, y, s]);
  const out: [number, number, number, number[]][] = [];
  for (const p of pts) {
    let best: [number, number, number, number[]] = [0.0, 0.0, 0.0, []];
    // monotonic deques (arrays with a head index): min x, max x, min y, max y
    const qs: { q: number[]; h: number; key: 1 | 2; low: boolean }[] = [
      { q: [], h: 0, key: 1, low: true }, { q: [], h: 0, key: 1, low: false }, { q: [], h: 0, key: 2, low: true }, { q: [], h: 0, key: 2, low: false }];
    let i = 0;
    for (let j = 0; j < p.length; j++) {
      for (const d of qs) {
        while (d.q.length > d.h && (d.low ? p[d.q[d.q.length - 1]][d.key] >= p[j][d.key] : p[d.q[d.q.length - 1]][d.key] <= p[j][d.key])) d.q.pop();
        d.q.push(j);
      }
      while (p[qs[1].q[qs[1].h]][1] - p[qs[0].q[qs[0].h]][1] > box || p[qs[3].q[qs[3].h]][2] - p[qs[2].q[qs[2].h]][2] > box) {
        i++;
        for (const d of qs) while (d.q.length > d.h && d.q[d.h] < i) d.h++;
      }
      if (p[j][0] - p[i][0] > best[0]) {
        const shapes = [...new Set(p.slice(i, j + 1).map((e) => e[3]))].sort((a, b) => a - b);
        best = [p[j][0] - p[i][0], p[i][0], p[j][0], shapes];
      }
    }
    out.push(best);
  }
  return out;
}

/** layout.pocket_check's count: of `runs` simulated harvests (the aim mode's spread, seed 11, the tiles' mean stock),
 *  how many trap a worker inside a 2 x 2 tile box for more than POCKET_SECS. */
export function pocketTrapped(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch0: Launch, runs = 12): number {
  const stage = L.map(() => true);
  const bmask = new Uint32Array(Math.max(1, (L.length + 31) >>> 5));
  L.forEach((_, i) => { bmask[i >>> 5] |= 1 << (i & 31); });
  const f = new Field(ctx.gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const [ce, sm] = townBonuses(ctx.gd, L, stage);
  const launch = fullLaunch(ctx.town, launch0);
  const crew = stageCrew(ctx, L, bmask, launch);
  const stock = sampleStock(stockModel(ctx, L, tiles, false));
  const P = pack(f, crew, stock, ce, sm);
  let trapped = 0;
  aimLaunches([launch.x, launch.aim], runs, ctx.aim, 11).forEach(([lx, [ax, ay]], k) => {
    const at: [number, number, number, number, number][] = [];
    runHarvest(P, lx, ax, ay, k, false, null, null, null, at);
    if (pocketSpans(at, P.nw).some((v) => v[0] > POCKET_SECS)) trapped++;
  });
  void BOTTOM;
  return trapped;
}

function pocket(g: G, vs: Town, launch: Launch): number {
  const ctx = ctxOf(g, vs);
  return pocketTrapped(ctx, layoutOf(vs), tilesOf(vs), fitLaunch(vs, launch));
}

// ---------------------------------------------------------------- costs

function buildCost(gd: GameData, t: string): ResourceMap {
  const out: ResourceMap = {};
  for (const [k, v] of Object.entries(gd.buildings[t]?.build_cost ?? {})) if (v) out[k] = v;
  return out;
}

function costGe(g: G, cost: ResourceMap): number {
  let s = 0;
  for (const [r, a] of Object.entries(cost)) s += (g.V[r] ?? 0.0) * a;
  return s;
}

const RES_ORDER = (k: string) => { const i = (RES4 as readonly string[]).indexOf(k); return i < 0 ? 9 : i; };

export function fmtCost(cost: ResourceMap): string {
  const e = Object.entries(cost).sort((a, b) => RES_ORDER(a[0]) - RES_ORDER(b[0]));
  return e.map(([r, a]) => `${a} ${RES_NAME[r] ?? r}`).join(", ") || "free";
}

const isMineLike = (t: string) => EXCLUDED_WORKSTATIONS.includes(t);

function isIdleHarvester(gd: GameData, t: string): boolean {
  const d = gd.buildings[t];
  return d.flags.includes("IsIdleHarvester") && !!d.workstation;
}

function count(vs: Town, t: string): number {
  return vs.buildings.filter((b) => str(b.type) === t).length;
}

function buildKind(g: G, vs: Town, t: string): "econ" | "house" | "other" | null {
  const d = g.gd.buildings[t];
  if (!d || !footprint(g.gd, t, 0).cells.length) return null;
  const n = count(vs, t);
  if (n >= (d.max_per_town || 999)) return null;
  if (d.flags.includes("IsResource")) return (g.V[d.resource ?? ""] ?? 0.0) > 0 ? "econ" : "other";
  if (isMineLike(t) || isIdleHarvester(g.gd, t)) return "econ";
  const hc = d.houses_char;
  if (d.cat === "kHousing" && hc) {
    if (n) return null;
    const c = vs.chars.find((c) => str(c.type) === hc);
    return !(c && c.unlocked) ? "house" : "other";
  }
  return !n ? "other" : null;
}

function idleChars(vs: Town): TownChar[] {
  return vs.chars.filter((c) => availableChar(vs, c) && c.state === "kIdle");
}

function pickWorker(g: G, vs: Town, t: string, launch: Launch): { ch: string | null; loss: number; tab: [string, number][] } {
  if (isMineLike(t)) {
    const ctx = ctxOf(g, vs);
    const { char, rows } = pickStaff(ctx, layoutOf(vs), tilesOf(vs), fitLaunch(vs, launch));
    const tab: [string, number][] = rows.map(([loss, , c]) => [c, loss * g.hph]);
    const m = new Map(tab);
    return { ch: char, loss: char ? m.get(char) ?? 0.0 : 0.0, tab };
  }
  const order = (vs.char_worker_order ?? []).map(str);
  const oi = (c: string) => (order.includes(c) ? order.indexOf(c) : 99);
  const idle = idleChars(vs).sort((a, b) => ((a.lvl ?? 0) - (b.lvl ?? 0)) || (oi(str(a.type)) - oi(str(b.type)))
    || (str(a.type) < str(b.type) ? -1 : str(a.type) > str(b.type) ? 1 : 0));
  return { ch: idle.length ? str(idle[0].type) : null, loss: 0.0, tab: [] };
}

// ---------------------------------------------------------------- placement

function movableOneTile(gd: GameData, sb: TownBuilding): boolean {
  return sb.state === "kNormal" && footprint(gd, str(sb.type), sb.rotation ?? 0).cells.length === 1;
}

/** cards.card_text(t, lvl): the card text with the level's numbers (game data levels[lvl].text). */
function cardText(gd: GameData, t: string, lvl: number): string[] {
  return [...(gd.buildings[t].levels?.[lvl]?.text ?? [])];
}

/** buy_next.unvalued: no positional role, not a house, not a Gold Mine, harvester or resource tile: its effect is not
 *  in the economy model. */
const unvalued = (gd: GameData, t: string) => noPositionalRole(gd, t) && !isMineLike(t) && !isIdleHarvester(gd, t)
  && !gd.buildings[t].flags.includes("IsResource");

function noPositionalRole(gd: GameData, t: string): boolean {
  const r = roles(gd, t) as unknown as Record<string, unknown>;
  return r.cat !== "kHousing" && !["resource", "harvest", "regrow", "aura", "launch"].some((k) => k in r && r[k] !== undefined);
}

type Spot = [number, number, number, number[], number | null];

function spots(g: G, vs: Town, t: string, region: Set<number> | null, dismantle: boolean, near: Bld | null = null): Spot[] {
  const gd = g.gd;
  const tiles = tilesOf(vs);
  const occ = new Map<number, TownBuilding>();
  for (const sb of vs.buildings) for (const [x, y] of sb.cells) occ.set(tkey(x, y), sb);
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const k of tiles) {
    const x = Math.floor(k / 4096) - 1024, y = (k % 4096) - 1024;
    x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
  }
  const out: Spot[] = [];
  const rots = distinctRots(gd, t);
  for (let y = y0; y <= y1; y++) {
    for (let x = x0; x <= x1; x++) {
      for (const rot of rots) {
        const cells = footprint(gd, t, rot).cells.map(([a, b]) => tkey(x + a, y + b));
        if (cells.some((c) => !tiles.has(c) || (region !== null && !region.has(c)))) continue;
        if (near !== null && !inRange(gd, near, { id: 0, type: t, x, y, rot, lvl: 0, state: "kNormal", planned: false })) continue;
        const over = new Map<number, TownBuilding>();
        for (const c of cells) { const sb = occ.get(c); if (sb) over.set(sb.id, sb); }
        if (!over.size) {
          if (!dismantle) out.push([x, y, rot, [], null]);
          continue;
        }
        const singles = [...over.entries()].filter(([, sb]) => movableOneTile(gd, sb)).map(([i]) => i).sort((a, b) => a - b);
        const rest = [...over.values()].filter((sb) => !singles.includes(sb.id));
        if (dismantle) {
          if (rest.length !== 1 || rest[0].state !== "kNormal" || !noPositionalRole(gd, str(rest[0].type))) continue;
          if (singles.length > MAX_DISPLACE) continue;
          out.push([x, y, rot, singles, rest[0].id]);
        } else if (!rest.length && singles.length <= MAX_DISPLACE) {
          out.push([x, y, rot, singles, null]);
        }
      }
    }
  }
  return out;
}

interface PlaceInfo { new: TownBuilding; moves: Move[]; dismantled: { id: number; type: string } | null }

function place(g: G, vs: Town, t: string, bid: number, spot: Spot, staff: string | null): [Town, PlaceInfo] | null {
  const gd = g.gd;
  const [x, y, rot, disp, gone] = spot;
  const out = clone(vs);
  const goneType = gone === null ? null : str(vs.buildings.find((b) => b.id === gone)!.type);
  if (gone !== null) out.buildings = out.buildings.filter((sb) => sb.id !== gone);
  const byId = new Map(out.buildings.map((sb) => [sb.id, sb]));
  const nb = addBuilding(gd, out, t, bid, x, y, rot, staff);
  const tiles = tilesOf(out);
  const occ = new Set<number>();
  for (const sb of out.buildings) if (!disp.includes(sb.id)) for (const [cx, cy] of sb.cells) occ.add(tkey(cx, cy));
  const free = [...tiles].filter((c) => !occ.has(c)).map((k) => [Math.floor(k / 4096) - 1024, (k % 4096) - 1024] as [number, number])
    .sort((a, b) => a[1] - b[1] || a[0] - b[0]);
  const moves: Move[] = [];
  for (const i of disp) {
    const sb = byId.get(i)!;
    const ox = sb.x, oy = sb.y;
    let best: [number, [number, number]] | null = null;
    for (const c of free) {
      if (occ.has(tkey(c[0], c[1]))) continue;
      const d = Math.abs(c[0] - ox) + Math.abs(c[1] - oy);
      if (best === null || d < best[0]) best = [d, c];
    }
    if (best === null) return null;
    occ.add(tkey(best[1][0], best[1][1]));
    const r = sb.rotation ?? 0;
    moves.push({ id: i, type: str(sb.type), name: str(sb.name), from: [ox, oy, r], to: [best[1][0], best[1][1], r] });
    setPos(gd, sb, best[1][0], best[1][1], r);
  }
  return [out, { new: nb, moves, dismantled: gone === null ? null : { id: gone, type: goneType! } }];
}

interface Placed { vs: Town | null; launch?: Launch; value?: number; rates?: Record<string, number>; rel?: Rel; spot?: Spot; info?: PlaceInfo;
  trapped: number | null; spots: number; alts?: Placed[] }

function bestPlacement(g: G, vs: Town, t: string, bid: number, staff: string | null, launch: Launch, region: Set<number> | null,
  dismantle: boolean, checkPocket = true, near: Bld | null = null): Placed | null {
  const scored: [number, number, Spot, Town, PlaceInfo][] = [];
  spots(g, vs, t, region, dismantle, near).forEach((sp, k) => {
    const p = place(g, vs, t, bid, sp, staff);
    if (!p) return;
    const { v } = withRuns(ctxOf(g, p[0]), { harvest_runs: SCREEN_RUNS, scripted_runs: SCREEN_RUNS }, () => evaluate(g, p[0], launch));
    scored.push([-v, k, sp, p[0], p[1]]);
  });
  if (!scored.length) return null;
  scored.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const full: typeof scored = scored.slice(0, SCREEN_KEEP).map(([, k, sp, v2, info]) => [-evaluate(g, v2, launch).v, k, sp, v2, info]);
  full.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const tuned = full.slice(0, TOP_TUNE).map(([, k, sp, v2, info]) => {
    const tn = tune(g, v2, launch);
    return { nv: -tn.v, k, tn, sp, v2, info };
  });
  tuned.sort((a, b) => a.nv - b.nv || a.k - b.k);
  if (!checkPocket) {
    const out: Placed[] = tuned.map((x) => ({ vs: x.v2, launch: x.tn.launch, value: x.tn.v, rates: x.tn.rates, rel: x.tn.rel, spot: x.sp,
      info: x.info, trapped: null, spots: scored.length }));
    out[0].alts = out.slice(1);
    return out[0];
  }
  for (const x of tuned) {
    const tr = pocket(g, x.v2, x.tn.launch);
    if (tr <= g.pocket0) {
      return { vs: x.v2, launch: x.tn.launch, value: x.tn.v, rates: x.tn.rates, rel: x.tn.rel, spot: x.sp, info: x.info, trapped: tr,
        spots: scored.length };
    }
  }
  return { vs: null, spots: scored.length, trapped: null };
}

// ---------------------------------------------------------------- the re-layout (buy_next.search_relayout, choose_relayout)

export const RELAYOUT_ITERS = 2000;
export const RELAYOUT_SEEDS = [1, 2, 3, 4];

export interface LaunchJson { x: number; aim: [number, number]; order: string[] }
/** tools/buy_next.py search_relayout's result (its --relayout-out file). */
export interface RelayoutFound { iters: number; seeds: { seed: number; layout: [number, number, number, number][]; launch: LaunchJson }[] }
export interface RelayoutInfo {
  iters: number; now_value: number; now_trapped: number; now_dead: number;
  tried: { seed: number; value: number; trapped: number; dead: number; why: string | null }[];
  used: boolean; gain_h: number; why?: string; seed?: number; value?: number; trapped?: number; dead?: number; moves?: Move[];
  launch?: [number, [number, number]]; rates_delta?: Record<string, number>;
}

function applyLayout(gd: GameData, vs: Town, pos: [number, number, number, number][]): Town {
  const out = clone(vs);
  const at = new Map(pos.map((p) => [p[0], p]));
  for (const sb of out.buildings) {
    const p = at.get(sb.id);
    if (p !== undefined && (sb.x !== p[1] || sb.y !== p[2] || (sb.rotation ?? 0) !== p[3])) setPos(gd, sb, p[1], p[2], p[3]);
  }
  return out;
}

const launchJson = (l: Launch): LaunchJson => ({ x: l.x, aim: [l.aim[0], l.aim[1]], order: [...(l.order ?? [])] });
const launchFromJson = (j: LaunchJson): Launch => ({ x: j.x, aim: [j.aim[0], j.aim[1]], order: [...(j.order ?? [])] });

/** buy_next.search_relayout: the layout search from the town as it stands, per seed (this engine's own search). */
export function searchRelayout(g: G, vs: Town, launch: Launch, log: (m: string) => void = () => {}): RelayoutFound {
  const ctx = ctxOf(g, vs);
  const L = layoutOf(vs);
  const tiles = tilesOf(vs);
  const seeds: RelayoutFound["seeds"] = [];
  for (const seed of RELAYOUT_SEEDS) {
    const t0 = Date.now();
    const ln = fitLaunch(vs, launch);
    const r = anneal(g.gd, L.map((b) => ({ ...b })), tiles, L, makeScorer(ctx, tiles, L), { seed, iters: RELAYOUT_ITERS,
      tune: { launch: ln, xr: launchRange(tiles), move: launchMove }, screen: screenOf(ctx) });
    const rl = r.launch ?? ln;
    seeds.push({ seed, layout: r.layout.map((b) => [b.id, b.x, b.y, ((b.rot % 4) + 4) % 4]), launch: launchJson(rl) });
    log(`  re-layout seed ${seed}: ${RELAYOUT_ITERS} trial moves (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  }
  return { iters: RELAYOUT_ITERS, seeds };
}

const deadCount = (rel: Rel) => (rel.metrics.dead_tiles as number | undefined) ?? 0;

/** buy_next.choose_relayout: of the valid re-layouts (fewer harvests trapping a worker than now, or none; no more dead
 *  tiles than now; better than the town as it stands) one that traps no worker if any, then the best by the check;
 *  else the town as it stands. */
function chooseRelayout(g: G, now: State, found: RelayoutFound): [State, RelayoutInfo] {
  const dead0 = deadCount(now.checkRel);
  let best: [RelayoutFound["seeds"][number], State] | null = null;
  const tried: RelayoutInfo["tried"] = [];
  for (const f of found.seeds) {
    const v2 = applyLayout(g.gd, now.vs, f.layout);
    const st2 = baseState(g, v2, launchFromJson(f.launch));
    const dead = deadCount(st2.checkRel);
    const why = st2.trapped && st2.trapped >= now.trapped ? `it traps a worker in a pocket in ${st2.trapped} of 12 harvests (${now.trapped} now)`
      : dead > dead0 ? `it leaves ${dead} resource tile${dead !== 1 ? "s" : ""} dead (the tile rule; ${dead0} now)`
        : st2.check <= now.check ? "it does not beat the town as it stands" : null;
    tried.push({ seed: f.seed, value: st2.check, trapped: st2.trapped, dead, why });
    if (why === null && (best === null || (st2.trapped > 0 ? 1 : 0) < (best[1].trapped > 0 ? 1 : 0)
      || ((st2.trapped > 0) === (best[1].trapped > 0) && st2.check > best[1].check))) best = [f, st2];
  }
  const info: RelayoutInfo = { iters: found.iters, now_value: now.check, now_trapped: now.trapped, now_dead: dead0, tried,
    used: best !== null, gain_h: 0.0 };
  if (best === null) {
    info.why = tried.map((t) => `seed ${t.seed}: ${t.why}`).join("; ") || "no search";
    return [now, info];
  }
  const [f, st2] = best;
  const old = new Map(now.vs.buildings.map((b) => [b.id, b]));
  const moves: Move[] = [];
  for (const b of st2.vs.buildings) {
    const o = old.get(b.id)!;
    if (o.x !== b.x || o.y !== b.y || (o.rotation ?? 0) !== (b.rotation ?? 0)) {
      moves.push({ id: b.id, type: str(b.type), name: str(b.name), from: [o.x, o.y, o.rotation ?? 0], to: [b.x, b.y, b.rotation ?? 0] });
    }
  }
  Object.assign(info, { seed: f.seed, gain_h: st2.check - now.check, value: st2.check, trapped: st2.trapped, dead: deadCount(st2.checkRel),
    moves, launch: [st2.launch.x, [st2.launch.aim[0], st2.launch.aim[1]]],
    rates_delta: Object.fromEntries(RES4.map((r) => [r, (st2.checkRates[r] ?? 0.0) - (now.checkRates[r] ?? 0.0)])) });
  return [st2, info];
}

// ---------------------------------------------------------------- candidates

function income(g: G, rates: Record<string, number>): Record<string, number> {
  const out: Record<string, number> = {};
  for (const r of RES4) out[r] = rates[r] ?? 0.0;
  out.kGold += g.runGoldH;
  return out;
}

function bouncesOf(rel: Rel, bid: number, L: Bld[]): number | null {
  const hv = rel.harvest;
  if (!hv) return null;
  const i = L.findIndex((b) => b.id === bid);
  return i < 0 ? null : hv.bounces[i];
}

/** buy_next.row_common: gain, deltas and payback by the independent check. A candidate whose launch was pocket-checked
 *  (res.trapped set) takes the town's launch instead only if that launch traps a worker in no more than `limit` harvests. */
function rowCommon(g: G, row: BuyRow, st: State, res: BuyResult, limit: number | null = null): BuyRow {
  if (res.check === undefined) {
    let c = check(g, res.town, res.launch);
    const sl = fitLaunch(res.town, st.launch);
    if (res.launch.x !== sl.x || res.launch.aim[0] !== sl.aim[0] || res.launch.aim[1] !== sl.aim[1]) {
      // the town's own launch too: never judged on a worse launch than the town it is compared with
      const c2 = check(g, res.town, sl);
      if (c2.v > c.v) {
        const tr = res.trapped !== null ? pocket(g, res.town, sl) : null;
        if (tr === null || tr <= limit!) {
          c = c2;
          res.launch = sl;
          const e = evaluate(g, res.town, sl);
          res.value = e.v; res.rates = e.rates; res.rel = e.rel;
          if (tr !== null) res.trapped = tr;
        }
      }
    }
    res.check = c.v; res.checkRates = c.rates; res.checkRel = c.rel;
  }
  row.value = res.check;
  row.gain_h = res.check - st.check;
  row.screen_gain_h = res.value - st.value;
  row.rates_delta = Object.fromEntries(RES4.map((r) => [r, (res.checkRates![r] ?? 0.0) - (st.checkRates[r] ?? 0.0)]));
  row.cost_ge = costGe(g, row.cost);
  row.payback_h = row.gain_h > 0 ? row.cost_ge / row.gain_h : null;
  row.launch = [res.launch.x, [res.launch.aim[0], res.launch.aim[1]]];
  row.trapped = res.trapped;
  return row;
}

function tick(g: G, what: string): void {
  g.done++;
  g.progress?.(g.done, 0, what);
}

function scoreUpgrade(g: G, st: State, bid: number): [BuyRow, BuyResult | null] | null {
  const gd = g.gd;
  const vs = st.vs;
  const sb = vs.buildings.find((b) => b.id === bid)!;
  const t = str(sb.type), lvl = sb.upgrade_lvl as number;
  const d = gd.buildings[t];
  if (sb.state !== "kNormal" || !canUpgrade(d, lvl)) return null;
  const cost = nextCost(d, lvl);
  if (unvalued(gd, t)) { // what it does is not in the economy model: listed with its card, not scored
    tick(g, `${d.name} #${bid}`);
    return [{ key: `upgrade:${bid}`, kind: "upgrade", type: t, name: d.name ?? t, id: bid, level: lvl + 2, at: [sb.x, sb.y], cost, unlock: false,
      unvalued: true, text: cardText(gd, t, lvl + 1), label: `Upgrade ${d.name} #${bid} at (${sb.x},${sb.y}) to level ${lvl + 2}` }, null];
  }
  const v2 = clone(vs);
  v2.buildings.find((b) => b.id === bid)!.upgrade_lvl = lvl + 1;
  let res: BuyResult;
  if (evaluate(g, v2, st.launch).v === st.value) { // the next level changes nothing the model scores: no re-tune, no check
    res = { town: v2, launch: st.launch, value: st.value, rates: st.rates, rel: st.rel, trapped: null, check: st.check, checkRates: st.checkRates,
      checkRel: st.checkRel };
  } else {
    const tn = tune(g, v2, st.launch);
    res = { town: v2, launch: tn.launch, value: tn.v, rates: tn.rates, rel: tn.rel, trapped: null };
  }
  const up = d.upgrade_pts;
  const bp = Array.isArray(up) ? (lvl < up.length ? up[lvl] : up) : up;
  const row: BuyRow = { key: `upgrade:${bid}`, kind: "upgrade", type: t, name: d.name ?? t, id: bid, level: lvl + 2, at: [sb.x, sb.y], cost,
    unlock: false, build_points: bp as number | null, label: `Upgrade ${d.name} #${bid} at (${sb.x},${sb.y}) to level ${lvl + 2}` };
  tick(g, row.label!);
  return [rowCommon(g, row, st, res), res];
}

function nextId(vs: Town): number {
  return Math.max(NEW_ID - 1, ...vs.buildings.map((b) => b.id)) + 1;
}

function scoreBuild(g: G, st: State, t: string, region: Set<number> | null = null, dismantle = false,
  chunk: [number, number] | null = null, checkPocket = true): [BuyRow, BuyResult | null] | null {
  const gd = g.gd;
  const d = gd.buildings[t];
  let vs = st.vs;
  const kind = buildKind(g, vs, t);
  if (kind !== "econ" && kind !== "house") return null;
  if (chunk !== null) {
    vs = clone(vs);
    buyChunk(vs, chunk);
  }
  let staff: string | null = null, loss = 0.0, tab: [string, number][] = [];
  if (isMineLike(t) || isIdleHarvester(gd, t)) {
    ({ ch: staff, loss, tab } = pickWorker(g, st.vs, t, st.launch));
    if (staff === null) return [{ key: `build:${t}`, kind: "build", type: t, name: d.name ?? t, cost: buildCost(gd, t), skip: "no idle character to work it" }, null];
  }
  const bid = nextId(vs);
  const res = bestPlacement(g, vs, t, bid, staff, st.launch, region, dismantle, checkPocket);
  let cost = buildCost(gd, t);
  if (chunk !== null) {
    cost = { ...cost };
    cost.kGold = (cost.kGold ?? 0) + chunkPrice(st.vs);
  }
  const row: BuyRow = {
    key: `build:${t}` + (chunk ? `:land${chunk[0]},${chunk[1]}` : "") + (dismantle ? ":dismantle" : ""),
    kind: chunk ? "land" : "build", type: t, name: d.name ?? t, cost, unlock: kind === "house", staff, staff_loss_h: loss, staff_table: tab,
    build_points: d.scaffold_bounces || 5, chunk: chunk ? [chunk[0], chunk[1]] : null,
  };
  tick(g, `${d.name}${chunk ? ` on land (${chunk})` : ""}`);
  if (res === null || res.vs === null) {
    row.skip = (res === null ? "no room" : "every spot traps a worker in a pocket") + (chunk ? " on that land" : " (even moving one-tile buildings aside)");
    return [row, null];
  }
  const sb = res.info!.new;
  if (!checkPocket) alts.set(row, res.alts ?? []);
  row.id = sb.id;
  row.place = [sb.x, sb.y, sb.rotation];
  row.moves = res.info!.moves;
  row.dismantled = res.info!.dismantled;
  row.spots = res.spots;
  row.bounces = null;
  const what = `${d.name} at (${sb.x},${sb.y})`;
  row.label = chunk ? `Buy land (${chunk[0]},${chunk[1]}) + ${what}`
    : `Build ${what}` + (row.dismantled ? `, dismantling ${gd.buildings[row.dismantled.type].name} #${row.dismantled.id}` : "");
  const br: BuyResult = { town: res.vs, launch: res.launch!, value: res.value!, rates: res.rates!, rel: res.rel!, trapped: res.trapped };
  rowCommon(g, row, st, br, g.pocket0);
  row.bounces = bouncesOf(br.checkRel!, sb.id, layoutOf(res.vs));
  return [row, br];
}

/** Tuned spots after the best one, of a build scored without its pocket check (score_land checks them in order). */
const alts = new WeakMap<BuyRow, Placed[]>();

function scoreLandBare(g: G, st: State, chunk: [number, number], checkPocket = true): [BuyRow, BuyResult | null] {
  const v2 = clone(st.vs);
  buyChunk(v2, chunk);
  const tn = tune(g, v2, st.launch);
  const res: BuyResult = { town: v2, launch: tn.launch, value: tn.v, rates: tn.rates, rel: tn.rel,
    trapped: checkPocket ? pocket(g, v2, tn.launch) : null };
  const row: BuyRow = { key: `land:${chunk[0]},${chunk[1]}`, kind: "land", type: null, name: "Land", chunk: [chunk[0], chunk[1]],
    cost: { kGold: chunkPrice(st.vs) }, unlock: false, label: `Buy land (${chunk[0]},${chunk[1]}) (nothing built on it)` };
  tick(g, row.label!);
  if (checkPocket && (res.trapped ?? 0) > st.trapped) {
    row.skip = "the bigger harvest area traps a worker in a pocket";
    return [row, null];
  }
  return [rowCommon(g, row, st, res, st.trapped), res];
}

/** tools/buy_next.score_land: bare and every bundle type scored first, then pocket-checked in order of gain. */
function scoreLand(g: G, st: State, chunk: [number, number], bundle: string[]): [BuyRow, BuyResult | null] {
  const opts: [BuyRow, BuyResult][] = [];
  const bare = scoreLandBare(g, st, chunk, false);
  opts.push([bare[0], bare[1]!]);
  for (const t of bundle) {
    const x = scoreBuild(g, st, t, chunkCells(chunk), false, chunk, false);
    if (x && x[1] !== null) opts.push([x[0], x[1]]);
  }
  const ord = opts.map((_, i) => i).sort((a, b) => (opts[b][0].gain_h! - opts[a][0].gain_h!) || a - b);
  for (const i of ord) {
    let [row, res] = opts[i];
    const tries: BuyResult[] = [res, ...(alts.get(row) ?? []).map((p) => ({ town: p.vs!, launch: p.launch!, value: p.value!, rates: p.rates!,
      rel: p.rel!, trapped: null, info: p.info } as BuyResult & { info?: PlaceInfo }))];
    for (let k = 0; k < tries.length; k++) {
      const rr = tries[k] as BuyResult & { info?: PlaceInfo };
      const tr = pocket(g, rr.town, rr.launch);
      if (tr <= st.trapped) {
        rr.trapped = tr;
        row = rowCommon(g, { ...row }, st, rr, st.trapped);
        if (k) {
          const sb = rr.info!.new;
          row.place = [sb.x, sb.y, sb.rotation];
          row.moves = rr.info!.moves;
          row.bounces = bouncesOf(rr.checkRel!, sb.id, layoutOf(rr.town));
          row.label = `Buy land (${chunk[0]},${chunk[1]}) + ${g.gd.buildings[row.type!].name} at (${sb.x},${sb.y})`;
        }
        delete (rr as { info?: PlaceInfo }).info;
        res = rr;
        return [row, res];
      }
    }
  }
  return [{ ...bare[0], skip: "every option on that land traps a worker in a pocket" }, null];
}

export const TILE_BUNDLE = 3;

/** buy_next.bundle_tile_type: the resource tile of `res` that can be built now (owned, valued), first by type name. */
function bundleTileType(g: G, vs: Town, res: string): string | null {
  const owned = [...new Set(vs.blueprints.filter((bp) => bp.has).map((bp) => str(bp.type)))].sort();
  for (const t of owned) {
    const d = g.gd.buildings[t];
    if (d && d.flags.includes("IsResource") && d.resource === res && buildKind(g, vs, t) === "econ") return t;
  }
  return null;
}

/** buy_next.score_bundle: a saturated harvester's upgrade with k new tiles in its range (k = 0: its tiles upgraded). */
function scoreBundle(g: G, st: State, hid: number, k: number): [BuyRow, BuyResult | null] | null {
  const gd = g.gd;
  const vs = st.vs;
  const hb = vs.buildings.find((b) => b.id === hid);
  if (!hb || hb.state !== "kNormal" || !canUpgrade(gd.buildings[str(hb.type)], hb.upgrade_lvl as number)) return null;
  const t = str(hb.type), lvl = hb.upgrade_lvl as number;
  const d = gd.buildings[t];
  const resT = roles(gd, t).harvest![0];
  const cost: ResourceMap = { ...nextCost(d, lvl) };
  let v2 = clone(vs);
  v2.buildings.find((b) => b.id === hid)!.upgrade_lvl = lvl + 1;
  const near: Bld = { id: hid, type: t, x: hb.x, y: hb.y, rot: hb.rotation ?? 0, lvl: lvl + 1, state: "kNormal", planned: false };
  const head = `Upgrade ${d.name} #${hid} to level ${lvl + 2}`;
  const row: BuyRow = { key: `bundle:${hid}:${k}`, kind: "bundle", type: t, name: d.name ?? t, id: hid, level: lvl + 2, at: [hb.x, hb.y], cost,
    unlock: false, tiles_added: k, moves: [], places: [], parts: [head] };
  let launch = st.launch;
  let res: BuyResult;
  if (k === 0) {
    const up: number[] = [];
    for (const b of v2.buildings) {
      const bt = str(b.type);
      const r = roles(gd, bt);
      if (b.state === "kNormal" && r.resource !== undefined && r.resource === resT && canUpgrade(gd.buildings[bt], b.upgrade_lvl as number)
        && inRange(gd, near, { id: b.id, type: bt, x: b.x, y: b.y, rot: b.rotation ?? 0, lvl: b.upgrade_lvl as number, state: str(b.state), planned: false })) {
        for (const [r2, a] of Object.entries(nextCost(gd.buildings[bt], b.upgrade_lvl as number))) cost[r2] = (cost[r2] ?? 0) + a;
        b.upgrade_lvl = (b.upgrade_lvl as number) + 1;
        up.push(b.id);
      }
    }
    if (!up.length) return null;
    row.parts!.push(`its ${up.length} ${RES_NAME[resT] ?? resT} tile${up.length !== 1 ? "s" : ""} in range upgraded one level`);
    row.upgraded = up;
    const tn = tune(g, v2, launch);
    res = { town: v2, launch: tn.launch, value: tn.v, rates: tn.rates, rel: tn.rel, trapped: null };
  } else {
    const tt = bundleTileType(g, vs, resT);
    if (tt === null) return null;
    let last: Placed | null = null;
    for (let i = 0; i < k; i++) {
      const bid = nextId(v2);
      const p = bestPlacement(g, v2, tt, bid, null, launch, null, false, false, near);
      if (p === null) return null;
      for (const [c, a] of Object.entries(buildCost(gd, tt))) cost[c] = (cost[c] ?? 0) + a;
      v2 = p.vs!;
      launch = p.launch!;
      const nb = p.info!.new;
      row.places!.push([nb.id, nb.x, nb.y, nb.rotation]);
      row.moves!.push(...p.info!.moves);
      last = p;
    }
    res = { town: last!.vs!, launch: last!.launch!, value: last!.value!, rates: last!.rates!, rel: last!.rel!, trapped: null };
    row.tile_type = tt;
    row.parts!.push(`${k} ${gd.buildings[tt].name}${k !== 1 ? "s" : ""} in its range at ` + row.places!.map(([, x, y]) => `(${x},${y})`).join(", "));
  }
  tick(g, head);
  res.trapped = pocket(g, res.town, res.launch);
  row.cost = cost;
  row.label = head + " + " + (k ? `${k} ${gd.buildings[row.tile_type!].name}${k !== 1 ? "s" : ""} in range` : `its ${row.upgraded!.length} tiles in range upgraded`);
  if (res.trapped > g.pocket0) {
    row.skip = "every spot traps a worker in a pocket";
    return [row, null];
  }
  return [rowCommon(g, row, st, res, g.pocket0), res];
}

/** buy_next.bundles: every saturated harvester that can be upgraded, k = 1 .. TILE_BUNDLE, then its tiles upgraded. */
function bundles(g: G, st: State): [BuyRow, BuyResult | null][] {
  const out: [BuyRow, BuyResult | null][] = [];
  for (const h of harvesters(g, st)) {
    if (!h.saturated) continue;
    for (const k of [...Array.from({ length: TILE_BUNDLE }, (_, i) => i + 1), 0]) {
      const x = scoreBundle(g, st, h.id, k);
      if (x !== null) out.push(x);
    }
  }
  return out;
}

const fmt1 = (v: number) => pyFmtF(v, 1);
const fmtS1 = (v: number) => (v >= 0 && !Object.is(v, -0) ? "+" : "") + pyFmtF(v, 1);

function why(g: G, row: BuyRow): string {
  const parts: string[] = [];
  const d = row.rates_delta ?? {};
  const ch = Object.entries(d).filter(([, v]) => Math.abs(v) >= 0.05).map(([r, v]) => `${fmtS1(v)} ${RES_NAME[r]}/h`);
  if (ch.length) parts.push(ch.join(", "));
  if (row.bounces !== undefined && row.bounces !== null) parts.push(`${pyFmtF(row.bounces, 0)} bounces a harvest on it`);
  if (row.kind === "bundle") parts.push("together: " + row.parts!.join("; "));
  if (row.staff) {
    parts.push(`worked by ${row.staff}` + (isMineLike(row.type!) ? ` (out of the harvest: ${fmtS1(-(row.staff_loss_h ?? 0))}/h)` : " (still harvests)"));
  }
  if (row.moves && row.moves.length) parts.push("moves " + row.moves.map((m) => `${m.name} #${m.id} to (${m.to[0]},${m.to[1]})`).join(", "));
  if (row.dismantled) {
    parts.push(`DISMANTLES ${g.gd.buildings[row.dismantled.type].name} #${row.dismantled.id}: its effect is not in the model`);
  }
  if (row.unlock) parts.push(`unlocks ${g.gd.buildings[row.type!].houses_char} (unlock first)`);
  return parts.join("; ") || "no change in the model";
}

export interface Harvester { id: number; name: string; level: number; res: string; tiles: number; regrow_h: number; draw_h: number; saturated: boolean; text: string;
  /** Saturated: the bundle that pays back soonest (null: none gains), when any was scored. */
  bundle?: { key: string; label: string; gain_h: number; payback_h: number | null } | null }

/** buy_next.harvesters: per harvester, the tiles in range, their regrowth and draw, and whether it is saturated. */
function harvesters(g: G, st: State): Harvester[] {
  const rel = st.checkRel;
  const L = layoutOf(st.vs);
  const idx = new Map(L.map((b, i) => [b.id, i]));
  const pt = new Map((rel.economy.per_tile ?? []).map((p) => [p.i, p]));
  const out: Harvester[] = [];
  for (const b of L) {
    const h = roles(g.gd, b.type).harvest;
    if (!h) continue;
    const tiles = (rel.reach.get(b.id) ?? []).filter((t) => idx.has(t) && pt.has(idx.get(t)!)).map((t) => pt.get(idx.get(t)!)!);
    let reg = 0, dr = 0;
    for (const p of tiles) reg += p.regrow_h;
    for (const p of tiles) dr += p.draw_h;
    const sat = tiles.length > 0 && tiles.every((p) => p.draw_h >= p.regrow_h - 1e-9);
    const res = RES_NAME[h[0]] ?? h[0];
    const name = g.gd.buildings[b.type].name ?? b.type;
    const text = `${name} #${b.id} (level ${b.lvl + 1}): ` + (tiles.length
      ? `${tiles.length} ${res} tile${tiles.length !== 1 ? "s" : ""} in range regrow ${fmt1(reg)}/h, drawn ${fmt1(dr)}/h: `
        + (sat ? "saturated (a higher level adds nothing; faster regrowth, tile upgrades or more tiles in range do)" : "not saturated")
      : `no ${res} tiles in range`);
    out.push({ id: b.id, name, level: b.lvl + 1, res: h[0], tiles: tiles.length, regrow_h: reg, draw_h: dr, saturated: sat, text });
  }
  return out;
}

function afford(g: G, cost: ResourceMap, stock: Record<string, number>, inc: Record<string, number>):
  [boolean, number | null, number | null, Record<string, number>] {
  const short: Record<string, number> = {};
  for (const [r, a] of Object.entries(cost)) if (a > (stock[r] ?? 0)) short[r] = a - (stock[r] ?? 0);
  if (!Object.keys(short).length) return [true, 0, 0.0, {}];
  let hrs = 0.0;
  for (const [r, s] of Object.entries(short)) {
    if ((inc[r] ?? 0.0) <= 0) return [false, null, null, short];
    hrs = Math.max(hrs, s / inc[r]);
  }
  return [false, Math.max(1, Math.ceil(hrs * g.hph - 1e-9)), hrs, short];
}

// ---------------------------------------------------------------- the ranking and the order

export const CLIMB_ROUNDS = 6;

/** buy_next.base_state: the town's launch climbed by the check until no grid neighbour is better. */
function baseState(g: G, vs: Town, launch: Launch): State {
  let tn = tune(g, vs, launch, true);
  for (let k = 0; k < CLIMB_ROUNDS - 1; k++) {
    const nxt = tune(g, vs, tn.launch, true);
    if (nxt.v <= tn.v) break;
    tn = nxt;
  }
  const e = evaluate(g, vs, tn.launch);
  return { vs, launch: tn.launch, value: e.v, rates: e.rates, rel: e.rel, trapped: pocket(g, vs, tn.launch), check: tn.v, checkRates: tn.rates,
    checkRel: tn.rel };
}

function candidates(g: G, st: State, log: (m: string) => void): { rows: BuyRow[]; results: Map<string, BuyResult> } {
  const vs = st.vs;
  const rows: BuyRow[] = [];
  const results = new Map<string, BuyResult>();
  const add = (x: [BuyRow, BuyResult | null] | null) => {
    if (!x) return;
    rows.push(x[0]);
    if (x[1]) results.set(x[0].key, x[1]);
  };
  const t0 = Date.now();
  for (const sb of [...vs.buildings].sort((a, b) => a.id - b.id)) {
    if (sb.state === "kNormal" && canUpgrade(g.gd.buildings[str(sb.type)], sb.upgrade_lvl as number)) add(scoreUpgrade(g, st, sb.id));
  }
  log(`  upgrades scored (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  const owned = [...new Set(vs.blueprints.filter((bp) => bp.has).map((bp) => str(bp.type)))].sort();
  const builds: BuyRow[] = [];
  for (const t of owned) {
    const k = g.gd.buildings[t] ? buildKind(g, vs, t) : null;
    if (k === "econ" || k === "house") {
      const x = scoreBuild(g, st, t)!;
      add(x);
      builds.push(x[0]);
      if (x[0].skip && x[0].skip.startsWith("no room")) add(scoreBuild(g, st, t, null, true));
    } else if (k === "other") {
      rows.push({ key: `build:${t}`, kind: "build", type: t, name: g.gd.buildings[t].name ?? t, cost: buildCost(g.gd, t), unlock: false,
        unvalued: true, text: cardText(g.gd, t, 0), label: `Build ${g.gd.buildings[t].name}` });
    }
  }
  log(`  new buildings scored (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  const rankedB = builds.filter((r) => r.gain_h !== undefined).map((r, i) => [r, i] as const)
    .sort((a, b) => b[0].gain_h! - a[0].gain_h! || a[1] - b[1]).map(([r]) => r);
  const bundle = rankedB.slice(0, BUNDLE_TYPES).map((r) => r.type!);
  for (const r of builds) if (r.skip?.startsWith("no room") && !bundle.includes(r.type!)) bundle.push(r.type!);
  for (const c of buyableChunks(vs)) add(scoreLand(g, st, c, bundle));
  log(`  land scored (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  for (const x of bundles(g, st)) add(x);
  log(`  harvester bundles scored (${((Date.now() - t0) / 1000).toFixed(1)} s)`);
  const stock: Record<string, number> = { ...vs.resources };
  const inc = income(g, st.checkRates);
  const hv = new Map(harvesters(g, st).map((h) => [h.id, h]));
  for (const r of rows) {
    if (r.unvalued) {
      const [ok, n, hrs, short] = afford(g, r.cost, stock, inc);
      r.afford_now = ok; r.afford_harvests = n; r.wait_h = hrs; r.short = short; r.cost_ge = costGe(g, r.cost);
      continue;
    }
    if (r.gain_h === undefined) continue;
    const [ok, n, hrs, short] = afford(g, r.cost, stock, inc);
    r.afford_now = ok; r.afford_harvests = n; r.wait_h = hrs; r.short = short; r.why = why(g, r);
    const h = r.kind === "upgrade" ? hv.get(r.id!) : undefined;
    if (h && h.tiles) r.why += "; " + (h.saturated ? "saturated now: its tiles are drawn as fast as they regrow" : "not saturated: its tiles regrow faster than it draws");
  }
  return { rows, results };
}

function cmpStr(a: string, b: string): number {
  return a < b ? -1 : a > b ? 1 : 0;
}

function rankCmp(a: BuyRow, b: BuyRow): number {
  const ua = a.unlock ? 0 : 1, ub = b.unlock ? 0 : 1;
  if (ua !== ub) return ua - ub;
  const pa = a.payback_h ?? Infinity, pb = b.payback_h ?? Infinity;
  if (pa !== pb) return pa < pb ? -1 : 1;
  return cmpStr(a.key, b.key);
}

/** buy_next.ranked: scored, gaining (or unlocking), not dismantling, not skipped (a chunk whose every option traps a
 *  worker comes back as its bare row, scored, with skip set: never recommended). */
export function ranked(rows: BuyRow[]): BuyRow[] {
  return rows.filter((r) => r.gain_h !== undefined && (r.gain_h >= MIN_GAIN || r.unlock) && !r.dismantled && !r.skip).sort(rankCmp);
}

function rescore(g: G, st: State, row: BuyRow): [BuyRow, BuyResult | null] | null {
  if (row.kind === "upgrade") {
    if (!st.vs.buildings.some((b) => b.id === row.id)) return null;
    return scoreUpgrade(g, st, row.id!);
  }
  if (row.kind === "bundle") return scoreBundle(g, st, row.id!, row.tiles_added!);
  const own = ownedChunks(st.vs);
  if (row.kind === "land" && row.type === null) {
    const c = row.chunk!;
    return own.has(ck(c)) || !buyableChunks(st.vs).some((x) => ck(x) === ck(c)) ? null : scoreLandBare(g, st, c);
  }
  if (row.kind === "land") {
    const c = row.chunk!;
    if (own.has(ck(c))) return scoreBuild(g, st, row.type!, chunkCells(c));
    if (!buyableChunks(st.vs).some((x) => ck(x) === ck(c))) return null;
    return scoreBuild(g, st, row.type!, chunkCells(c), false, c);
  }
  return scoreBuild(g, st, row.type!);
}

function order(g: G, st0: State, rows: BuyRow[], steps: number, log: (m: string) => void): BuyStep[] {
  const pool = ranked(rows).slice(0, POOL);
  let st = st0;
  const stock: Record<string, number> = {};
  // crystals in hand count too (no income: a crystal cost waits on the stock alone), or a crystal price is never met
  for (const r of [...RES4, "kGem"]) stock[r] = st.vs.resources[r] ?? 0;
  let tH = 0.0;
  const out: BuyStep[] = [];
  let cur: [BuyRow, BuyResult][] = [];
  for (const r of pool) {
    const res = g.results.get(r.key);
    if (res) cur.push([r, res]);
  }
  for (let k = 0; k < steps; k++) {
    const inc = income(g, st.checkRates);
    let best: { key: [number, number, string]; r: BuyRow; res: BuyResult; hrs: number; n: number | null } | null = null;
    const fl: Record<string, number> = {};
    for (const [x, v] of Object.entries(stock)) fl[x] = Math.floor(v + 1e-9);
    const seen: BuyStep["also"] = [];
    for (const [r, res] of cur) {
      if (r.gain_h === undefined) continue;
      const [, n, hrs] = afford(g, r.cost, fl, inc);
      seen.push({ key: r.key, label: r.label!, gain_h: r.gain_h, payback_h: r.payback_h ?? null, wait_h: hrs });
      if (r.gain_h < MIN_GAIN && !r.unlock) continue;
      if (hrs === null) continue;
      const key: [number, number, string] = [r.unlock ? 0 : 1, hrs + (r.payback_h ?? Infinity), r.key];
      if (best === null || key[0] < best.key[0] || (key[0] === best.key[0] && (key[1] < best.key[1]
        || (key[1] === best.key[1] && cmpStr(key[2], best.key[2]) < 0)))) best = { key, r, res, hrs, n };
    }
    if (best === null) break;
    const { r, res, hrs, n } = best;
    for (const x of RES4) stock[x] += inc[x] * hrs;
    for (const [x, a] of Object.entries(r.cost)) stock[x] = (stock[x] ?? 0.0) - a;
    tH += hrs;
    const sa: Record<string, number> = {};
    for (const x of RES4) sa[x] = Math.round(stock[x] * 1000) / 1000;
    out.push({ step: k + 1, key: r.key, label: r.label!, cost: r.cost, gain_h: r.gain_h!, payback_h: r.payback_h ?? null, wait_h: hrs,
      harvests: n, at_h: tH, why: r.why!, stock_after: sa, value_after: res.check!, place: r.place ?? null, places: r.places ?? null, moves: r.moves ?? null,
      staff: r.staff ?? null, chunk: r.chunk ?? null, also: seen.filter((x) => x.key !== r.key) });
    log(`  step ${k + 1}: ${r.label} (+${fmt1(r.gain_h!)}/h)`);
    const nst = baseState(g, res.town, res.launch); // the town after this step, its launch re-tuned by the check
    const nxt: [BuyRow, BuyResult][] = [];
    for (const [p] of cur) {
      const x = rescore(g, nst, p);
      if (x === null || x[1] === null) continue;
      if (x[0].gain_h !== undefined) x[0].why = why(g, x[0]);
      nxt.push([x[0], x[1]]);
    }
    st = nst;
    cur = nxt;
  }
  return out;
}

/** buy_next.setup's fixed context: values derived from the save, options, the run gold in the income. */
function makeG(gd: GameData, town: Town, opts: BuyNextOpts): G {
  const aim = opts.aim ?? "human";
  const goal = opts.goal ?? "mixed";
  const ctxOpts = { aim, harvestsPerHour: opts.harvestsPerHour, goal, siteMinBp: GOAL_SITE_MIN_BP[goal], staff: {} };
  const ctx0 = makeCtx(gd, town, ctxOpts);
  const { V, why: info } = values(ctx0);
  const runGoldH = opts.goldPerRun === undefined || opts.goldPerRun === null ? info.run_gold_h : opts.goldPerRun * opts.harvestsPerHour;
  const g: G = { gd, V, why: info, hph: opts.harvestsPerHour, aim, goal, runGoldH, pocket0: 0, opts: ctxOpts,
    ctxs: new WeakMap(), results: new Map(), progress: opts.progress, done: 0 };
  g.ctxs.set(town, ctx0);
  return g;
}

/** Of 12 simulated harvests, how many trap a worker in a pocket: `town` (a result's) at `launch`, scored the way
 *  buyNext(gd, base, opts) scores it. For checks: a row's `trapped` must be this for its result's town and launch. */
export function trappedAt(gd: GameData, base: Town, opts: BuyNextOpts, town: Town, launch: Launch): number {
  return pocket(makeG(gd, base, opts), town, launch);
}

/** buy_next.harvester_notes: per saturated harvester, the bundle that would make its upgrade pay. */
function harvesterNotes(g: G, hs: Harvester[], rows: BuyRow[], st: State): Harvester[] {
  for (const h of hs) {
    if (!h.saturated) continue;
    const bs = rows.filter((r) => r.kind === "bundle" && r.id === h.id && r.gain_h !== undefined).sort(rankCmp);
    const good = bs.filter((r) => r.gain_h! >= MIN_GAIN);
    if (good.length) {
      const r = good[0];
      h.bundle = { key: r.key, label: r.label!, gain_h: r.gain_h!, payback_h: r.payback_h ?? null };
      h.text += `; what makes the upgrade pay: ${r.label} (${fmtS1(r.gain_h!)}/h, pays back in ${fmtH(r.payback_h)})`;
    } else if (bs.length) {
      h.bundle = null;
      h.text += `; no upgrade + tiles bundle pays (best ${fmtS1(Math.max(...bs.map((r) => r.gain_h!)))}/h)`;
    } else if (rows.some((r) => r.kind === "bundle" && r.id === h.id)) {
      h.bundle = null;
      h.text += "; every upgrade + tiles bundle traps a worker in a pocket";
    } else if (st.vs.buildings.some((b) => b.id === h.id && b.state === "kNormal" && canUpgrade(g.gd.buildings[str(b.type)], b.upgrade_lvl as number))) {
      h.bundle = null;
      h.text += "; no upgrade + tiles bundle fits (no room for another tile in its range, no tile in range to upgrade)";
    }
  }
  return hs;
}

/** score_bundle on `town` as it stands (no re-layout), for checks: the harvester `hid`'s upgrade with k tiles. */
export function bundleFor(gd: GameData, town: Town, opts: BuyNextOpts, hid: number, k: number): [BuyRow, BuyResult | null] | null {
  const g = makeG(gd, town, opts);
  const st = baseState(g, town, fullLaunch(town, town.last_harvest ?? DEFAULT_LAUNCH));
  g.pocket0 = st.trapped;
  return scoreBundle(g, st, hid, k);
}

/** tools/buy_next.run: the ranked candidates, the ones that could not be ranked, and the order of the next purchases. */
export function buyNext(gd: GameData, town: Town, opts: BuyNextOpts): BuyNextOut {
  const t0 = Date.now();
  const log = opts.log ?? (() => {});
  const g = makeG(gd, town, opts);
  const { aim, goal, V } = g;
  const market = town.buildings.some((b) => b.type === "kMarket" && b.state === "kNormal");
  const launch = fullLaunch(town, town.last_harvest ?? DEFAULT_LAUNCH);
  const now = baseState(g, town, launch);
  let st = now;
  let rl: RelayoutInfo | null = null;
  if (opts.relayout !== null) {
    if (opts.relayout === undefined) g.progress?.(0, 0, "re-laying out the town first (layout search)");
    const found = opts.relayout ?? searchRelayout(g, town, now.launch, log);
    [st, rl] = chooseRelayout(g, now, found);
  }
  g.pocket0 = st.trapped;
  log(`base: ${pyFmtF(st.value, 1)} gold eq./h (${aim} aim, ${pyFmtF(g.hph, 2)} harvests/h)`);
  const { rows, results } = candidates(g, st, log);
  g.results = results;
  const ords = order(g, st, rows, opts.steps ?? 5, log);
  const rk = ranked(rows);
  const rkSet = new Set(rk);
  const isDis = (r: BuyRow) => !!r.dismantled && r.gain_h !== undefined;
  const unval = rows.filter((r) => r.unvalued).sort((a, b) => (a.afford_now ? 0 : 1) - (b.afford_now ? 0 : 1)
    || (a.cost_ge! !== b.cost_ge! ? (a.cost_ge! < b.cost_ge! ? -1 : 1) : 0) || cmpStr(a.key, b.key));
  const clean = (r: BuyRow): BuyRow => ({ ...r, staff_table: (r.staff_table ?? []).map(([c, l]) => [c, l]) });
  return {
    aim, goal, harvests_per_hour: g.hph, harvests_per_hour_source: opts.harvestsPerHourSource ?? "given",
    values: Object.fromEntries(["kGold", "kWheat", "kWood", "kStone", "bp", "xp"].map((k) => [k, V[k]])),
    market, stock: Object.fromEntries(RES4.map((r) => [r, town.resources[r] ?? 0])), income_h: income(g, st.checkRates), run_gold_h: g.runGoldH,
    base: { value: st.check, rates: Object.fromEntries(RES4.map((r) => [r, st.checkRates[r] ?? 0.0])), launch: [st.launch.x, [st.launch.aim[0], st.launch.aim[1]]],
      trapped: st.trapped },
    now: { value: now.check, rates: Object.fromEntries(RES4.map((r) => [r, now.checkRates[r] ?? 0.0])), launch: [now.launch.x, [now.launch.aim[0], now.launch.aim[1]]],
      trapped: now.trapped },
    relayout: rl,
    rows: rk.map(clean),
    dismantle: rows.filter(isDis).map(clean),
    unvalued: unval.map(clean),
    unranked: rows.filter((r) => !rkSet.has(r) && !r.unvalued && !isDis(r)).map(clean),
    order: ords, harvesters: harvesterNotes(g, harvesters(g, st), rows, st), seconds: (Date.now() - t0) / 1000,
    results: Object.fromEntries(results), baseTown: st.vs, nowTown: now.vs,
    baseResult: { town: st.vs, launch: st.launch, value: st.value, rates: st.rates, rel: st.rel, trapped: st.trapped, check: st.check, checkRates: st.checkRates,
      checkRel: st.checkRel },
  };
}

function fmtH(h: number | null | undefined): string {
  if (h === null || h === undefined) return "never";
  return h < 100 ? `${pyFmtF(h, 1)} h` : `${pyFmtF(h, 0)} h`;
}

const pad = (s: string, n: number, right = false) => (right ? s.padStart(n) : s.padEnd(n));

/** tools/buy_next.relayout_lines: the re-layout every purchase is weighed on, or why the town as it stands is the base. */
export function trapLines(out: BuyNextOut): string[] {
  const rl = out.relayout, now = out.now;
  const lines: string[] = [];
  if (rl === null) lines.push("Base: the town as it stands (no re-layout).");
  else if (rl.used) {
    const n = rl.moves!.length;
    lines.push(`Re-layout alone (no purchase): ${fmtS1(rl.gain_h)}/h, moving ${n} building${n !== 1 ? "s" : ""} (layout search, seed ${rl.seed}, `
      + `${rl.iters} trial moves; town now ${pyFmtF(now.value, 0)}/h, re-laid ${pyFmtF(rl.value!, 0)}/h); a worker trapped in a pocket in `
      + `${rl.trapped} of 12 harvests (${now.trapped} now). Every gain below is beyond it, on the `
      + "re-laid town: make the re-layout first (scripts/layout-now.sh).");
    if (rl.trapped) {
      lines.push(`Note: the re-laid town still traps a worker in a pocket in ${rl.trapped} of 12 simulated harvests (${out.aim} aim); a purchase `
        + "that frees him gains that too.");
    }
  } else lines.push(`Re-layout alone: not used, the base is the town as it stands (${rl.why}).`);
  if (now.trapped && !(rl && rl.used)) {
    lines.push(`Note: the town as it stands traps a worker in a pocket in ${now.trapped} of 12 simulated harvests (${out.aim} aim); a purchase `
      + "that frees him gains that too.");
  }
  return lines;
}

/** tools/buy_next.table: the text layout-now prints. */
export function buyNextText(out: BuyNextOut, top = 10): string {
  const hph = out.harvests_per_hour;
  const lines = [
    `BUY NEXT (${out.aim} aim, values in balanced gold equivalents; ${pyFmtF(hph, 2)} harvests/h; base ${pyFmtF(out.base.value, 0)}/h)`,
    "Stock: " + RES4.map((r) => `${out.stock[r]} ${RES_NAME[r]}`).join(", ") + "; income per harvest: "
      + RES4.map((r) => `${pyFmtF(out.income_h[r] / hph, 0)} ${RES_NAME[r]}`).join(", "),
    "Costs valued at the model's values (" + (out.market ? "a Market is built, but its prices are not extracted yet"
      : "no Market: nothing can be bought for gold") + ").",
    ...trapLines(out),
    "",
    `${pad("#", 2, true)} ${pad("buy", 52)} ${pad("cost", 26)} ${pad("gain/h", 7, true)} ${pad("payback", 8, true)} ${pad("afford", 12, true)}`,
  ];
  out.rows.slice(0, top).forEach((r, i) => {
    const af = r.afford_now ? "now" : r.afford_harvests === null ? "never" : `${r.afford_harvests} harvest${r.afford_harvests !== 1 ? "s" : ""}`;
    lines.push(`${pad(String(i + 1), 2, true)} ${pad(r.label!.slice(0, 52), 52)} ${pad(fmtCost(r.cost).slice(0, 26), 26)} `
      + `${pad(fmtS1(r.gain_h!), 7, true)} ${pad(fmtH(r.payback_h), 8, true)} ${pad(af, 12, true)}`);
    lines.push(`   ${pad("", 2)}why: ${r.why}`);
  });
  if (out.order.length) {
    lines.push("", "Order (each step scored again on the town after the steps before it):");
    for (const s of out.order) {
      lines.push(`  ${s.step}. after ${fmtH(s.at_h)} of play` + (s.harvests ? ` (${s.harvests} harvests)` : " (now)")
        + `: ${s.label} for ${fmtCost(s.cost)}, +${fmt1(s.gain_h)}/h, pays back in ${fmtH(s.payback_h)}`);
      if (s.also.length) lines.push("     also scored: " + s.also.map((a) => `${a.label} ${fmtS1(a.gain_h)}/h`).join("; "));
    }
  }
  if (out.dismantle.length) {
    lines.push("", "Only by dismantling (its own effect is not in the model, so this is your call):");
    const ds = out.dismantle.map((r, i) => [r, i] as const).sort((a, b) => b[0].gain_h! - a[0].gain_h! || a[1] - b[1]).slice(0, 3);
    for (const [r] of ds) lines.push(`  ${r.label}: ${fmtS1(r.gain_h!)}/h for ${fmtCost(r.cost)}`);
  }
  if (out.harvesters.length) {
    lines.push("", "Harvesters now:");
    for (const h of out.harvesters) lines.push(`  ${h.text}`);
  }
  if (out.unvalued.length) {
    lines.push("", "Not valued by the economy model (combat and stat buildings; what each does):");
    for (const r of out.unvalued) {
      const af = r.afford_now ? "now" : r.afford_harvests === null ? "never at this income" : `in ${r.afford_harvests} harvest${r.afford_harvests !== 1 ? "s" : ""}`;
      lines.push(`  ${r.label}: ${fmtCost(r.cost)}, affordable ${af}: ` + (r.text!.join(" / ") || "no card text"));
    }
  }
  const sk = out.unranked.filter((r) => r.skip || (r.gain_h !== undefined && r.gain_h < MIN_GAIN));
  if (sk.length) {
    lines.push("", "Not ranked: " + sk.slice(0, 12).map((r) => `${r.label ?? r.name}: ` + (r.skip ? r.skip : `${fmtS1(r.gain_h!)}/h`)).join("; ")
      + (sk.length > 12 ? "; ..." : ""));
  }
  return lines.join("\n");
}

void crewFromSave;
