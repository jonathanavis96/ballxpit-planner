// The AppEngine over engine-rs compiled to WebAssembly, in Web Workers: no adapter, no network. The save is decoded,
// scored and searched in the browser; the built dist/ works from any static server or a file folder.
//   - one service worker: load (decode + map), evaluate, econ, harvestView, aimView, bestLaunch (serialised)
//   - one worker per search seed (seed, seed + 1, ...; layout.py run_searches): the best result is scored again by
//     the service worker at the launch and Gold Mine staff that search found. A search runs synchronously inside its
//     worker, so it cannot read a message until it ends: Stop terminates the search workers (a SharedArrayBuffer flag
//     would need cross-origin isolation, which a file folder or plain static server does not give). Every search sends
//     its best layout so far with its progress, so a stopped search still has a result (types.ts KEEP_BEST), and so
//     does one whose workers are not back OVERDUE after its time
//   - writeSave / checkPlan / upgrades run on the page (fast, no scoring; the writer loads the engine on first use)
// Numbers are layout.py's: it asks the same engine.

import { staffPlanOf, type Leaves, type StaffPlan } from './types';
import { searchReplyOf } from './searchReply';
import { launchSecsOf } from './launchAt';
import type { Engine } from '@ballxpit/engine-wasm';
import type {
  AimViewResult, AppEngine, BestLaunchResult, EconInfo, Evaluation, HarvestViewResult, Layout, MapInfo, Plan, PlanCheck,
  PlannedBuilding, Rot, ScoreOpts, SearchOpts, SearchProgress, SearchResult, Town, UpgradeRow, WriteResult,
  BuyNextOut, BuyNextProgress, BuyNextRequest, BuyNextView, PlayOut, RerollOut, RerollProgress,
} from './types';
import type { BuyNextStep, RoundsPlan, SearchArgs } from './core';
import { BUY_PRIO, buyIn, buyLimit, buyOut, buyProgress, newBuyRun, type BuyTask } from './buyRun';
import type { FoundLayout, HandRate, MoveOrder } from './types';
import { KEEP_BEST, PlanRefused } from './types';
import { upgradeRows } from '../lib/upgrades';
import { signal } from '@preact/signals';
import { freshImport, isStaleChunk, reloadOnce } from '../lib/staleChunk';
import { countSearch } from '../lib/usage';

/** The footer's "Engine: ..." text. */
export const engineName = signal('engine-rs (Rust, WebAssembly) in this browser');

/** The game data the engine starts from (src/data/gamedata.json): its own chunk, fetched when the save writer first
 *  starts, so the first screen does not wait for it. The workers import their own copy (engine.worker.ts 'init'). */
let gamedataP: Promise<unknown> | null = null;
function gamedata(): Promise<unknown> {
  gamedataP ??= freshImport(() => import('../data/gamedata.json')).then((m) => m.default);
  gamedataP.catch(() => { gamedataP = null; });
  return gamedataP;
}

/** The engine on the page, for the save writer (loaded on first use: its own chunk and .wasm file). */
let pageEngine: Promise<Engine> | null = null;
function writer(): Promise<Engine> {
  pageEngine ??= Promise.all([freshImport(() => import('@ballxpit/engine-wasm')), gamedata()]).then(([m, gd]) => m.loadEngine(gd));
  pageEngine.catch(() => { pageEngine = null; });
  return pageEngine;
}

type Reply = { id: number; ok?: boolean; value?: unknown; error?: string; progress?: unknown };

/** One engine worker with request ids. */
class EngineWorker {
  private w: Worker;
  private seq = 0;
  private wait = new Map<number, { res: (v: unknown) => void; rej: (e: Error) => void; progress?: (p: unknown) => void }>();
  constructor() {
    this.w = new Worker(new URL('./engine.worker.ts', import.meta.url), { type: 'module' });
    this.w.onmessage = (e: MessageEvent<Reply>) => {
      const r = e.data;
      const p = this.wait.get(r.id);
      if (!p) return;
      if (r.progress !== undefined) { p.progress?.(r.progress); return; }
      this.wait.delete(r.id);
      if (r.ok) p.res(r.value);
      else {
        // a worker that could not load its own chunks (a deploy since the page opened): reload once for the new build
        if (isStaleChunk(r.error)) reloadOnce();
        p.rej(new Error(r.error ?? 'engine error'));
      }
    };
    this.w.onerror = (e) => this.fail(new Error(e.message || 'The engine worker failed.'));
  }
  private fail(err: Error) {
    for (const p of this.wait.values()) p.rej(err);
    this.wait.clear();
  }
  call<T>(op: string, args: unknown[], progress?: (p: unknown) => void, transfer: Transferable[] = []): { id: number; done: Promise<T> } {
    const id = ++this.seq;
    const done = new Promise<T>((res, rej) => this.wait.set(id, { res: res as (v: unknown) => void, rej, progress }));
    this.w.postMessage({ id, op, args }, transfer);
    return { id, done };
  }
  /** Stop the worker at once, mid-search too; its pending calls reject with `reason`. */
  terminate(reason: Error = stopped()) {
    this.w.terminate();
    this.fail(reason);
  }
}

const stopped = () => new DOMException('Search stopped', 'AbortError');

let svc: EngineWorker | null = null;
/** the service worker's init: every call waits for it, so nothing reaches the worker before the game data */
let svcInit: Promise<unknown> | null = null;
let bytesNow: Uint8Array | null = null;
/** the load bytesNow came from (loadGen moves on as soon as another load starts) */
let bytesGen = 0;
/** counts loads: a search that outlives the save it started on gives no result */
let loadGen = 0;
let lastTown: Town | null = null;

async function service(): Promise<EngineWorker> {
  if (!svc) {
    const w = (svc = new EngineWorker());
    svcInit = w.call('init', []).done;
    // the worker's game data did not arrive (offline) or init failed: the next call starts afresh
    svcInit.catch(() => { if (svc === w) { svc = null; svcInit = null; w.terminate(); } });
  }
  const w = svc;
  await svcInit;
  return w;
}

/** Buy next runs in progress: a new save stops them (their workers hold the old one). */
const buyRuns = new Set<() => void>();

async function call<T>(op: string, args: unknown[]): Promise<T> {
  return (await service()).call<T>(op, args).done;
}

/** Searches side by side, one per seed: every core the browser reports but one, which the page keeps. (Up to 4 Dec it
 *  stopped at 8: a 16-thread PC searched on half its cores.) */
