// Stop must stop a search at once. A search runs synchronously inside its Web Worker and reads no message until it
// ends, so the fake worker here does the same: once it starts a search in 'busy' mode it never answers anything.
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { KEEP_BEST, type AppEngine, type SearchProgress, type SearchResult } from './types';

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
  static rank = (l: Record<string, { x: number }>): number[] => [0, 0, -Math.max(0, ...Object.values(l).map((p) => p.x))];
  /** how the current layout (the start every search reports first) ranks */
  static startRank: number[] = [0, 0, -0.5];
  /** a busy search's one progress report (with its best layout so far), by seed */
  static found: ((seed: number) => unknown) | null = null;
  /** the engine's rounds (rounds.rs) as the service worker answers roundsPlan / roundsNext; null: no rounds */
  static rounds: { plan: unknown; next: unknown } | null = null;
  /** every roundsNext request */
  static nexts: unknown[] = [];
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
    if (m.op === 'search' && FakeWorker.searchMode === 'busy') {
      this.busy = true;
      const found = FakeWorker.found?.((m.args[0] as { opts: { seed: number } }).opts.seed);
      const send = (progress: unknown) => { if (!this.terminated) this.onmessage?.({ data: { id: m.id, progress } }); };
      if (found) setTimeout(() => { send({ start: { layout: { 9: { x: 0, y: 0, rot: 0 } }, planned: [] }, currentRank: FakeWorker.startRank }); send(found); }, 1);
      return;
    }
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
    case 'search': {
      const a = m.args[0] as { opts: { seed: number }; engine?: { handover?: boolean } };
      return { layout: { 1: { x: 2, y: 3, rot: 0 } }, planned: [], total: 10, iters: 5, movesPerSec: 1, aborted: false,
        ...(a.engine?.handover ? { handover: { oneRun: a.opts.seed } } : {}) };
    }
    case 'roundsPlan': return FakeWorker.rounds?.plan ?? { on: false, why: 'rounds: off (a budget under 20 minutes)', relay: [], cont: [], round1: {}, share: 1 };
    case 'roundsNext': FakeWorker.nexts.push(m.args[0]); return FakeWorker.rounds?.next;
    case 'evaluate': return { score: { total: 10, metrics: [] } };
    // ranked by where the layout puts its building (the check score of a real one)
    case 'assess': return { rank: FakeWorker.rank(m.args[0] as Record<string, { x: number }>) };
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
afterEach(() => { FakeWorker.rounds = null; FakeWorker.nexts = []; FakeWorker.searchMode = 'busy'; FakeWorker.evaluateMs = 1; FakeWorker.hold = null; FakeWorker.found = null; vi.useRealTimers(); vi.restoreAllMocks(); });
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

