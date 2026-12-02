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
} from './types';
import { PlanRefused } from './types';
import { upgradeRows } from '../lib/upgrades';

const gd = loadGameData(gamedata);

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
/** counts loads: a search that outlives the save it started on gives no result */
let loadGen = 0;
let lastTown: Town | null = null;

async function service(): Promise<EngineWorker> {
  if (!svc) {
    svc = new EngineWorker();
    await svc.call('init', [gamedata]).done;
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

interface SearchReply {
  layout: Layout; planned: PlannedBuilding[]; total: number; iters: number; movesPerSec: number;
  launch?: SearchResult['launch']; launchExact?: SearchResult['launchExact']; aim?: SearchResult['aim'];
  staff?: Record<number, string>; aborted: boolean;
}

export const engine: AppEngine = {
  name: 'web/engine in this browser (Web Workers, no adapter)',

  async load(bytes) {
    const s = await service();
    loadGen++;
    const r = await s.call<{ town: Town; map: MapInfo; econ: EconInfo | null }>('load', [bytes]).done;
    bytesNow = bytes;
    lastTown = r.town;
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
    const budgetMs = (seconds + (plan ? Math.max(5, Math.round(seconds / 3)) : 0)) * 1000;
    const t0 = performance.now();
    const workers: EngineWorker[] = [];
    type P = { iters: number; best: number; current: number; phase?: number; harvests?: number; changed?: number[] };
    // per seed: the latest report, plus what phase 1 ended on (phase 2 counts from zero again)
    const prog = new Map<number, P & { off: { iters: number; harvests: number } }>();
    const report = () => {
      const all = [...prog.values()];
      const top = all.reduce((a, b) => (b.best > a.best ? b : a));
      onProgress({
        iters: all.reduce((n, p) => n + p.off.iters + p.iters, 0), best: top.best,
        current: Math.max(...all.map((p) => p.current)), elapsedMs: performance.now() - t0, budgetMs, searches: jobs,
        cores: typeof navigator !== 'undefined' ? navigator.hardwareConcurrency || jobs : jobs,
        harvests: all.reduce((n, p) => n + p.off.harvests + (p.harvests ?? 0), 0),
        changed: top.changed ?? [], phase: Math.max(...all.map((p) => p.phase ?? 1)),
        lines: [...prog.entries()].map(([sd, p]) => `[seed ${sd}] iter ${p.off.iters + p.iters} best ${p.best.toFixed(1)}${p.phase === 2 ? ' (placing planned buildings)' : ''}`),
      });
    };
    // Stop: terminate every search worker (each is busy in its synchronous search loop) and settle at once
    let onAbort: () => void = () => undefined;
    const aborted = new Promise<never>((_, rej) => {
      onAbort = () => {
        for (const w of workers) w.terminate();
        rej(stopped());
      };
    });
    aborted.catch(() => undefined);
    signal.addEventListener('abort', onAbort, { once: true });
    try {
      const all = Promise.all(Array.from({ length: jobs }, async (_, k) => {
        const w = new EngineWorker();
        workers.push(w);
        await w.call('init', [gamedata]).done;
        await w.call('load', [bytesNow]).done;
        const seed = opts.seed + k;
        const { done } = w.call<SearchReply>('search', [{ start, planned, opts: { ...opts, seed, seconds } }], (p) => {
          const q = p as P, was = prog.get(seed);
          let off = was?.off ?? { iters: 0, harvests: 0 };
          if (was && (was.phase ?? 1) === 1 && q.phase === 2) off = { iters: was.iters, harvests: was.harvests ?? 0 };
          prog.set(seed, { ...q, off });
          report();
        });
        return { seed, r: await done };
      }));
      all.catch(() => undefined);
      const runs = await Promise.race([all, aborted]);
      if (stale()) throw stopped();
      const best = runs.reduce((a, b) => (b.r.total > a.r.total ? b : a));
      const iters = runs.reduce((n, x) => n + x.r.iters, 0);
      const r = best.r;
      const plannedOut: PlannedBuilding[] = r.planned.map((p) => ({ ...p, rot: (((p.rot % 4) + 4) % 4) as Rot }));
      const evaluation = await call<Evaluation>('evaluate', [{ ...start, ...r.layout }, plannedOut,
        { ...opts, launch: r.launch ?? opts.launch, staff: r.staff ?? opts.staff }]);
      if (stale()) throw stopped();
      const secs = (performance.now() - t0) / 1000;
      return {
        layout: r.layout, planned: plannedOut, evaluation, iters, movesPerSec: iters ? Math.round(iters / secs) : 0,
        launch: r.launch, launchExact: r.launchExact, aim: r.aim,
        searches: runs.map((x) => ({ seed: x.seed, best: x.r.total, iters: x.r.iters })),
      } satisfies SearchResult;
    } finally {
      signal.removeEventListener('abort', onAbort);
      for (const w of workers) w.terminate();
    }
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

  harvestView: (layout, planned, opts, buildAll = false) => call<HarvestViewResult>('harvestView', [layout, planned, opts, buildAll]),
  aimView: (layout, planned, opts) => call<AimViewResult>('aimView', [layout, planned, opts]),
  bestLaunch: (layout, opts) => call<BestLaunchResult>('bestLaunch', [layout, opts]),
};

// For tests and the console: window.ballxpitEngine.evaluate(...) etc. (no UI depends on it).
(globalThis as { ballxpitEngine?: AppEngine }).ballxpitEngine = engine;
