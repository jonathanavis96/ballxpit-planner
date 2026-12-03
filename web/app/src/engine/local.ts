// The AppEngine over engine-rs compiled to WebAssembly, in Web Workers: no adapter, no network. The save is decoded,
// scored and searched in the browser; the built dist/ works from any static server or a file folder.
//   - one service worker: load (decode + map), evaluate, econ, harvestView, aimView, bestLaunch (serialised)
//   - one worker per search seed (seed, seed + 1, ...; layout.py run_searches): the best result is scored again by
//     the service worker at the launch and Gold Mine staff that search found. A search runs synchronously inside its
//     worker, so it cannot read a message until it ends: Stop terminates the search workers (a SharedArrayBuffer flag
//     would need cross-origin isolation, which a file folder or plain static server does not give)
//   - writeSave / checkPlan / upgrades run on the page (fast, no scoring; the writer loads the engine on first use)
// Numbers are layout.py's: tools/parity_check.py checks engine-rs against the Python tools bit for bit.

import type { Engine } from '@ballxpit/engine-wasm';
import type {
  AimViewResult, AppEngine, BestLaunchResult, EconInfo, Evaluation, HarvestViewResult, Layout, MapInfo, Plan, PlanCheck,
  PlannedBuilding, Rot, ScoreOpts, SearchOpts, SearchProgress, SearchResult, Town, UpgradeRow, WriteResult,
  BuyNextProgress, BuyNextRequest, BuyNextView,
} from './types';
import { PlanRefused } from './types';
import { upgradeRows } from '../lib/upgrades';
import { signal } from '@preact/signals';

/** The footer's "Engine: ..." text. */
export const engineName = signal('engine-rs (Rust, WebAssembly) in this browser');

/** The game data the engine starts from (src/data/gamedata.json): its own chunk, fetched when the save writer first
 *  starts, so the first screen does not wait for it. The workers import their own copy (engine.worker.ts 'init'). */
let gamedataP: Promise<unknown> | null = null;
function gamedata(): Promise<unknown> {
  gamedataP ??= import('../data/gamedata.json').then((m) => m.default);
  gamedataP.catch(() => { gamedataP = null; });
  return gamedataP;
}

