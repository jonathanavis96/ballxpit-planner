// The AppEngine over web/engine (the TypeScript port of tools/), in Web Workers: no adapter, no network. The save is
// decoded, scored and searched in the browser; the built dist/ works from any static server or a file folder.
//   - one service worker: load (decode + map), evaluate, econ, harvestView, aimView, bestLaunch (serialised)
//   - one worker per search seed (seed, seed + 1, ...; layout.py run_searches): the best result is scored again by
//     the service worker at the launch and Gold Mine staff that search found. A search runs synchronously inside its
//     worker, so it cannot read a message until it ends: Stop terminates the search workers (a SharedArrayBuffer flag
//     would need cross-origin isolation, which a file folder or plain static server does not give)
//   - writeSave / checkPlan / upgrades run on the page (fast, no scoring)
// Numbers are layout.py's: tools/parity_check.py checks web/engine against the Python tools bit for bit.

import gamedata from '@ballxpit/engine/data/gamedata.json';
import { checkPlan as engineCheckPlan, loadGameData, writeSave as engineWriteSave, PlanRefused as EnginePlanRefused } from '@ballxpit/engine';
import type {
  AimViewResult, AppEngine, BestLaunchResult, EconInfo, Evaluation, HarvestViewResult, Layout, MapInfo, Plan, PlanCheck,
  PlannedBuilding, Rot, ScoreOpts, SearchOpts, SearchProgress, SearchResult, Town, UpgradeRow, WriteResult,
  BuyNextProgress, BuyNextRequest, BuyNextView,
} from './types';
import { PlanRefused } from './types';
import { upgradeRows } from '../lib/upgrades';
import { signal } from '@preact/signals';
import { engineChoice } from './flags';
import { type EngineStatus, engineLabel } from './rust';

const gd = loadGameData(gamedata);

