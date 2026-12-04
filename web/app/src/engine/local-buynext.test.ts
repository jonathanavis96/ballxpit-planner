// Buy next's run on the page: Stop keeps the ranking so far at once, and one task that never ends is stopped, its
// purchase named as left out, and the run goes on to its result (4 Dec: the site sat on one line for minutes).
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AppEngine, BuyNextProgress, BuyNextRequest } from './types';
import { KEEP_BEST } from './types';

type Msg = { id: number; op: string; args: unknown[] };
const N = 6;
const rows = (n: number) => ({ out: { rows: Array.from({ length: n }, (_, i) => ({ key: `k${i}` })) }, details: {}, baseCells: null });

class FakeWorker {
  static all: FakeWorker[] = [];
  /** tasks that never answer, the first time they are run */
  static hang = new Set<number>();
  static phase = 'score';
  static done: { i: number; done: string | null }[] = [];
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onerror: unknown = null;
  terminated = false;
  private stuck = false;
  constructor() { FakeWorker.all.push(this); }
  terminate() { this.terminated = true; }
  postMessage(m: Msg) {
    if (this.terminated || this.stuck) return;
    if (m.op === 'buyNextTask' && FakeWorker.hang.has(m.args[1] as number)) {
      FakeWorker.hang.delete(m.args[1] as number);
      this.stuck = true;
      return;
    }
    setTimeout(() => { if (!this.terminated) this.onmessage?.({ data: { id: m.id, ok: true, value: FakeWorker.answer(m) } }); }, 1);
  }
  static answer(m: Msg): unknown {
    switch (m.op) {
      case 'load': return m.args[1] ? true : { town: {}, map: {}, econ: null };
      case 'buyNextStart': return { log: [], ahead: 0, purchases: N, batches: [{ id: 7, phase: FakeWorker.phase, tasks: Array.from({ length: N }, (_, i) => ({ w: 50, what: `Purchase ${i}`, buy: true })) }] };
      case 'buyNextBatch': return '{}';
      case 'buyNextTask': return { done: `r${String(m.args[1])}`, ticks: [] };
      case 'buyNextDone': {
        FakeWorker.done.push({ i: m.args[1] as number, done: m.args[2] as string | null });
        return { row: true, log: [], ...(FakeWorker.done.length === N ? { view: rows(N) } : {}) };
      }
      case 'buyNextSoFar': return FakeWorker.done.length ? rows(FakeWorker.done.length) : null;
      default: return true;
    }
  }
}

const req = { aim: 'human', harvestsPerHour: 1, harvestsPerHourSource: 'given' } as BuyNextRequest;
let engine: AppEngine;

beforeEach(async () => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'performance'] });
  FakeWorker.all = []; FakeWorker.hang = new Set(); FakeWorker.done = []; FakeWorker.phase = 'score';
  (globalThis as { Worker?: unknown }).Worker = FakeWorker;
  vi.stubGlobal('navigator', { hardwareConcurrency: 4 });
  vi.resetModules();
  ({ engine } = await import('./local'));
  const p = engine.load(new Uint8Array([1, 2, 3]));
  await vi.advanceTimersByTimeAsync(20);
  await p;
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

describe('buyNext on the page', () => {
  it('runs on every core but one and reports purchases done, of all', async () => {
    const seen: BuyNextProgress[] = [];
    const p = engine.buyNext(req, (x) => seen.push(x), new AbortController().signal);
    await vi.advanceTimersByTimeAsync(200);
    const v = await p;
    expect(v.out.rows).toHaveLength(N);
    expect(v.stopped).toBeUndefined();
    expect(v.skipped).toEqual([]);
    // service + the job's own + one per task worker
    expect(FakeWorker.all).toHaveLength(1 + 1 + 3);
    expect(seen.at(-1)).toMatchObject({ phase: 'score', total: N });
    expect(Math.max(...seen.map((x) => x.done))).toBe(N);
  });

  it('Stop keeps the ranking so far, at once', async () => {
    FakeWorker.hang = new Set([3, 4, 5]);
    const ac = new AbortController();
    const p = engine.buyNext(req, () => undefined, ac.signal);
    await vi.advanceTimersByTimeAsync(200);
    ac.abort(KEEP_BEST);
    await vi.advanceTimersByTimeAsync(10);
    const v = await p;
    expect(v.stopped).toBe(true);
    expect(v.out.rows.length).toBe(FakeWorker.done.length);
    expect(v.out.rows.length).toBeGreaterThan(0);
    // all but the service worker are gone
    expect(FakeWorker.all.filter((w) => !w.terminated)).toHaveLength(1);
  });

  it('Stop before anything is scored, and any other abort, reject with an AbortError', async () => {
    FakeWorker.hang = new Set([0, 1, 2, 3, 4, 5]);
    for (const reason of [KEEP_BEST, undefined]) {
      const ac = new AbortController();
      const p = engine.buyNext(req, () => undefined, ac.signal);
      const got = p.then(() => 'ok', (e: Error) => e.name);
      await vi.advanceTimersByTimeAsync(100);
      ac.abort(reason);
      await vi.advanceTimersByTimeAsync(10);
      expect(await got).toBe('AbortError');
    }
  });

  it('a task that never ends is stopped, named, and the run goes on', async () => {
    FakeWorker.hang = new Set([2]);
    const p = engine.buyNext(req, () => undefined, new AbortController().signal);
    await vi.advanceTimersByTimeAsync(5000);
    expect(FakeWorker.done).toHaveLength(N - 1);
    await vi.advanceTimersByTimeAsync(60_000);
    const v = await p;
    expect(v.skipped).toEqual(['Purchase 2']);
    expect(FakeWorker.done.find((d) => d.i === 2)).toEqual({ i: 2, done: null });
    expect(v.out.rows).toHaveLength(N);
  });

  it('a town that cannot be simulated at all ends in an error, not in silence', async () => {
    FakeWorker.phase = 'base';
    FakeWorker.hang = new Set([0]);
    const p = engine.buyNext(req, () => undefined, new AbortController().signal).then(() => 'ok', (e: Error) => e.message);
    await vi.advanceTimersByTimeAsync(125_000);
    expect(await p).toContain('took too long');
    expect(FakeWorker.all.filter((w) => !w.terminated)).toHaveLength(1);
  });
});