export const MAX_JOBS = 32;
export function parallelJobs(cores = typeof navigator !== 'undefined' ? navigator.hardwareConcurrency : 0): number {
  return Math.max(1, Math.min(MAX_JOBS, (cores || 2) - 1));
}
const defaultJobs = () => parallelJobs();

/** Workers Buy next runs its tasks on: as many. */
const buyJobs = () => parallelJobs();

/** Left at the end of a search's budget for scoring the best layout on the service worker and posting it back: at least
 *  this, more on a machine or town where scoring the editor's layout took longer (finishMs). */
const FINISH_MS = 400;
/** How long the service worker's last score of a layout took (its own time, not the wait for the calls before it). */
let lastEvaluateMs = 0;
const finishMs = (budgetMs: number) => Math.min(Math.max(FINISH_MS, lastEvaluateMs * 1.5), budgetMs * 0.2);
/** Search workers still running this long after the search's time are ended, and the best layout found is used. */
/** After a search is cut short: no further layout it found is checked once this has gone by. */
const ASSESS_MS = 2500;
/** How long the engine looks for the order of moves of a proposal. */
const MOVE_ORDER_MS = 5000;
/** A check that is not back by then (a worker that cannot start, a PC far too slow) is left out. */
const CHECK_MAX_MS = 15_000;
const overdueMs = (budgetMs: number) => Math.max(5000, budgetMs * 0.1);

/** searches running (a stopped one starts warm workers again only when no other search has taken the pool) */
let running = 0;

/** A search worker with the game data and the save loaded (or loading). Kept between searches (`pool`): started when
 *  Optimise opens (engine.warm), reused after a search that ran to its end; Stop terminates the ones in use. */
interface Searcher { w: EngineWorker; ready: Promise<void>; gen: number }
let pool: Searcher[] = [];

function newSearcher(): Searcher {
  const w = new EngineWorker();
  const bytes = bytesNow!;
  const ready = (async () => {
    await w.call('init', []).done;
    await w.call('load', [bytes, true]).done;
  })();
  ready.catch(() => undefined);
  return { w, ready, gen: bytesGen };
}

/** `n` searchers on the current save: warm ones first, new ones for the rest. */
function takeSearchers(n: number): Searcher[] {
  const ok: Searcher[] = [];
  for (const s of pool) {
    if (s.gen === bytesGen && ok.length < n) ok.push(s);
    else if (s.gen !== bytesGen) s.w.terminate();
    else ok.push(s); // spare: back in the pool below
  }
  const use = ok.slice(0, n);
  pool = ok.slice(n);
  while (use.length < n) use.push(newSearcher());
  return use;
}

/** Helper aim: every search scores each layout on one exact harvest at the planned aim (the game's f32 physics, the
 *  helper's fixed frame time: the measured one, else the engine's from the frame rate): the helper writes that aim into the
 *  game, so that run is the harvest (ONE search; helper aim = one exact run everywhere, 4 Dec; notes/deterministic-mode.md).
 *  Hand aim keeps its spread of harvests. */
export function oneRunSeed(o: { aim?: string; frameDt?: number | null }, _k?: number): boolean {
  return o.aim === 'scripted';
}
// (No seed searches by hand in a helper-aim search since 8 Dec 2026: engine-rs onesearch.rs gives the hand seed's place
// to the next exact-aim seed. A hand cannot aim the wedge, and that seed let layouts out of the wedge win the pick.)

/** The helper's native search on this PC (helper/search.py, `bxp web-search`): the same request and answer as a search
 *  in a Web Worker, faster and on every core. state.ts sets it while the connected helper offers it (status.search). */
export interface NativeSearch {
  /** beside: next to the searches it runs already (round 2 beside the whole-budget searches); else those end first */
  start(town: unknown, runs: Record<string, unknown>[], beside?: boolean): Promise<string>;
  /** the helper runs the engine's rounds (status search_rounds: its engine has rounds.rs and start takes beside) */
  rounds?: boolean;
  poll(id: string, since: number[]): Promise<{ seeds: { reports: unknown[]; next: number; done: boolean; result?: unknown; error?: string | null }[] }>;
  /** soft: each search ends at its next report and answers with the best layout found so far; else they are ended */
  stop(id: string, soft?: boolean): Promise<void>;
}
let native: NativeSearch | null = null;
export function setNativeSearch(n: NativeSearch | null) { native = n; }
/** How often the page asks the helper for its searches' reports. */
const NATIVE_POLL_MS = 250;
/** Failed polls in a row that end a search on the helper (one is retried: the helper may be slow for a moment). */
const NATIVE_POLL_MISSES = 5;

interface SearchReply extends StaffPlan {
  layout: Layout; planned: PlannedBuilding[]; total: number; iters: number; movesPerSec: number;
  launch?: SearchResult['launch']; launchExact?: SearchResult['launchExact']; aim?: SearchResult['aim'];
  staff?: Record<number, string>; rank?: [number, number, number]; origin?: string; leaves?: Leaves; aborted: boolean;
  /** engine-rs tidy.rs faults_json: what the layout leaves stranded after the tidy pass, and why ('none': nothing) */
  faults?: string;
  /** the mean of its next harvests' one exact runs (helper aim at the coming harvest's stock): the pick's near-tie break (engine keep::pick_json) */
  nextMean?: number;
  /** its resource tiles inside the building cluster while the rule was on (engine enclosedRule.inside; the pick ranks the fewest first) */
  inside?: number;
  /** its tiles of another resource in a harvester's range (the ring rule's count; 0 with the rule off): the pick ranks it
   *  before the value, under the enclosed count, build first and unlock first (engine keep::pick_json, ringzero) */
  ring?: number;
  /** a round-1 search's hand-over row (engine-rs rounds.rs handover_of) */
  handover?: unknown;
}

/** The searches of one Find a better layout on the helper (NativeSearch): each seed's request made by the service worker
 *  as a Web Worker's search would get it, sent together, their reports passed on as they come, each answer as the Web
 *  Worker's. Past the last end time (hardEnd) they are asked to stop and answer with what they have, as a Web Worker's
 *  search stops on its reports. */