/** The engine every worker is asked for (engine-rs in WebAssembly unless ?engine=ts; flags.ts). */
const choice = engineChoice();
/** What actually ran (the workers' replies): the footer shows engineName. */
const status = signal<EngineStatus>({ choice });
/** The footer's "Engine: ..." text, updated whenever a worker reports which engine ran (or that it fell back). */
export const engineName = signal(engineLabel(status.value));
function ranOn(part: 'score' | 'search', engine: 'rust' | 'ts' | undefined, note?: string) {
  if (!engine) return;
  status.value = { ...status.value, [part]: { engine, note } };
  engineName.value = engineLabel(status.value);
}
function tagged<T extends { engine?: 'rust' | 'ts'; engineNote?: string }>(v: T): T {
  ranOn('score', v.engine, v.engineNote);
  return v;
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
      else p.rej(new Error(r.error ?? 'engine error'));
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
let bytesNow: Uint8Array | null = null;
/** the load bytesNow came from (loadGen moves on as soon as another load starts) */
let bytesGen = 0;
/** counts loads: a search that outlives the save it started on gives no result */
let loadGen = 0;
let lastTown: Town | null = null;

async function service(): Promise<EngineWorker> {
  if (!svc) {
    svc = new EngineWorker();
    const r = await svc.call<{ engine: 'rust' | 'ts'; note?: string }>('init', [gamedata, choice]).done;
    ranOn('score', r.engine, r.note);
  }
  return svc;
}

async function call<T>(op: string, args: unknown[]): Promise<T> {
  return (await service()).call<T>(op, args).done;
}

/** Searches side by side: one per seed, at most the cores the browser reports less one (1..8). */
function defaultJobs(): number {
  const n = (typeof navigator !== 'undefined' && navigator.hardwareConcurrency) || 2;
  return Math.max(1, Math.min(8, n - 1));
}

/** Left at the end of a search's budget for scoring the best layout on the service worker and posting it back. */
const FINISH_MS = 400;

/** A search worker with the game data and the save loaded (or loading). Kept between searches (`pool`): started when
 *  Optimise opens (engine.warm), reused after a search that ran to its end; Stop terminates the ones in use. */
interface Searcher { w: EngineWorker; ready: Promise<void>; gen: number }
let pool: Searcher[] = [];

function newSearcher(): Searcher {
  const w = new EngineWorker();
  const bytes = bytesNow!;
  const ready = (async () => {
    await w.call('init', [gamedata, choice]).done;
    await w.call('load', [bytes]).done;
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

interface SearchReply {
  layout: Layout; planned: PlannedBuilding[]; total: number; iters: number; movesPerSec: number;
  launch?: SearchResult['launch']; launchExact?: SearchResult['launchExact']; aim?: SearchResult['aim'];
  staff?: Record<number, string>; aborted: boolean;
  /** which engine ran it ('rust': engine-rs in WebAssembly, 'ts': web/engine) and why it fell back, if it did */
  engine?: 'rust' | 'ts'; note?: string;
}

export const engine: AppEngine = {
  get name() {
    return engineName.value;
  },

  async load(bytes) {
    const s = await service();
    loadGen++;
    const gen = loadGen;
    const r = await s.call<{ town: Town; map: MapInfo; econ: EconInfo | null; engine?: 'rust' | 'ts'; engineNote?: string }>('load', [bytes]).done;
    ranOn('score', r.engine, r.engineNote);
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

  evaluate: async (layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts) => tagged(await call<Evaluation>('evaluate', [layout, planned, opts])),

  async search(start, planned, opts: SearchOpts, onProgress: (p: SearchProgress) => void, signal: AbortSignal) {
    if (!bytesNow) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    const gen = loadGen;
    const stale = () => signal.aborted || gen !== loadGen;
    const jobs = Math.max(1, opts.jobs ?? defaultJobs());
    const seconds = Math.max(5, Math.min(3600, opts.seconds ?? 30));
    const plan = (opts.planned ?? []).length > 0;
    const planMs = plan ? Math.max(5, Math.round(seconds / 3)) * 1000 : 0;
    const budgetMs = seconds * 1000 + planMs;
    const t0 = performance.now();
    // Every search stops on the clock, not after its own `seconds`: worker start-up and set-up come out of the budget,
    // and FINISH_MS is left for scoring the best layout, so the result lands on the budget (search-deadline.test.ts).
    const epoch0 = Date.now();
    const endAt = epoch0 + (plan ? seconds * 1000 : budgetMs - FINISH_MS);
    const planEndAt = plan ? epoch0 + budgetMs - FINISH_MS : undefined;
    const used = takeSearchers(jobs);
    type P = { iters: number; best: number; current: number; phase?: number; harvests?: number; changed?: number[] };
    // per seed: the latest report, plus what phase 1 ended on (phase 2 counts from zero again)
    const prog = new Map<number, P & { off: { iters: number; harvests: number } }>();
    let done = 0;
    let startupMs = 0, searchMs = 0;
    // reports go to the page at most four times a second, from the page's own clock: the live stats show the real
    // time against the budget (start-up and finishing included), and a busy page is not flooded with renders
    const report = () => {
      const all = [...prog.values()];
      const top = all.length ? all.reduce((a, b) => (b.best > a.best ? b : a)) : null;
      onProgress({
        iters: all.reduce((n, p) => n + p.off.iters + p.iters, 0), best: top?.best ?? NaN,
        current: all.length ? Math.max(...all.map((p) => p.current)) : NaN, elapsedMs: performance.now() - t0, budgetMs, searches: jobs,
        cores: typeof navigator !== 'undefined' ? navigator.hardwareConcurrency || jobs : jobs,
        harvests: all.reduce((n, p) => n + p.off.harvests + (p.harvests ?? 0), 0),
        changed: top?.changed ?? [], phase: all.length ? Math.max(...all.map((p) => p.phase ?? 1)) : 1,
        finishing: done === jobs,
        lines: [...prog.entries()].map(([sd, p]) => `[seed ${sd}] iter ${p.off.iters + p.iters} best ${p.best.toFixed(1)}${p.phase === 2 ? ' (placing planned buildings)' : ''}`),
      });
    };
    const ticker = setInterval(report, 250);
    // Stop: terminate every search worker (each is busy in its synchronous search loop) and settle at once
    let onAbort: () => void = () => undefined;
    const aborted = new Promise<never>((_, rej) => {
      onAbort = () => {
        for (const s of used) s.w.terminate();
        rej(stopped());
      };
    });
    aborted.catch(() => undefined);
    signal.addEventListener('abort', onAbort, { once: true });
    let reusable = false;
    try {
      let ready = 0;
      const all = Promise.all(used.map(async (sr, k) => {
        await sr.ready;
        if (++ready === jobs) startupMs = performance.now() - t0;
        const seed = opts.seed + k;
        const { done: res } = sr.w.call<SearchReply>('search', [{ start, planned, opts: { ...opts, seed, seconds }, endAt, planEndAt }, choice], (p) => {
          const q = p as P, was = prog.get(seed);
          let off = was?.off ?? { iters: 0, harvests: 0 };
          if (was && (was.phase ?? 1) === 1 && q.phase === 2) off = { iters: was.iters, harvests: was.harvests ?? 0 };
          prog.set(seed, { ...q, off });
        });
        const r = await res;
        ranOn('search', r.engine, r.note);
        if (++done === jobs) { searchMs = performance.now() - t0; report(); }
        return { seed, r };
      }));
      all.catch(() => undefined);
      const runs = await Promise.race([all, aborted]);
      if (stale()) throw stopped();
      reusable = true;
      const best = runs.reduce((a, b) => (b.r.total > a.r.total ? b : a));
      const iters = runs.reduce((n, x) => n + x.r.iters, 0);
      const r = best.r;
      const plannedOut: PlannedBuilding[] = r.planned.map((p) => ({ ...p, rot: (((p.rot % 4) + 4) % 4) as Rot }));
      // Stop while the best layout is scored settles at once too (the abort has terminated the search workers)
      const evaluation = tagged(await Promise.race([call<Evaluation>('evaluate', [{ ...start, ...r.layout }, plannedOut,
        { ...opts, launch: r.launch ?? opts.launch, staff: r.staff ?? opts.staff }]), aborted]));
      if (stale()) throw stopped();
      const elapsedMs = performance.now() - t0;
      const secs = elapsedMs / 1000;
      return {
        layout: r.layout, planned: plannedOut, evaluation, iters, movesPerSec: iters ? Math.round(iters / secs) : 0,
        launch: r.launch, launchExact: r.launchExact, aim: r.aim,
        searches: runs.map((x) => ({ seed: x.seed, best: x.r.total, iters: x.r.iters, engine: x.r.engine, note: x.r.note })),
        timing: { budgetMs, elapsedMs, startupMs, searchMs, finishMs: elapsedMs - searchMs },
      } satisfies SearchResult;
    } finally {
      clearInterval(ticker);
      signal.removeEventListener('abort', onAbort);
      // workers that ran to the end are idle and still hold this save: keep them for the next search, unless Stop came
      // after they finished (while the best layout was scored): onAbort has terminated them
      if (reusable && !signal.aborted && gen === loadGen) pool.push(...used);
      else for (const s of used) s.w.terminate();
    }
  },

  warm() {
    if (!bytesNow) return;
    const n = defaultJobs();
    pool = pool.filter((s) => (s.gen === bytesGen ? true : (s.w.terminate(), false)));
    while (pool.length < n) pool.push(newSearcher());
  },

  async writeSave(original, plan: Plan): Promise<WriteResult> {
    try {
      const r = engineWriteSave(original, plan, gd);
      return { bytes: r.bytes, changes: r.changes };
    } catch (e) {
      if (e instanceof EnginePlanRefused) throw new PlanRefused(e.message);
      throw e;
    }
  },

  async checkPlan(original, plan): Promise<PlanCheck> {
    const r = engineCheckPlan(original, plan, gd);
    return { ok: r.ok, changes: r.changes, refused: r.reason };
  },

  async upgrades(town: Town): Promise<UpgradeRow[]> {
    return upgradeRows(town ?? lastTown!);
  },

  async buyNext(req: BuyNextRequest, onProgress: (p: BuyNextProgress) => void, signal: AbortSignal): Promise<BuyNextView> {
    if (!bytesNow) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    // its own worker, so the map and the score stay responsive; Stop (or leaving the sheet) terminates it.
    // Buy next runs on web/engine ('ts'): engine-rs has no buyNext (nor checkRuns) yet
    const w = new EngineWorker();
    const onAbort = () => w.terminate();
    signal.addEventListener('abort', onAbort, { once: true });
    try {
      await w.call('init', [gamedata, 'ts']).done;
      await w.call('load', [bytesNow]).done;
      return await w.call<BuyNextView>('buyNext', [req], (p) => onProgress(p as BuyNextProgress)).done;
    } finally {
      signal.removeEventListener('abort', onAbort);
      w.terminate();
    }
  },

  harvestView: async (layout, planned, opts, buildAll = false) => tagged(await call<HarvestViewResult>('harvestView', [layout, planned, opts, buildAll])),
  aimView: (layout, planned, opts) => call<AimViewResult>('aimView', [layout, planned, opts]),
  bestLaunch: (layout, opts) => call<BestLaunchResult>('bestLaunch', [layout, opts]),
};

// For tests and the console: window.ballxpitEngine.evaluate(...) etc. (no UI depends on it).
(globalThis as { ballxpitEngine?: AppEngine }).ballxpitEngine = engine;