// 4 Dec: Stop threw away what a long search had found, and a search whose workers did not come back had no result at all.
describe('local engine search: the best layout found so far is kept', () => {
  const report = (seed: number) => ({
    iters: 100, best: seed * 10, current: 1, elapsedMs: 50, phase: 1, harvests: 7, changed: [seed],
    found: { layout: { [seed]: { x: seed, y: 0, rot: 0 } }, planned: [], launch: { x: seed, aim: [0, 1] }, staff: {} },
  });
  const evaluateOf = () => FakeWorker.all.flatMap((w) => w.msgs.filter((m) => m.op === 'evaluate')).at(-1)!;

  it('Stop ends the busy workers at once and returns the best of them, scored at its own launch', async () => {
    FakeWorker.found = report;
    const ac = new AbortController();
    let last: SearchProgress | null = null;
    const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 3 }, (p) => { last = p; }, ac.signal);
    await until(() => (last as SearchProgress | null)?.found?.total === 30);
    const before = FakeWorker.searches.length;
    const release = gate();
    ac.abort(KEEP_BEST);
    // the busy search workers are gone at once, and the page is told it is scoring what was found
    expect(FakeWorker.all.filter((w) => w.msgs.some((m) => FakeWorker.searches.slice(before - 3).includes(m))).every((w) => w.terminated)).toBe(true);
    await until(() => !!(last as SearchProgress | null)?.stopping);
    release();
    const out = await settled(run, HUNG_MS);
    const r = (out as { value: SearchResult }).value;
    expect(r.layout).toEqual({ 3: { x: 3, y: 0, rot: 0 } });
    expect(r.stopped).toBe(true);
    expect(r.iters).toBe(300);
    expect((evaluateOf().args[2] as { launch: unknown }).launch).toEqual({ x: 3, aim: [0, 1] });
  });

  it('Stop never offers a layout the full search would not: build first, above any score', async () => {
    FakeWorker.found = report;
    const was = FakeWorker.rank;
    FakeWorker.rank = (l) => [l[3] ? 1 : 0, 0, -Math.max(...Object.values(l).map((p) => p.x))]; // seed 3's leaves a site unbuilt
    try {
      const ac = new AbortController();
      let last: SearchProgress | null = null;
      const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 3 }, (p) => { last = p; }, ac.signal);
      await until(() => (last as SearchProgress | null)?.found?.total === 30);
      ac.abort(KEEP_BEST);
      expect((await run).layout).toEqual({ 2: { x: 2, y: 0, rot: 0 } });
    } finally { FakeWorker.rank = was; }
  });

  it('Stop offers the best-ranked layout found, not the first that beats a start already leaving sites unbuilt', async () => {
    // 4 Dec 17:39: the start left 4 build sites unreached; the two best-scoring layouts found left the same 4 (above the
    // start on their score) while a lower-scoring one reached every site: that one is offered
    FakeWorker.found = report;
    const was = FakeWorker.rank;
    FakeWorker.rank = (l) => (l[1] ? [0, 0, -1] : [4, 0, -Math.max(...Object.values(l).map((p) => p.x))]);
    FakeWorker.startRank = [4, 0, 0];
    try {
      const ac = new AbortController();
      let last: SearchProgress | null = null;
      const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 3 }, (p) => { last = p; }, ac.signal);
      await until(() => (last as SearchProgress | null)?.found?.total === 30);
      ac.abort(KEEP_BEST);
      expect((await run).layout).toEqual({ 1: { x: 1, y: 0, rot: 0 } });
    } finally { FakeWorker.rank = was; FakeWorker.startRank = [0, 0, -0.5]; }
  });

  it('Stop goes on checking past a problem-free layout the check ranks below the start', async () => {
    // the list is ordered by the search's score, the rank by the check's: seed 3 is problem-free but below the start,
    // seed 2 is problem-free and above it (Codex on #266)
    FakeWorker.found = report;
    const was = FakeWorker.rank;
    // (the fake start ranks [0, 0, -0.5]: its currentRank)
    FakeWorker.rank = (l) => (l[3] ? [0, 0, -0.4] : l[2] ? [0, 0, -0.6] : [0, 0, -0.45]);
    try {
      const ac = new AbortController();
      let last: SearchProgress | null = null;
      const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 3 }, (p) => { last = p; }, ac.signal);
      await until(() => (last as SearchProgress | null)?.found?.total === 30);
      ac.abort(KEEP_BEST);
      expect((await run).layout).toEqual({ 2: { x: 2, y: 0, rot: 0 } });
    } finally { FakeWorker.rank = was; }
  });

  it('Stop when nothing found ranks above the current layout gives the current layout', async () => {
    FakeWorker.found = report;
    const was = FakeWorker.rank;
    FakeWorker.rank = () => [0, 1, 0]; // every layout found leaves an unlock open
    try {
      const ac = new AbortController();
      let last: SearchProgress | null = null;
      const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 2 }, (p) => { last = p; }, ac.signal);
      await until(() => (last as SearchProgress | null)?.found?.total === 20);
      ac.abort(KEEP_BEST);
      expect((await run).layout).toEqual({ 9: { x: 0, y: 0, rot: 0 } });
    } finally { FakeWorker.rank = was; }
  });

  it('Stop while the planned buildings are placed keeps them, whatever they cost in the check', async () => {
    FakeWorker.found = (seed) => ({ ...report(seed), phase: 2, found: { ...report(seed).found, planned: [{ id: 2100, type: 'kGoldMine', x: 1, y: 1, rot: 0 }] } });
    const was = FakeWorker.rank;
    FakeWorker.rank = () => [1, 0, 0]; // every layout would fail the check
    try {
      const ac = new AbortController();
      let last: SearchProgress | null = null;
      const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 1, planned: ['kGoldMine'] }, (p) => { last = p; }, ac.signal);
      await until(() => !!(last as SearchProgress | null)?.found);
      ac.abort(KEEP_BEST);
      const r = await run;
      expect(r.planned).toHaveLength(1);
      expect(r.layout).toEqual({ 1: { x: 1, y: 0, rot: 0 } });
    } finally { FakeWorker.rank = was; }
  });

  it('a check that fails loses nothing: the best found is offered', async () => {
    FakeWorker.found = report;
    vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    const was = FakeWorker.rank;
    FakeWorker.rank = () => null as never; // not a rank: comparing with it throws nothing and counts as no answer
    try {
      const ac = new AbortController();
      let last: SearchProgress | null = null;
      const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 1 }, (p) => { last = p; }, ac.signal);
      await until(() => !!(last as SearchProgress | null)?.found);
      ac.abort(KEEP_BEST);
      expect((await run).layout).toEqual({ 1: { x: 1, y: 0, rot: 0 } });
    } finally { FakeWorker.rank = was; }
  });

  it('Stop before anything was found rejects with an AbortError', async () => {
    const ac = new AbortController();
    const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 2 }, () => undefined, ac.signal);
    ac.abort(KEEP_BEST);
    const out = await settled(run, HUNG_MS);
    expect((out as { error?: Error }).error?.name).toBe('AbortError');
  });

  it('a new save loaded while the stopped search is scored drops it', async () => {
    FakeWorker.found = report;
    const ac = new AbortController();
    let last: SearchProgress | null = null;
    const run = engine.search({}, [], { seed: 1, seconds: 300, jobs: 1 }, (p) => { last = p; }, ac.signal);
    await until(() => (last as SearchProgress | null)?.found?.total === 10);
    const release = gate();
    ac.abort(KEEP_BEST);
    await engine.load(new Uint8Array([7, 7]));
    release();
    const out = await settled(run, HUNG_MS);
    expect((out as { error?: Error }).error?.name).toBe('AbortError');
  });

  it('workers that are not back well after the time are ended, and the best found is the result', async () => {
    FakeWorker.found = report;
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    const run = engine.search({}, [], { seed: 1, seconds: 5, jobs: 2 }, () => undefined, new AbortController().signal);
    await vi.advanceTimersByTimeAsync(9_000);
    const started = FakeWorker.searches.slice(-2);
    expect(FakeWorker.all.filter((w) => w.msgs.some((m) => started.includes(m))).every((w) => w.terminated)).toBe(false);
    await vi.advanceTimersByTimeAsync(2_000); // 5 s + 5 s
    const r = await run;
    expect(r.layout).toEqual({ 2: { x: 2, y: 0, rot: 0 } });
    expect(r.stopped).toBe(false);
    expect(FakeWorker.all.filter((w) => w.msgs.some((m) => started.includes(m))).every((w) => w.terminated)).toBe(true);
  });
});