async function nativeRuns<T>(nat: NativeSearch, jobs: number, argsOf: (k: number) => unknown, started: (id: string) => void,
  onReport: (seed: number, p: unknown) => void, settled: (seed: number, r: SearchReply) => T, stale: () => boolean, beside = false): Promise<T[]> {
  const reqs = await Promise.all(Array.from({ length: jobs }, (_, k) => call<{ town: unknown; opts: Record<string, unknown>; hardEnd?: number }>('searchRequest', [argsOf(k)])));
  if (stale()) throw stopped();
  const id = await nat.start(reqs[0].town, reqs.map((r) => r.opts), beside);
  started(id);
  const seeds = reqs.map((r) => r.opts.seed as number);
  const hardEnd = reqs[0].hardEnd;
  const since = seeds.map(() => 0);
  const out: (T | undefined)[] = seeds.map(() => undefined);
  let softStop = false, misses = 0;
  for (;;) {
    if (stale()) throw stopped();
    // a poll that fails (the helper slow for a moment) is asked again from the same place, which gets its reports
    // again (helper/search.py keeps them until a poll asks past them); five in a row end the search
    let r: Awaited<ReturnType<NativeSearch['poll']>>;
    try {
      r = await nat.poll(id, since);
      misses = 0;
    } catch (e) {
      if (stale()) throw stopped();
      if (++misses >= NATIVE_POLL_MISSES) throw e;
      await new Promise((res) => setTimeout(res, NATIVE_POLL_MS * 4));
      continue;
    }
    if (stale()) throw stopped();
    r.seeds.forEach((s, k) => {
      since[k] = s.next;
      for (const p of s.reports) onReport(seeds[k], p);
      if (s.done && out[k] === undefined) {
        if (!s.result) throw new Error(`The helper's search failed: ${s.error ?? 'no answer'}`);
        out[k] = settled(seeds[k], searchReplyOf(s.result));
      }
    });
    if (out.every((x) => x !== undefined)) return out as T[];
    if (!softStop && hardEnd !== undefined && Date.now() >= hardEnd + 250) {
      softStop = true;
      await nat.stop(id, true).catch(() => undefined);
    }
    await new Promise((res) => setTimeout(res, NATIVE_POLL_MS));
  }
}

