// Stop must stop a search at once. A search runs synchronously inside its Web Worker and reads no message until it
// ends, so the fake worker here does the same: once it starts a search in 'busy' mode it never answers anything.
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import type { AppEngine } from './types';

type Msg = { id: number; op: string; args: unknown[] };

class FakeWorker {
  static all: FakeWorker[] = [];
  static searchMode: 'busy' | 'answer' | 'slow' = 'busy';
  /** how long the service worker takes to score the best layout (ms) */
  static evaluateMs = 1;
  /** every search message, in the order sent */
  static searches: Msg[] = [];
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
    setTimeout(() => {
      if (this.terminated) return;
      this.onmessage?.({ data: { id: m.id, ok: true, value: answer(m) } });
    }, m.op === 'search' && FakeWorker.searchMode === 'slow' ? 60 : m.op === 'evaluate' ? FakeWorker.evaluateMs : 1);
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
const until = async (ok: () => boolean, ms = 2000) => {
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
});
afterEach(() => { FakeWorker.searchMode = 'busy'; FakeWorker.evaluateMs = 1; });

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
    const out = await settled(engine.search({}, [], { seed: 4, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal), 1000);
    expect(out).not.toBe('still running');
    const r = (out as { value: { layout: unknown; searches: { seed: number }[] } }).value;
    expect(r.layout).toEqual({ 1: { x: 2, y: 3, rot: 0 } });
    expect(r.searches.map((s) => s.seed)).toEqual([4, 5]);
  });

  // Codex P2 on PR #10: Stop during the final score terminated the search workers, but they had already been marked
  // reusable and went back into the pool, so the next search posted to dead workers and never finished.
  it('Stop while the best layout is being scored keeps no dead workers: the next search runs to its result', async () => {
    FakeWorker.searchMode = 'answer';
    FakeWorker.evaluateMs = 150;
    const evaluates = () => FakeWorker.all.reduce((n, w) => n + w.ops.filter((o) => o === 'evaluate').length, 0);
    const before = evaluates();
    const ac = new AbortController();
    const first = engine.search({}, [], { seed: 1, seconds: 5, jobs: 2 }, () => undefined, ac.signal);
    await until(() => evaluates() === before + 1);
    ac.abort();
    const stop = await settled(first, 75); // at once, not when the 150 ms score ends
    expect((stop as { error?: Error }).error?.name).toBe('AbortError');

    FakeWorker.evaluateMs = 1;
    const out = await settled(engine.search({}, [], { seed: 7, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal), 1000);
    expect(out).not.toBe('still running');
    expect((out as { value: { searches: { seed: number }[] } }).value.searches.map((s) => s.seed)).toEqual([7, 8]);
  });

  it('gives no result when another save is loaded while it runs', async () => {
    FakeWorker.searchMode = 'slow';
    // (search workers that finished a search are kept and reused, so count searches, not workers)
    const searches = () => FakeWorker.all.reduce((n, w) => n + w.ops.filter((o) => o === 'search').length, 0);
    const before = searches();
    const run = engine.search({}, [], { seed: 1, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal);
    await until(() => searches() === before + 2);
    await engine.load(new Uint8Array([9, 9]));
    const out = await settled(run, 1000);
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
    const t0 = Date.now();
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
    const t0 = Date.now();
    await engine.search({}, [], { seed: 1, seconds: 30, jobs: 1, planned: ['kWheatField'] }, () => undefined, new AbortController().signal);
    const a = FakeWorker.searches.at(-1)!.args[0] as { endAt: number; planEndAt: number };
    // 30 s, then max(5, 30 / 3) = 10 s for the planned buildings
    expect(a.endAt).toBeGreaterThan(t0 + 29000);
    expect(a.endAt).toBeLessThanOrEqual(t0 + 30000);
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