/** The engine on the page, for the save writer (loaded on first use: its own chunk and .wasm file). */
let pageEngine: Promise<Engine> | null = null;
function writer(): Promise<Engine> {
  pageEngine ??= Promise.all([import('@ballxpit/engine-wasm'), gamedata()]).then(([m, gd]) => m.loadEngine(gd));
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

/** A new service worker with the current save, in place of one a Buy next step failed on (a wasm panic leaves its
 *  instance unusable: its Buy next job stays borrowed). */
async function renewService(): Promise<void> {
  const old = svc;
  svc = null;
  old?.terminate(new Error('The engine was restarted after an error.'));
  if (bytesNow) await (await service()).call('load', [bytesNow]).done;
}

/** Buy next runs in progress: a new save stops them (their workers hold the old one). */
const buyRuns = new Set<() => void>();

async function call<T>(op: string, args: unknown[]): Promise<T> {
  return (await service()).call<T>(op, args).done;
}

/** Searches side by side: one per seed, at most the cores the browser reports less one (1..8). */
function defaultJobs(): number {
  const n = (typeof navigator !== 'undefined' && navigator.hardwareConcurrency) || 2;
  return Math.max(1, Math.min(8, n - 1));
}

/** Workers Buy next runs its tasks on: the cores the browser reports less one (1..12). */
function buyJobs(): number {
  const n = (typeof navigator !== 'undefined' && navigator.hardwareConcurrency) || 2;
  return Math.max(1, Math.min(12, n - 1));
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

interface SearchReply {
  layout: Layout; planned: PlannedBuilding[]; total: number; iters: number; movesPerSec: number;
  launch?: SearchResult['launch']; launchExact?: SearchResult['launchExact']; aim?: SearchResult['aim'];
  staff?: Record<number, string>; aborted: boolean;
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

  evaluate: (layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts) => call<Evaluation>('evaluate', [layout, planned, opts]),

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
        const { done: res } = sr.w.call<SearchReply>('search', [{ start, planned, opts: { ...opts, seed, seconds }, endAt, planEndAt }], (p) => {
          const q = p as P, was = prog.get(seed);
          let off = was?.off ?? { iters: 0, harvests: 0 };
          if (was && (was.phase ?? 1) === 1 && q.phase === 2) off = { iters: was.iters, harvests: was.harvests ?? 0 };
          prog.set(seed, { ...q, off });
        });
        const r = await res;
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
      const evaluation = await Promise.race([call<Evaluation>('evaluate', [{ ...start, ...r.layout }, plannedOut,
        { ...opts, launch: r.launch ?? opts.launch, staff: r.staff ?? opts.staff }]), aborted]);
      if (stale()) throw stopped();
      const elapsedMs = performance.now() - t0;
      const secs = elapsedMs / 1000;
      return {
        layout: r.layout, planned: plannedOut, evaluation, iters, movesPerSec: iters ? Math.round(iters / secs) : 0,
        launch: r.launch, launchExact: r.launchExact, aim: r.aim,
        searches: runs.map((x) => ({ seed: x.seed, best: x.r.total, iters: x.r.iters, engine: 'rust' as const })),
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

  async buyNext(req: BuyNextRequest, onProgress: (p: BuyNextProgress) => void, signal: AbortSignal): Promise<BuyNextView> {
    if (!bytesNow) throw new Error('No save loaded yet.');
    if (signal.aborted) throw stopped();
    // engine-rs's Buy next job (buynext.rs BuyJob): the service worker holds the job (its steps are quick) and the search
    // workers (kept warm, the save loaded) run its tasks, from every batch it has out at once, one task at a time as a
    // worker comes free; each batch's results go back in task order as soon as it is done, so the result is the
    // one-thread result. Stop terminates the task workers (the job on the service worker is dropped at the next start).
    const gen = loadGen;
    const coord = await service();
    // Stop, or a new save (engine.load), ends the run: one signal for both
    type Step = { batches?: { id: number; tasks: number }[]; log: string[]; view?: BuyNextView };
    const ctl = new AbortController();
    const stop = () => ctl.abort();
    if (signal.aborted) throw stopped();
    signal.addEventListener('abort', stop, { once: true });
    buyRuns.add(stop);
    const used = takeSearchers(buyJobs());
    const onAbort = () => { for (const s of used) s.w.terminate(); };
    ctl.signal.addEventListener('abort', onAbort, { once: true });
    const aborted = new Promise<never>((_, rej) => ctl.signal.addEventListener('abort', () => rej(stopped()), { once: true }));
    aborted.catch(() => undefined);
    let ok = false;
    let coordFailed = false;
    const step = (id: number | null, outs: string[] | null) =>
      coord.call<Step>('buyNextStep', [req, id, outs]).done.catch((e: unknown) => { coordFailed = true; throw e; });
    try {
      interface Live { left: number; outs: string[]; json: Promise<string> | null; loaded: Set<EngineWorker> }
      const live = new Map<number, Live>();
      const queue: [number, number][] = [];
      const st: { view: BuyNextView | null; failed: unknown } = { view: null, failed: null };
      let wake: () => void = () => undefined;
      let more = new Promise<void>((r) => { wake = r; });
      const notify = () => { const w = wake; more = new Promise<void>((r) => { wake = r; }); w(); };
      let done = 0;
      const take = (step: Step) => {
        // the job's own log (its phases and their times, as `bxp buy-next` prints them): the console's debug level
        for (const m of step.log) console.debug(`[buy next] ${m}`);
        if (step.view !== undefined) st.view = step.view;
        for (const b of step.batches ?? []) {
          live.set(b.id, { left: b.tasks, outs: new Array<string>(b.tasks), json: null, loaded: new Set() });
          for (let i = 0; i < b.tasks; i++) queue.push([b.id, i]);
        }
        notify();
      };
      const work = async (s: Searcher) => {
        await s.ready;
        while (st.view === null && st.failed === null) {
          const it = queue.shift();
          if (!it) { await more; continue; }
          const [id, i] = it;
          const b = live.get(id)!;
          if (!b.loaded.has(s.w)) {
            b.json ??= coord.call<string>('buyNextBatch', [id]).done;
            await s.w.call('buyNextLoad', [req, id, await b.json]).done;
            b.loaded.add(s.w);
          }
          const r = await s.w.call<{ done: string; ticks: string[] }>('buyNextTask', [id, i]).done;
          b.outs[i] = r.done;
          for (const what of r.ticks) onProgress({ done: ++done, what });
          if (--b.left === 0) {
            live.delete(id);
            for (const w of b.loaded) w.call('buyNextDrop', [id]).done.catch(() => undefined);
            take(await step(id, b.outs));
          }
        }
      };
      take(await Promise.race([step(null, null), aborted]));
      await Promise.race([Promise.all(used.map((s) => work(s).catch((e: unknown) => { st.failed ??= e; notify(); }))), aborted]);
      if (ctl.signal.aborted || gen !== loadGen) throw stopped();
      if (st.failed !== null) throw st.failed;
      ok = true;
      return st.view!;
    } finally {
      signal.removeEventListener('abort', stop);
      ctl.signal.removeEventListener('abort', onAbort);
      buyRuns.delete(stop);
      // back to the pool, up to buyJobs() warm workers in all (Optimise's warm() may have added some meanwhile)
      const keep = ok && gen === loadGen ? used.slice(0, Math.max(0, buyJobs() - pool.length)) : [];
      pool.push(...keep);
      for (const s of used) if (!keep.includes(s)) s.w.terminate();
      // a failed step leaves the service worker's job borrowed (a wasm panic does not unwind): a new one in its place
      if (coordFailed && svc === coord) await renewService().catch(() => undefined);
    }
  },

  harvestView: (layout, planned, opts, buildAll = false) => call<HarvestViewResult>('harvestView', [layout, planned, opts, buildAll]),
  aimView: (layout, planned, opts) => call<AimViewResult>('aimView', [layout, planned, opts]),
  bestLaunch: (layout, opts) => call<BestLaunchResult>('bestLaunch', [layout, opts]),
};

// For tests and the console: window.ballxpitEngine.evaluate(...) etc. (no UI depends on it).
(globalThis as { ballxpitEngine?: AppEngine }).ballxpitEngine = engine;
