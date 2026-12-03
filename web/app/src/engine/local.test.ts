// Stop must stop a search at once. A search runs synchronously inside its Web Worker and reads no message until it
// ends, so the fake worker here does the same: once it starts a search in 'busy' mode it never answers anything.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import type { AppEngine } from './types';

type Msg = { id: number; op: string; args: unknown[] };

class FakeWorker {
  static all: FakeWorker[] = [];
  static searchMode: 'busy' | 'answer' | 'slow' = 'busy';
  /** how long the service worker takes to score the best layout (ms) */
  static evaluateMs = 1;
  /** every search message, in the order sent */
  static searches: Msg[] = [];
  /** while set (gate()), 'evaluate' and 'slow' search replies wait for it: a test decides when they come, not the
   * machine's speed */
  static hold: Promise<void> | null = null;
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onerror: ((e: { message: string }) => void) | null = null;
  terminated = false;
  ops: string[] = [];
  msgs: Msg[] = [];
  private busy = false;
  constructor() { FakeWorker.all.push(this); }
  postMessage(m: Msg) {
    if (this.terminated) return;
    this.ops.push(m.op);
    this.msgs.push(m);
    if (m.op === 'search') FakeWorker.searches.push(m);
    if (this.busy) return; // inside a synchronous search loop: the message waits for the search to end
    if (m.op === 'search' && FakeWorker.searchMode === 'busy') { this.busy = true; return; }
    const slow = m.op === 'search' && FakeWorker.searchMode === 'slow';
    const reply = () => setTimeout(() => {
      if (this.terminated) return;
      this.onmessage?.({ data: { id: m.id, ok: true, value: answer(m) } });
    }, slow ? 60 : m.op === 'evaluate' ? FakeWorker.evaluateMs : 1);
    if (FakeWorker.hold && (slow || m.op === 'evaluate')) void FakeWorker.hold.then(reply);
    else reply();
  }
  terminate() { this.terminated = true; }
}

function answer(m: Msg): unknown {
  switch (m.op) {
    case 'load': return { town: {}, map: {}, econ: null };
    case 'search': return { layout: { 1: { x: 2, y: 3, rot: 0 } }, planned: [], total: 10, iters: 5, movesPerSec: 1, aborted: false };
    case 'evaluate': return { score: { total: 10, metrics: [] } };
    default: return true;
  }
}

let engine: AppEngine;
const searchWorkers = () => FakeWorker.all.filter((w) => w.ops.includes('search'));
// How long a step may take before the test calls it hung. Only a bound for a hang: a step that should be at once is
// checked with its own short bound, which never depends on the machine's speed (an abort settles in microtasks, before
// any timer). 12 runs at once at load ~40 (3 Dec) took over 1 s for a whole search and over 10 s for beforeAll.
const HUNG_MS = 10_000;
vi.setConfig({ testTimeout: 3 * HUNG_MS, hookTimeout: 3 * HUNG_MS });
const until = async (ok: () => boolean, ms = HUNG_MS) => {
  const t0 = Date.now();
  while (!ok()) {
    if (Date.now() - t0 > ms) throw new Error('timed out');
    await new Promise((r) => setTimeout(r, 2));
  }
};
/** The promise's outcome, or 'still running' when it has not settled within `ms`. */
const settled = <T>(p: Promise<T>, ms: number) => Promise.race([
  p.then((v) => ({ value: v }), (e: Error) => ({ error: e })),
  new Promise<'still running'>((r) => setTimeout(() => r('still running'), ms)),
]);

beforeAll(async () => {
  (globalThis as { Worker?: unknown }).Worker = FakeWorker;
  ({ engine } = await import('./local'));
  await engine.load(new Uint8Array([1, 2, 3]));
}, 3 * HUNG_MS);
afterEach(() => { FakeWorker.searchMode = 'busy'; FakeWorker.evaluateMs = 1; FakeWorker.hold = null; vi.restoreAllMocks(); });
/** Replaces the wall clock (Date.now) for the rest of the test with one that starts at the returned time and moves
 * 5 ms on every read: the end times a search hands its workers are then exact, however long the machine takes (a test
 * that read Date.now itself and compared failed under load on 3 Dec when the millisecond ticked in between), and a
 * search that read the clock twice (each worker from its own start) would hand out different end times. */
const steppedClock = () => {
  const t = 1_800_000_000_000;
  let reads = 0;
  vi.spyOn(Date, 'now').mockImplementation(() => t + 5 * reads++);
  return t;
};
/** Holds 'evaluate' and 'slow' search replies until the returned function is called. */
const gate = () => {
  let open: () => void = () => undefined;
  FakeWorker.hold = new Promise<void>((r) => { open = r; });
  return () => { FakeWorker.hold = null; open(); };
};

