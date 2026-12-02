// Stop must stop a search at once. A search runs synchronously inside its Web Worker and reads no message until it
// ends, so the fake worker here does the same: once it starts a search in 'busy' mode it never answers anything.
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import type { AppEngine } from './types';

type Msg = { id: number; op: string; args: unknown[] };

class FakeWorker {
  static all: FakeWorker[] = [];
  static searchMode: 'busy' | 'answer' | 'slow' = 'busy';
  onmessage: ((e: { data: unknown }) => void) | null = null;
  onerror: ((e: { message: string }) => void) | null = null;
  terminated = false;
  ops: string[] = [];
  private busy = false;
  constructor() { FakeWorker.all.push(this); }
  postMessage(m: Msg) {
    if (this.terminated) return;
    this.ops.push(m.op);
    if (this.busy) return; // inside a synchronous search loop: the message waits for the search to end
    if (m.op === 'search' && FakeWorker.searchMode === 'busy') { this.busy = true; return; }
    setTimeout(() => {
      if (this.terminated) return;
      this.onmessage?.({ data: { id: m.id, ok: true, value: answer(m) } });
    }, m.op === 'search' && FakeWorker.searchMode === 'slow' ? 60 : 1);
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
afterEach(() => { FakeWorker.searchMode = 'busy'; });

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

  it('gives no result when another save is loaded while it runs', async () => {
    FakeWorker.searchMode = 'slow';
    const before = searchWorkers().length;
    const run = engine.search({}, [], { seed: 1, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal);
    await until(() => searchWorkers().length === before + 2);
    await engine.load(new Uint8Array([9, 9]));
    const out = await settled(run, 1000);
    expect(out).not.toBe('still running');
    expect((out as { error?: Error }).error?.name).toBe('AbortError');
  });
});