export const engine: AppEngine = {
  get name() {
    return engineName.value;
  },

  async load(bytes) {
    const s = await service();
    for (const stop of buyRuns) stop();
    loadGen++;
    const gen = loadGen;
    const r = await s.call<{ town: Town; map: MapInfo; econ: EconInfo | null }>('load', [bytes]).done;
    if (gen === loadGen) {
      bytesNow = bytes;
      bytesGen = gen;
      lastTown = r.town;
      // warm search workers hold the last save: give them this one
      const warm = pool.length;
      for (const sr of pool) sr.w.terminate();
      pool = [];
      if (warm) engine.warm?.();
    }
    return r;
  },

  econ: (opts: ScoreOpts) => call<EconInfo | null>('econ', [opts]),

  async evaluate(layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts) {
    const r = await call<Evaluation & { ms?: number }>('evaluate', [layout, planned, opts]);
    if (typeof r.ms === 'number') lastEvaluateMs = r.ms;
    return r;
  },

  async search(start, planned, opts: SearchOpts, onProgress: (p: SearchProgress) => void, signal: AbortSignal) {
    if (!bytesNow) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    // helper aim's one exact run at the coming harvest's stock (layout_now.py --launch-secs: the save's clock + 180 s),
    // fixed once at the start so every search and every check of this run scores on the same stock (onesearch2)
    if (opts.launchSecs === undefined && opts.aim === 'scripted') {
      const ls = launchSecsOf(lastTown?.saved);
      if (ls !== undefined) opts = { ...opts, launchSecs: ls };
    }
    const gen = loadGen;
    const stale = () => signal.aborted || gen !== loadGen;
    // with a helper that offers it, the searches run natively there, one per core (this page needs none of them); the Web
    // Workers only without one, one per core but the page's own
    const nat = native;
    // the one search (Director, 4 Dec 23:5x): its first `jobs` seeds, one per core (engine-rs onesearch.rs: seeds given to the
    // kinds of start in proportion to their win rates)
    const jobs = Math.max(1, opts.jobs ?? (nat ? Math.min(MAX_JOBS, (typeof navigator !== 'undefined' && navigator.hardwareConcurrency) || 2) : defaultJobs()));
    const base = jobs;
    const seconds = Math.max(5, Math.min(3600, opts.seconds ?? 30));
    const plan = (opts.planned ?? []).length > 0;
    const planMs = plan ? Math.max(5, Math.round(seconds / 3)) * 1000 : 0;
    const budgetMs = seconds * 1000 + planMs;
    const t0 = performance.now();
    // Every search stops on the clock, not after its own `seconds`: worker start-up and set-up come out of the budget,
    // and FINISH_MS is left for scoring the best layout, so the result lands on the budget (search-deadline.test.ts).
    const epoch0 = Date.now();
    const finish = finishMs(budgetMs);
    const endAt = epoch0 + (plan ? seconds * 1000 : budgetMs - finish);
    const planEndAt = plan ? epoch0 + budgetMs - finish : undefined;
    running++;
    const where = nat ? 'helper' as const : 'browser' as const;
    const natIds: string[] = [];
    const used = nat ? [] : takeSearchers(jobs);
    type P = { iters: number; elapsedMs?: number; best: number; current: number; phase?: number; harvests?: number; changed?: number[]; found?: Omit<FoundLayout, 'total'>; currentRank?: [number, number, number]; currentLeaves?: Leaves; start?: Omit<FoundLayout, 'total'> };
    // per seed: the latest report, plus what phase 1 ended on (phase 2 counts from zero again)
    const prog = new Map<number, P & { off: { iters: number; harvests: number } }>();
    // per seed: the best layout it has reported so far (a later phase's replaces an earlier one's)
    const found = new Map<number, FoundLayout & { phase: number }>();
    const results = new Map<number, SearchReply>();
    // the searches whose results the search waits for (with rounds: known once round 2 is planned)
    let expected = jobs;
    let startupMs = 0, searchMs = 0, stopping = false;
    /** the engine's line on the rounds (rounds.rs): on or off and why, the hand-over once round 1 is done */
    let roundsWhy: string | undefined;
    /** the current layout, which every search reports before it starts */
    let startFound: FoundLayout | null = null;
    /** how it ranks, once a search has checked it (each does before it starts) */
    let startRank: [number, number, number] | null = null;
    /** what it leaves unbuilt, by name (the same check) */
    let startLeaves: Leaves | null = null;
    /** The layouts found so far, best first: each finished search's result, else the last layout it reported. */
    const foundList = (): (FoundLayout & { phase: number })[] => {
      const c: (FoundLayout & { phase: number })[] = [...found.entries()].filter(([sd]) => !results.has(sd)).map(([, f]) => f);
      for (const r of results.values()) c.push({ layout: r.layout, planned: r.planned, launch: r.launch, staff: r.staff, ...staffPlanOf(r), total: r.total, phase: plan ? 2 : 1 });
      const last = Math.max(0, ...c.map((f) => f.phase));
      return c.filter((f) => f.phase === last).sort((a, b) => b.total - a.total);
    };
    const bestFound = (): FoundLayout | null => {
      const top = foundList()[0];
      if (!top) return null;
      const { phase: _phase, ...f } = top;
      return f;
    };
    // reports go to the page at most four times a second, from the page's own clock: the live stats show the real
    // time against the budget (start-up and finishing included), and a busy page is not flooded with renders
    const report = () => {
      const all = [...prog.values()];
      const top = all.length ? all.reduce((a, b) => (b.best > a.best ? b : a)) : null;
      // phase 3 (checking) shows once every search has left its own searching
      const phases = all.map((p) => p.phase ?? 1);
      const running = phases.filter((q) => q !== 3);
      onProgress({
        iters: all.reduce((n, p) => n + p.off.iters + p.iters, 0), best: top?.best ?? NaN,
        current: all.length ? Math.max(...all.map((p) => p.current)) : NaN, elapsedMs: performance.now() - t0, budgetMs, searches: jobs,
        cores: typeof navigator !== 'undefined' ? navigator.hardwareConcurrency || jobs : jobs,
        harvests: all.reduce((n, p) => n + p.off.harvests + (p.harvests ?? 0), 0),
        changed: top?.changed ?? [], phase: !all.length ? 1 : running.length || all.length < jobs ? Math.max(1, ...running) : 3,
        finishing: results.size >= expected, stopping, found: bestFound(), hand, oneRun, where,
        lines: [...prog.entries()].map(([sd, p]) => `[seed ${sd}] iter ${p.off.iters + p.iters} best ${p.best.toFixed(1)}${p.phase === 2 ? ' (placing planned buildings)' : ''}`),
      });
    };
    const ticker = setInterval(report, 250);
    const oneRun = Array.from({ length: jobs }, (_, k) => k).filter((k) => oneRunSeed(opts, k)).length;
    // (no by-hand comparison any more: it was the hand-aim seed's rate against the others', and there is no hand seed)
    const hand: HandRate | undefined = undefined;
    const endWorkers = () => {
      for (const s of used) s.w.terminate();
      if (nat) for (const id of natIds) void nat.stop(id).catch(() => undefined);
    };
    const keep = () => signal.aborted && signal.reason === KEEP_BEST;
    // Stop: terminate every search worker (each is busy in its synchronous search loop) and settle at once; with
    // KEEP_BEST the best layout found so far is scored first (about as long as scoring the town once)
    let onAbort: () => void = () => undefined;
    const aborted = new Promise<never>((_, rej) => {
      onAbort = () => {
        endWorkers();
        if (keep()) stopping = true;
        rej(stopped());
      };
    });
    aborted.catch(() => undefined);
    signal.addEventListener('abort', onAbort, { once: true });
    let overdue: ReturnType<typeof setTimeout> | undefined;
    const late = new Promise<'late'>((res) => {
      if (!(opts.iters && opts.iters > 0)) overdue = setTimeout(() => res('late'), budgetMs + overdueMs(budgetMs)); // a fixed number of moves runs in full
    });
    let reusable = false;
    const scored = async (f: FoundLayout, cut?: Promise<never>) => {
      const plannedOut: PlannedBuilding[] = f.planned.map((p) => ({ ...p, rot: (((p.rot % 4) + 4) % 4) as Rot }));
      const ev = engine.evaluate({ ...start, ...f.layout }, plannedOut, { ...opts, launch: f.launch ?? opts.launch, staff: f.staff ?? opts.staff, staffing: f.staffing ?? opts.staffing, hutAim: f.hutAim ?? opts.hutAim });
      ev.catch(() => undefined);
      return { plannedOut, evaluation: await (cut ? Promise.race([ev, cut]) : ev) };
    };
    /** The best layout found that a full search's own checks would offer (build first, unlock first, the check score),
     *  scored; the layout the searches started from when they would offer none. Those checks are skipped when a search is
     *  cut short. Each candidate is checked on a worker of its own while it is scored, so this takes about one score. */
    const offered = async (list: (FoundLayout & { phase: number })[]) => {
      const s0 = startFound;
      // while the planned buildings are placed, the layout under them has had the full search's checks already (and
      // they are what the player asked for): nothing to check
      if (list[0].phase === 2) return { f: list[0], leaves: undefined as Leaves | undefined, ...(await scored(list[0])) };
      const above = (a: number[], b: number[]) => { const i = a.findIndex((v, k) => v !== b[k]); return i >= 0 && a[i] < b[i]; };
      // a checked rank without its ring count, to compare with the start's (the searches report the start's rank alone)
      const rk3 = (r: number[]) => [r[0], r[1], r[3]];
      const checker = newSearcher();
      try {
        const rank = async (f: FoundLayout) => {
          await checker.ready;
          return checker.w.call<{ rank: [number, number, number]; ring?: number; leaves?: Leaves }>('assess', [{ ...start, ...f.layout }, f.planned,
            { ...opts, launch: f.launch ?? opts.launch, staff: f.staff ?? opts.staff, staffing: f.staffing ?? opts.staffing, hutAim: f.hutAim ?? opts.hutAim }]).done;
        };
        const t = performance.now();
        // each search reports how its start ranks before it finds anything; without that there is nothing to compare with
        const r0 = s0 ? startRank : null;
        if (!r0) return { f: list[0], leaves: undefined, ...(await scored(list[0])) };
        // The best-ranked of the layouts checked in the time (build first, unlock first, the check score), not the first
        // that ranks above the start: on 4 Dec 17:39 his start left 4 build sites unreached, the best-scoring layout found
        // so far left the same 4, ranked above the start on its score, and was offered while other searches had layouts
        // reaching every site. A layout with no build or unlock problem that ranks above the start ends the checks.
        let best: { f: FoundLayout & { phase: number }; r: number[]; leaves?: Leaves; ev: ReturnType<typeof scored> } | null = null;
        for (const f of list) {
          const ev = scored(f);
          ev.catch(() => undefined);
          // a check that fails, or takes far too long, loses nothing: with nothing checked, the layout is offered as it is
          let timer: ReturnType<typeof setTimeout> | undefined;
          const a = await Promise.race([rank(f), new Promise<null>((res) => { timer = setTimeout(() => res(null), CHECK_MAX_MS); })])
            .catch((e: unknown) => { console.warn('The check of the layout found failed:', (e as Error).message); return null; })
            .finally(() => clearTimeout(timer));
          // the ring rule's count ranks under build first and unlock first, above the score (as the full pick: ringzero)
          const r = a?.rank ? [a.rank[0], a.rank[1], a.ring ?? 0, a.rank[2]] : null;
          if (!r) {
            if (!best) return { f, leaves: undefined, ...(await ev) };
          } else if (!best || above(r, best.r)) {
            best = { f, r, leaves: a?.leaves, ev };
          }
          // (only once it also ranks above the start: the list is by the search's score, the rank by the check's)
          if (best && best.r[0] === 0 && best.r[1] === 0 && best.r[2] === 0 && above(rk3(best.r), r0)) break;
          if (performance.now() - t > ASSESS_MS) break;
        }
        if (best && above(rk3(best.r), r0)) return { f: best.f, leaves: best.leaves, ...(await best.ev) };
        const f = s0 ?? list[0];
        return { f, leaves: s0 ? startLeaves ?? undefined : undefined, ...(await scored(f)) };
      } finally { checker.w.terminate(); }
    };
    const itersNow = () => [...prog.values()].reduce((n, p) => n + p.off.iters + p.iters, 0);
    /** The result of a search that did not run to its end: the best layout found so far, scored. */
    const early = async (wasStopped: boolean): Promise<SearchResult> => {
      const at = performance.now() - t0;
      const { f, plannedOut, evaluation, leaves } = await offered(foundList());
      if (gen !== loadGen || (signal.aborted && !keep())) throw stopped();
      const elapsedMs = performance.now() - t0;
      const iters = itersNow();
      return {
        layout: f.layout, planned: plannedOut, evaluation, iters, movesPerSec: iters ? Math.round(iters / (elapsedMs / 1000)) : 0,
        launch: f.launch, ...staffPlanOf(f), searches: [...prog.entries()].map(([seed, p]) => ({ seed, best: p.best, iters: p.off.iters + p.iters, engine: 'rust' as const })),
        timing: { budgetMs, elapsedMs, startupMs, searchMs: at, finishMs: elapsedMs - at }, stopped: wasStopped, hand, where, leaves,
      };
    };
    try {
      let ready = 0;
      // (oneRun for every helper-aim seed: each is judged on the same one exact run, so the ranks compare)
      const argsOf = (k: number): SearchArgs => ({ start, planned, opts: { ...opts, seed: opts.seed + k, seconds, oneRun: oneRunSeed(opts, k) }, mix: k, mixBase: base, endAt, planEndAt });
      const onReport = (seed: number, p: unknown) => {
        const q = p as P, was = prog.get(seed);
        // the current layout and how it ranks: every search reports the same, before it starts
        if (q.start) { startFound = { ...q.start, total: NaN }; startRank = q.currentRank ?? null; startLeaves = q.currentLeaves ?? null; return; }
        let off = was?.off ?? { iters: 0, harvests: 0 };
        if (was && (was.phase ?? 1) !== 2 && q.phase === 2) off = { iters: was.iters, harvests: was.harvests ?? 0 };
        if (q.found) found.set(seed, { ...q.found, total: q.best, phase: q.phase === 2 ? 2 : 1 });
        prog.set(seed, { ...q, found: undefined, off });
      };
      const settled = (seed: number, r: SearchReply) => {
        results.set(seed, r);
        if (results.size === expected) { searchMs = performance.now() - t0; report(); }
        return { seed, r };
      };
      type Run = { seed: number; args: SearchArgs; w?: Searcher };
      // one group of searches side by side: on the helper (beside: next to the ones it runs already), else each on its
      // own Web Worker
      const group = (list: Run[], beside: boolean, up?: () => void): Promise<{ seed: number; r: SearchReply }[]> => nat
        ? nativeRuns(nat, list.length, (i) => list[i].args, (id) => { natIds.push(id); if (!startupMs) startupMs = performance.now() - t0; up?.(); }, onReport, settled, () => stale(), beside)
        : Promise.all(list.map(async (x) => {
          await x.w!.ready;
          if (++ready === jobs) startupMs = performance.now() - t0;
          const { done: res } = x.w!.w.call<SearchReply>('search', [x.args], (p) => onReport(x.seed, p));
          return settled(x.seed, await res);
        }));
      const seedRun = (k: number, a: SearchArgs = argsOf(k)): Run => ({ seed: opts.seed + k, args: a, w: used[k] });
      // THE ROUNDS (engine-rs rounds.rs; layout.py's run_rounds before, 8 Dec): with 20 minutes or more in helper aim, the
      // seeds that rebuild the town search half the time on half the harvest clock, then as many start again from their two
      // best layouts on the game's clock (the hand-over is the engine's); the other seeds search the whole time beside them.
      // The engine decides; this page only runs the searches it names.
      const rp = plan ? null : await call<RoundsPlan>('roundsPlan', [argsOf(0), jobs]).catch(() => null);
      if (stale()) throw stopped();
      const rounds = !!rp?.on && (!nat || nat.rounds === true);
      roundsWhy = !rp ? undefined : rp.on && !rounds ? 'rounds: off (the helper on this PC is older: update it)' : rp.why;
      let all: Promise<{ seed: number; r: SearchReply }[]>;
      if (!rounds || !rp) {
        all = group(Array.from({ length: jobs }, (_, k) => seedRun(k)), false);
      } else {
        expected = Infinity;
        const endAt1 = epoch0 + Math.round((endAt - epoch0) * rp.share);
        const cont = rp.cont.map((k) => seedRun(k));
        const relay = rp.relay.map((k) => seedRun(k, { ...argsOf(k), engine: rp.round1[String(k)], endAt: endAt1 }));
        let up: () => void = () => undefined;
        const contUp = new Promise<void>((res) => { up = res; });
        const contRun = cont.length ? group(cont, false, up) : (up(), Promise.resolve([]));
        const relayRun = (async () => {
          if (nat) await contUp; // (the helper's first group ends any search before it; the others go beside it)
          const r1 = await group(relay, !!nat && cont.length > 0);
          if (stale()) throw stopped();
          const next = await call<{ note: string; round2: { k: number; seed: number; start: Record<string, { x: number; y: number; rot: number }>; opts: Record<string, unknown> }[] }>('roundsNext',
            [{ relay: r1.map((x, i) => ({ k: rp.relay[i], seed: x.seed, handover: x.r.handover })), opts: { iters: opts.iters } }]);
          if (stale()) throw stopped();
          roundsWhy = `${rp.why}; ${next.note}`;
          const r2: Run[] = next.round2.map((q) => ({ seed: q.seed, w: used[q.k],
            args: { start, planned, opts: { ...opts, seed: q.seed, seconds, oneRun: oneRunSeed(opts, 0) }, engine: { ...q.opts, startLayout: q.start }, endAt, planEndAt } }));
          expected = jobs + r2.length;
          if (results.size >= expected) { searchMs = performance.now() - t0; report(); }
          return [...r1, ...(r2.length ? await group(r2, true) : [])];
        })();
        relayRun.catch(() => undefined);
        all = Promise.all([contRun, relayRun]).then(([a, b]) => [...a, ...b]);
      }
      all.catch(() => undefined);
      const runs = await Promise.race([all, aborted, late]);
      if (runs === 'late') {
        // a search worker did not come back on its time (a PC far too slow or asleep for the checks): end them all
        endWorkers();
        if (stale()) throw stopped();
        if (!bestFound()) throw new Error('The search gave no answer in its time. Try again with more time.');
        const e = early(false);
        e.catch(() => undefined);
        return await Promise.race([e, aborted]);
      }
      if (stale()) throw stopped();
      reusable = true;
      // the searches start from very different layouts: the 64-harvest check every one made of its own best decides (build
      // first, unlock first, the check score), not the search's few harvests; with planned buildings their total does,
      // under build first and unlock first
      // (helper aim at the coming harvest's stock: a near tie at the top goes to the best next harvests; above all, the
      // fewest resource tiles inside the building cluster, and under build first and unlock first the fewest ring rule violations; the rule is the engine's,
      // keep::pick_json, the same one layout.py's `bxp pick` takes)
      const picked = await call<{ pick: number | null }>('pickRows', [{ rows: runs.map((x) => ({ rank: x.r.rank, total: x.r.total, nextMean: x.r.nextMean, inside: x.r.inside, ring: x.r.ring })), byTotal: plan }]);
      if (stale()) throw stopped();
      const best = runs[picked.pick ?? 0];
      const iters = runs.reduce((n, x) => n + x.r.iters, 0);
      const r = best.r;
      // Stop while the best layout is scored settles at once too (the abort has terminated the search workers)
      const { plannedOut, evaluation } = await scored({ layout: r.layout, planned: r.planned, launch: r.launch, staff: r.staff, ...staffPlanOf(r), total: r.total }, aborted);
      if (stale()) throw stopped();
      const elapsedMs = performance.now() - t0;
      const secs = elapsedMs / 1000;
      // the anonymous usage count of a search this browser ran (lib/usage; the helper counts the ones it runs)
      if (!nat) try { countSearch(secs, opts.aim, (opts as { frameDt?: number | null }).frameDt ?? undefined, jobs); } catch { /* never in the way */ }
      return {
        layout: r.layout, planned: plannedOut, evaluation, iters, movesPerSec: iters ? Math.round(iters / secs) : 0,
        launch: r.launch, launchExact: r.launchExact, aim: r.aim, ...staffPlanOf(r),
        searches: runs.map((x) => ({ seed: x.seed, best: x.r.total, iters: x.r.iters, engine: 'rust' as const, origin: x.r.origin })),
        timing: { budgetMs, elapsedMs, startupMs, searchMs, finishMs: elapsedMs - searchMs }, hand, where, leaves: r.leaves, faults: r.faults, rounds: roundsWhy,
      } satisfies SearchResult;
    } catch (e) {
      // Stop, or a worker that failed on its own: the best layout found until then is kept all the same
      if (gen !== loadGen || (signal.aborted && !keep()) || !bestFound()) throw e;
      if (!keep()) console.warn('A search worker failed; the best layout found until then is used:', (e as Error).message);
      endWorkers();
      return await early(keep());
    } finally {
      clearInterval(ticker);
      clearTimeout(overdue);
      signal.removeEventListener('abort', onAbort);
      // workers that ran to the end are idle and still hold this save: keep them for the next search, unless Stop came
      // after they finished (while the best layout was scored): onAbort has terminated them
      if (reusable && !signal.aborted && gen === loadGen) pool.push(...used);
      else endWorkers();
      // Stop ended the warm workers: start new ones, so the next search does not pay for their start
      running--;
      if (signal.aborted && gen === loadGen && keep() && running === 0) engine.warm?.();
    }
  },

  async moveOrder(layout, signal): Promise<MoveOrder> {
    if (!bytesNow) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    const gen = bytesGen;
    const [s] = takeSearchers(1); // a warm search worker when one is idle
    let timer: ReturnType<typeof setTimeout> | undefined;
    let onAbort: () => void = () => undefined;
    let ok = false;
    try {
      const run = (async () => { await s.ready; return s.w.call<MoveOrder>('moveOrder', [layout, MOVE_ORDER_MS]).done; })();
      run.catch(() => undefined);
      const cut = new Promise<never>((_, rej) => {
        onAbort = () => rej(stopped());
        signal.addEventListener('abort', onAbort, { once: true });
        // the engine keeps its own limit; this is for a worker that cannot start or does not answer
        timer = setTimeout(() => rej(new Error('The order of moves was not found in time.')), MOVE_ORDER_MS + 15_000);
      });
      const r = await Promise.race([run, cut]);
      ok = true;
      return r;
    } finally {
      clearTimeout(timer);
      signal.removeEventListener('abort', onAbort);
      if (ok && gen === bytesGen) pool.push(s); else s.w.terminate();
    }
  },

  warm() {
    if (!bytesNow) return;
    const n = defaultJobs();
    pool = pool.filter((s) => (s.gen === bytesGen ? true : (s.w.terminate(), false)));
    while (pool.length < n) pool.push(newSearcher());
  },

  async writeSave(original, plan: Plan): Promise<WriteResult> {
    const eng = await writer();
    try {
      const r = eng.writeSave(original, plan);
      return { bytes: r.bytes, changes: r.changes };
    } catch (e) {
      if ((e as Error).name === 'PlanRefused') throw new PlanRefused((e as Error).message);
      throw e;
    }
  },

  async checkPlan(original, plan): Promise<PlanCheck> {
    const r = (await writer()).checkPlan(original, plan);
    return { ok: r.ok, changes: r.changes, refused: r.reason };
  },

  async upgrades(town: Town): Promise<UpgradeRow[]> {
    return upgradeRows(town ?? lastTown!);
  },

  async reroll(req: BuyNextRequest, onProgress: (p: RerollProgress) => void, signal: AbortSignal): Promise<RerollOut> {
    if (!bytesNow || !lastTown) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    // the characters with upgrades, dealt out over workers of their own (the service worker stays free for the page's
    // scores); each scores its share, the rows are merged. A new save or the signal ends them.
    const slots = (c: Town['chars'][number]) => Object.values(c.harvest_upgrades).reduce((a, x) => a + x, 0);
    const chars = lastTown.chars.filter((c) => c.unlocked && slots(c) >= 1);
    const who = chars.map((c) => c.type);
    const n = Math.max(1, Math.min(parallelJobs(), who.length));
    // the biggest first, each to the least loaded worker (outcomes to score: 13 for one pick, 86 for two, ~100 for more)
    const shares: string[][] = Array.from({ length: n }, () => []);
    const load = new Array<number>(n).fill(0);
    const work = (c: Town['chars'][number]) => [0, 13, 86][slots(c)] ?? 100;
    for (const c of [...chars].sort((a, b) => work(b) - work(a))) {
      const i = load.indexOf(Math.min(...load));
      shares[i]!.push(c.type);
      load[i]! += work(c);
    }
    const ws = shares.map(() => newSearcher());
    const stop = () => { for (const s of ws) s.w.terminate(); };
    signal.addEventListener('abort', stop, { once: true });
    buyRuns.add(stop);
    const done = shares.map(() => 0);
    try {
      const outs = await Promise.all(ws.map(async (s, i) => {
        await s.ready;
        if (signal.aborted) throw stopped();
        return s.w.call<RerollOut>('reroll', [{ ...req, chars: shares[i] }], (p) => {
          done[i] = (p as RerollProgress).done;
          onProgress({ done: done.reduce((a, x) => a + x, 0), total: who.length, what: (p as RerollProgress).what });
        }).done;
      }));
      const first = outs[0]!;
      return {
        ...first,
        rows: outs.flatMap((o) => o.rows).sort((x, y) => y.gainH - x.gainH),
        keep: outs.flatMap((o) => o.keep),
        ms: Math.max(...outs.map((o) => o.ms)),
      };
    } finally {
      signal.removeEventListener('abort', stop);
      buyRuns.delete(stop);
      stop();
    }
  },

  async playOrder(req: BuyNextRequest & { chars?: string[] }, onProgress: (p: RerollProgress) => void, signal: AbortSignal): Promise<PlayOut> {
    if (!bytesNow || !lastTown) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    // the characters dealt out over workers of their own, as reroll; the engine ranks the merged rows again
    // the characters the page lists (req.chars), else every unlocked one
    const who = req.chars ?? lastTown.chars.filter((c) => c.unlocked).map((c) => c.type);
    const n = Math.max(1, Math.min(parallelJobs(), who.length));
    const shares: string[][] = Array.from({ length: n }, (_, i) => who.filter((_c, k) => k % n === i));
    const ws = shares.map(() => newSearcher());
    const stop = () => { for (const s of ws) s.w.terminate(); };
    signal.addEventListener('abort', stop, { once: true });
    buyRuns.add(stop);
    const done = shares.map(() => 0);
    try {
      const outs = await Promise.all(ws.map(async (s, i) => {
        await s.ready;
        if (signal.aborted) throw stopped();
        return s.w.call<PlayOut>('playOrder', [{ ...req, chars: shares[i] }], (p) => {
          done[i] = (p as RerollProgress).done;
          onProgress({ done: done.reduce((a, x) => a + x, 0), total: who.length, what: (p as RerollProgress).what });
        }).done;
      }));
      const rows = await ws[0]!.w.call<PlayOut['rows']>('rankPlay', [outs.flatMap((o) => o.rows)]).done;
      return { ...outs[0]!, rows, ms: Math.max(...outs.map((o) => o.ms)) };
    } finally {
      signal.removeEventListener('abort', stop);
      buyRuns.delete(stop);
      stop();
    }
  },

  async buyNext(req: BuyNextRequest, onProgress: (p: BuyNextProgress) => void, signal: AbortSignal): Promise<BuyNextView> {
    if (!bytesNow) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    // engine-rs's Buy next job (buynext.rs BuyJob): a worker of its own holds the job (its steps are quick; the service
    // worker is busy scoring the town just after a load) and the search workers (kept warm, the save loaded) run its
    // tasks, from every batch it has out at once, one task at a time as a worker comes free. The result does not depend
    // on which worker ran what. Stop ends the task workers at once and keeps the ranking the job has so far. A task
    // that runs far past its time is stopped by the watchdog, its purchase left out, and the run goes on.
    const gen = loadGen;
    const t0 = performance.now();
    const coordS = newSearcher();
    const coord = coordS.w;
    // Stop, or a new save (engine.load), ends the run: one signal for both
    const ctl = new AbortController();
    const stop = () => ctl.abort();
    signal.addEventListener('abort', stop, { once: true });
    buyRuns.add(stop);
    const used = takeSearchers(buyJobs());
    const aborted = new Promise<never>((_, rej) => ctl.signal.addEventListener('abort', () => {
      for (const s of used) s.w.terminate();
      rej(stopped());
    }, { once: true }));
    aborted.catch(() => undefined);
    let ok = false;
    let watch: ReturnType<typeof setInterval> | undefined;
    const run = newBuyRun();
    const skipped: string[] = [], unchecked: string[] = [];
    const st: { view: BuyNextView | null; failed: unknown } = { view: null, failed: null };
    try {
      interface Live { left: number; meta: BuyTask[]; phase: string; json: Promise<string> | null; loaded: Set<EngineWorker> }
      const live = new Map<number, Live>();
      const queue: { id: number; i: number; m: BuyTask; prio: number }[] = [];
      let wake: () => void = () => undefined;
      let more = new Promise<void>((r) => { wake = r; });
      const notify = () => { const w = wake; more = new Promise<void>((r) => { wake = r; }); w(); };
      // a failure ends the run at once (other workers may be deep in a task, or stuck in one)
      let failNow: (e: unknown) => void = () => undefined;
      const failure = new Promise<never>((_, rej) => { failNow = rej; });
      failure.catch(() => undefined);
      const fail = (e: unknown) => { failNow(e); st.failed ??= e; notify(); };
      /** the task each worker is on */
      const busy = new Map<EngineWorker, { id: number; i: number; m: BuyTask; phase: string; t: number; cut: () => void }>();
      let soFar: BuyNextOut | undefined, dirty = false, asking = false, lastAsk = 0;
      const report = () => {
        onProgress({ ...buyProgress(run, performance.now() - t0, used.length, busy.size), what: run.what, skipped: [...skipped], workers: busy.size, soFar });
      };
      // the ranking so far: asked for at most every 600 ms, when there are new rows
      const ask = () => {
        if (!dirty || asking || performance.now() - lastAsk < 600 || st.view) return;
        dirty = false; asking = true; lastAsk = performance.now();
        coord.call<BuyNextView | null>('buyNextSoFar', [false]).done
          .then((v) => { if (v && !st.view && !ctl.signal.aborted) { soFar = v.out; report(); } }, () => undefined)
          .finally(() => { asking = false; });
      };
      const take = (step: BuyNextStep) => {
        // the job's own log (its phases and their times, as `bxp buy-next` prints them): the console's debug level
        for (const m of step.log) console.debug(`[buy next] ${m}`);
        if (step.row) dirty = true;
        if (step.view !== undefined) st.view = step.view;
        if (step.ahead !== undefined) run.ahead = step.ahead;
        if (step.purchases) run.purchases = step.purchases;
        for (const b of step.batches ?? []) {
          live.set(b.id, { left: b.tasks.length, meta: b.tasks, phase: b.phase, json: null, loaded: new Set() });
          const prio = BUY_PRIO[b.phase] ?? 1;
          b.tasks.forEach((m, i) => { queue.push({ id: b.id, i, m, prio }); buyOut(run, b.phase, m); });
        }
        // what the ranking waits on first, the longest first (a long one started last leaves the other cores idle)
        if (step.batches?.length) queue.sort((a, b) => a.prio - b.prio || b.m.w - a.m.w);
        report();
        notify();
      };
      const finish = async (b: Live, id: number, i: number, done: string | null, ms: number | null) => {
        buyIn(run, b.phase, b.meta[i], ms);
        if (b.meta[i].buy && b.meta[i].what) run.what = b.meta[i].what;
        if (--b.left === 0) {
          live.delete(id);
          for (const w of b.loaded) w.call('buyNextDrop', [id]).done.catch(() => undefined);
        }
        take(await coord.call<BuyNextStep>('buyNextDone', [id, i, done]).done);
        ask();
      };
      const work = async (s: Searcher): Promise<void> => {
        await s.ready;
        while (st.view === null && st.failed === null) {
          const it = queue.shift();
          if (!it) { await more; continue; }
          const b = live.get(it.id)!;
          const cut = new Promise<'cut'>((res) => {
            busy.set(s.w, { ...it, phase: b.phase, t: performance.now(), cut: () => res('cut') });
          });
          const task = (async () => {
            if (!b.loaded.has(s.w)) {
              b.json ??= coord.call<string>('buyNextBatch', [it.id]).done;
              const json = await b.json;
              await s.w.call('buyNextLoad', [req, it.id, json]).done;
              b.loaded.add(s.w);
            }
            const on = busy.get(s.w);
            if (on) on.t = performance.now();
            return s.w.call<{ done: string }>('buyNextTask', [it.id, it.i]).done;
          })();
          task.catch(() => undefined); // cut off below, or thrown from the race
          const r = await Promise.race([task, cut]);
          const at = busy.get(s.w)!.t;
          busy.delete(s.w);
          if (r === 'cut') {
            // past its time: this worker is ended (it reads no message inside a task) and another takes its place
            // (what is left out of the ranking, and what is in it but only scored roughly; a search's seed is neither)
            if (it.m.what && b.phase === 'score') skipped.push(it.m.what);
            else if (it.m.what && b.phase === 'deep') unchecked.push(it.m.what);
            console.debug(`[buy next] stopped after ${Math.round((performance.now() - at) / 1000)} s: ${it.m.what || b.phase}`);
            b.loaded.delete(s.w);
            s.w.terminate();
            const n = newSearcher();
            used[used.indexOf(s)] = n;
            await finish(b, it.id, it.i, null, null);
            return work(n);
          }
          await finish(b, it.id, it.i, r.done, performance.now() - at);
        }
      };
      let lastTick = performance.now();
      watch = setInterval(() => {
        const now = performance.now();
        // the computer slept, or the tab did: no task's time
        const slept = now - lastTick - 500;
        lastTick = now;
        if (slept > 2500) for (const b of busy.values()) b.t += slept;
        for (const b of busy.values()) {
          const limit = buyLimit(run, b.phase, b.m);
          if (now - b.t < limit) continue;
          if (b.phase === 'base') fail(new Error('Simulating your town took too long on this computer.'));
          else b.cut();
        }
        ask();
        report();
      }, 500);
      await Promise.race([coordS.ready, aborted]);
      take(await Promise.race([coord.call<BuyNextStep>('buyNextStart', [req]).done, aborted]));
      await Promise.race([Promise.all(used.map((s) => work(s).catch(fail))), aborted, failure]);
      if (gen !== loadGen || (ctl.signal.aborted && !st.view)) throw stopped();
      if (st.failed !== null) throw st.failed;
      ok = true;
      return { ...st.view!, skipped, unchecked };
    } catch (e) {
      // Stop: the ranking so far, with its details (the job's own worker is idle between tasks and answers at once)
      if (gen !== loadGen || !signal.aborted || signal.reason !== KEEP_BEST) throw e;
      const v = await coord.call<BuyNextView | null>('buyNextSoFar', [true]).done.catch(() => null);
      if (gen !== loadGen) throw stopped();
      if (st.view) return { ...(st.view as BuyNextView), skipped, unchecked }; // it ended as Stop came
      if (!v) throw stopped();
      return { ...v, stopped: true, skipped, unchecked };
    } finally {
      clearInterval(watch);
      signal.removeEventListener('abort', stop);
      buyRuns.delete(stop);
      coord.terminate();
      // back to the pool, up to buyJobs() warm workers in all (Optimise's warm() may have added some meanwhile)
      const keep = ok && gen === loadGen ? used.slice(0, Math.max(0, buyJobs() - pool.length)) : [];
      pool.push(...keep);
      for (const s of used) if (!keep.includes(s)) s.w.terminate();
    }
  },

  harvestView: (layout, planned, opts, buildAll = false) => call<HarvestViewResult>('harvestView', [layout, planned, opts, buildAll]),
  aimView: (layout, planned, opts) => call<AimViewResult>('aimView', [layout, planned, opts]),
  bestLaunch: (layout, opts) => call<BestLaunchResult>('bestLaunch', [layout, opts]),
};

// For tests and the console: window.ballxpitEngine.evaluate(...) etc. (no UI depends on it).
(globalThis as { ballxpitEngine?: AppEngine }).ballxpitEngine = engine;