describe('the order of moves', () => {
  it('runs in a worker, which stays for the next search; ending it ends the worker', async () => {
    const r = await engine.moveOrder({}, new AbortController().signal);
    expect(r).toBe(true); // the fake worker's answer
    const w = FakeWorker.all.find((q) => q.ops.includes('moveOrder'))!;
    expect(w.terminated).toBe(false);
    const ac = new AbortController();
    const run = engine.moveOrder({}, ac.signal);
    ac.abort();
    await expect(run).rejects.toMatchObject({ name: 'AbortError' });
  });
});

describe('how many searches run side by side', () => {
  it('one per core but one: a 16-thread PC uses 15, not the 8 it used to', async () => {
    const { parallelJobs } = await import('./local');
    expect([1, 2, 6, 8, 16, 24, 64].map((n) => parallelJobs(n))).toEqual([1, 1, 5, 7, 15, 23, 32]);
    expect(parallelJobs(0)).toBe(1); // a browser that does not say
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

describe('local engine search: the rounds (engine-rs rounds.rs)', () => {
  // Director, 8 Dec (the maintainer's ask): the website's and the helper's search run the rounds by themselves from 20 minutes
  // on. The engine plans them and makes the hand-over; the page runs the searches it names.
  it('runs round 1 on half the time, then round 2 from the hand-over, beside the seeds that search the whole time', async () => {
    FakeWorker.searchMode = 'answer';
    FakeWorker.rounds = {
      plan: { on: true, why: 'rounds: on (2 of 3 searches rebuild the town)', relay: [1, 2], cont: [0],
        round1: { 1: { clockScale: 0.5, handover: true }, 2: { clockScale: 0.5, handover: true } }, share: 0.5 },
      next: { note: 'rounds: hand-over: round 2 starts from seed 3\'s', round2: [
        { k: 1, seed: 1002, start: { 1: { x: 5, y: 5, rot: 0 } }, opts: { seed: 1002, ownStart: 'round 2: seed 3', launch: { x: 1, aim: [0, 1] } } },
        { k: 2, seed: 1003, start: { 1: { x: 5, y: 5, rot: 0 } }, opts: { seed: 1003, ownStart: 'round 2: seed 3', t0: 5, t1: 0.3 } }] },
    };
    const t0 = steppedClock();
    const before = FakeWorker.searches.length;
    const r = await engine.search({}, [], { seed: 1, seconds: 1200, jobs: 3 }, () => undefined, new AbortController().signal);
    const sent = FakeWorker.searches.slice(before).map((m) => m.args[0] as { opts: { seed: number }; endAt: number; engine?: Record<string, unknown> });
    expect(sent.map((a) => a.opts.seed).sort((a, b) => a - b)).toEqual([1, 2, 3, 1002, 1003]);
    const by = new Map(sent.map((a) => [a.opts.seed, a]));
    // round 1: the relay seeds on half the clock with the hand-over, ending at half the budget; seed 1 the whole time
    expect(by.get(2)!.engine).toEqual({ clockScale: 0.5, handover: true });
    expect(by.get(1)!.engine).toBeUndefined();
    expect(by.get(2)!.endAt - t0).toBeLessThan(by.get(1)!.endAt - t0);
    expect(Math.abs((by.get(2)!.endAt - t0) - (by.get(1)!.endAt - t0) / 2)).toBeLessThan(50);
    // the hand-over goes to the engine with each round-1 search's row
    expect(FakeWorker.nexts).toEqual([{ relay: [{ k: 1, seed: 2, handover: { oneRun: 2 } }, { k: 2, seed: 3, handover: { oneRun: 3 } }], opts: { iters: undefined } }]);
    // round 2: from the hand-over's layout, with the engine's options, to the end of the budget
    expect(by.get(1002)!.engine).toEqual({ seed: 1002, ownStart: 'round 2: seed 3', launch: { x: 1, aim: [0, 1] }, startLayout: { 1: { x: 5, y: 5, rot: 0 } } });
    expect(by.get(1003)!.endAt).toBe(by.get(1)!.endAt);
    // the pick is over every search, both rounds'
    expect(r.searches!.map((x) => x.seed).sort((a, b) => a - b)).toEqual([1, 2, 3, 1002, 1003]);
    expect(r.rounds).toContain('rounds: on');
    expect(r.rounds).toContain('hand-over');
  });

  it('says why when the rounds are off, and runs every seed the whole time', async () => {
    FakeWorker.searchMode = 'answer';
    const before = FakeWorker.searches.length;
    const r = await engine.search({}, [], { seed: 1, seconds: 60, jobs: 2 }, () => undefined, new AbortController().signal);
    const sent = FakeWorker.searches.slice(before).map((m) => m.args[0] as { opts: { seed: number }; engine?: unknown });
    expect(sent.map((a) => a.opts.seed).sort()).toEqual([1, 2]);
    expect(sent.every((a) => a.engine === undefined)).toBe(true);
    expect(r.rounds).toBe('rounds: off (a budget under 20 minutes)');
    expect(FakeWorker.nexts).toEqual([]);
  });
});