describe('local engine search: Stop', () => {
  it('settles at once with an AbortError and terminates the busy search workers', async () => {
    FakeWorker.all = FakeWorker.all.filter((w) => !w.ops.includes('search'));
    const ac = new AbortController();
    const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 3 }, () => undefined, ac.signal);
    await until(() => searchWorkers().length === 3);
    ac.abort();
    const out = await settled(run, 200);
    expect(out).not.toBe('still running');
    expect((out as { error?: Error }).error?.name).toBe('AbortError');
    expect(searchWorkers().every((w) => w.terminated)).toBe(true);
  });

  it('stops before the workers have started searching', async () => {
    const ac = new AbortController();
    const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 2 }, () => undefined, ac.signal);
    ac.abort();
    const out = await settled(run, 200);
    expect((out as { error?: Error }).error?.name).toBe('AbortError');
  });

  it('leaves the engine usable: the next search runs to its result', async () => {
    const ac = new AbortController();
    const first = engine.search({}, [], { seed: 1, seconds: 300, jobs: 2 }, () => undefined, ac.signal);
    await until(() => searchWorkers().filter((w) => !w.terminated).length === 2);
    ac.abort();
    await expect(first).rejects.toMatchObject({ name: 'AbortError' });

    FakeWorker.searchMode = 'answer';
    const out = await settled(engine.search({}, [], { seed: 4, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal), HUNG_MS);
    expect(out).not.toBe('still running');
    const r = (out as { value: { layout: unknown; searches: { seed: number }[] } }).value;
    expect(r.layout).toEqual({ 1: { x: 2, y: 3, rot: 0 } });
    expect(r.searches.map((s) => s.seed)).toEqual([4, 5]);
  });

  // Codex P2 on PR #10: Stop during the final score terminated the search workers, but they had already been marked
  // reusable and went back into the pool, so the next search posted to dead workers and never finished.
  it('Stop while the best layout is being scored keeps no dead workers: the next search runs to its result', async () => {
    FakeWorker.searchMode = 'answer';
    const release = gate(); // the best layout's score answers only after Stop, however slow the machine
    const evaluates = () => FakeWorker.all.reduce((n, w) => n + w.ops.filter((o) => o === 'evaluate').length, 0);
    const before = evaluates();
    const ac = new AbortController();
    const first = engine.search({}, [], { seed: 1, seconds: 5, jobs: 2 }, () => undefined, ac.signal);
    await until(() => evaluates() === before + 1);
    ac.abort();
    const stop = await settled(first, 75); // at once, not when the score ends
    expect((stop as { error?: Error }).error?.name).toBe('AbortError');

    release();
    const out = await settled(engine.search({}, [], { seed: 7, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal), HUNG_MS);
    expect(out).not.toBe('still running');
    expect((out as { value: { searches: { seed: number }[] } }).value.searches.map((s) => s.seed)).toEqual([7, 8]);
  });

  it('gives no result when another save is loaded while it runs', async () => {
    FakeWorker.searchMode = 'slow';
    // (search workers that finished a search are kept and reused, so count searches, not workers)
    const searches = () => FakeWorker.all.reduce((n, w) => n + w.ops.filter((o) => o === 'search').length, 0);
    const before = searches();
    const release = gate(); // the searches answer only after the other save is loaded, however slow the machine
    const run = engine.search({}, [], { seed: 1, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal);
    await until(() => searches() === before + 2);
    await engine.load(new Uint8Array([9, 9]));
    release();
    const out = await settled(run, HUNG_MS);
    expect(out).not.toBe('still running');
    expect((out as { error?: Error }).error?.name).toBe('AbortError');
  });
});

describe('local engine search: the budget', () => {
  // The slow-Optimise bug (2 Dec): each search worker was told "search for S seconds" and counted them from when its
  // own search started, after the worker had started and loaded the save, then wrote an aim report; the page then
  // scored the best layout. A 10 s search took 15 s here and far longer on a busy page. Now every worker gets the same
  // wall-clock end, inside the budget, with time left to score the result.
  it('gives every search worker one end time, inside the budget, leaving time to score the result', async () => {
    FakeWorker.searchMode = 'answer';
    const t0 = steppedClock();
    await engine.search({}, [], { seed: 1, seconds: 10, jobs: 3 }, () => undefined, new AbortController().signal);
    const args = FakeWorker.searches.slice(-3)
      .map((m) => m.args[0] as { endAt?: number; planEndAt?: number });
    expect(args).toHaveLength(3);
    const ends = new Set(args.map((a) => a.endAt));
    expect(ends.size).toBe(1);
    const endAt = args[0].endAt!;
    expect(endAt).toBeGreaterThan(t0 + 9000);
    expect(endAt).toBeLessThanOrEqual(t0 + 10000 - 300);
    expect(args[0].planEndAt).toBeUndefined();
  });

  it('with planned buildings: the main search ends first, the planned-building search by the end of the budget', async () => {
    FakeWorker.searchMode = 'answer';
    const t0 = steppedClock();
    await engine.search({}, [], { seed: 1, seconds: 30, jobs: 1, planned: ['kWheatField'] }, () => undefined, new AbortController().signal);
    const a = FakeWorker.searches.at(-1)!.args[0] as { endAt: number; planEndAt: number };
    // 30 s, then max(5, 30 / 3) = 10 s for the planned buildings
    expect(a.endAt).toBe(t0 + 30000);
    expect(a.planEndAt).toBeGreaterThan(a.endAt + 9000);
    expect(a.planEndAt).toBeLessThanOrEqual(t0 + 40000 - 300);
  });

  it('reports the real time since the start, a finishing state, and the timing with the result', async () => {
    FakeWorker.searchMode = 'slow';
    const seen: { elapsedMs: number; budgetMs: number; finishing?: boolean }[] = [];
    const r = await engine.search({}, [], { seed: 1, seconds: 5, jobs: 2 }, (p) => seen.push(p), new AbortController().signal);
    expect(seen.length).toBeGreaterThan(0);
    expect(seen.every((p) => p.budgetMs === 5000)).toBe(true);
    expect(seen.at(-1)!.finishing).toBe(true);
    expect(r.timing).toBeDefined();
    expect(r.timing!.budgetMs).toBe(5000);
    expect(r.timing!.elapsedMs).toBeGreaterThanOrEqual(r.timing!.searchMs);
  });
});
