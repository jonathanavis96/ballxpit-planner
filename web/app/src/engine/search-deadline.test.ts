// The slow-Optimise bug (2 Dec): a search set to 10 s took 15 s in a quiet browser and 80-120 s on the live site.
// Each search worker searched for its full `seconds` counted from its own start (after starting up and loading the
// save, at least 5 s whatever it was asked), then wrote an aim report nobody used. With the page's end time
// (SearchArgs.endAt) one search worker's work, set-up included, ends on that time. This runs the real engine on a
// frozen save (fixtures/town.yankai: game state only); on the old code it takes over 6 s and fails.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { searchOne } from './core';
import { loadTest } from './test-engine';

const S = await loadTest(new Uint8Array(readFileSync(new URL('./fixtures/town.yankai', import.meta.url))));

describe('searchOne: ends on the page end time', () => {
  it('stops at endAt with its set-up included, and skips the aim report', () => {
    const t0 = Date.now();
    // Bounds are loose on purpose: the old code ran its full 10 s, so ending within a few seconds of endAt still
    // proves the fix, and a loaded machine (load average 20-50 here on 2 Dec) cannot make this flaky.
    const endAt = t0 + 1500;
    const r = searchOne(S, { start: {}, planned: [], opts: { seed: 1, seconds: 10, aim: 'scripted' } as never, endAt },
      () => undefined);
    const took = Date.now() - t0;
    expect(r.iters).toBeGreaterThanOrEqual(0);
    expect(r.layout).toBeTruthy();
    expect(took).toBeLessThan(1500 + 3000);
    expect(r.aim ?? null).toBeNull();
  }, 20000);

  // 4 Dec: the checks of the best layout (64 harvests and more) ran after the time was up; they now come out of it. And
  // the best layout so far travels with the progress reports, so Stop can keep it.
  it('checks its best layout inside the time, says so, and reports the best layout as it finds it', () => {
    const t0 = Date.now();
    const seen: { phase?: number; best: number; found?: { layout: object; launch?: unknown } }[] = [];
    const r = searchOne(S, { start: {}, planned: [], opts: { seed: 1, seconds: 10, aim: 'scripted' } as never, endAt: t0 + 4000 }, (p) => seen.push(p));
    expect(Date.now() - t0).toBeLessThan(4000 + 3000);
    expect(seen.at(-1)!.phase).toBe(3);
    // the current layout and its rank come first, once
    expect((seen[0] as { start?: object; currentRank?: number[] }).start).toBeTruthy();
    expect((seen[0] as { currentRank?: number[] }).currentRank).toHaveLength(3);
    const found = seen.filter((p) => p.found);
    expect(found.length).toBeGreaterThan(0);
    expect(Object.keys(found[0].found!.layout).length).toBe(Object.keys(r.layout).length);
    expect(found.at(-1)!.found!.launch).toBeTruthy();
    // sent only when it changed
    expect(new Set(found.map((p) => p.best)).size).toBe(found.length);
  }, 20000);

  it('places planned buildings by planEndAt', () => {
    const t0 = Date.now();
    const r = searchOne(S, { start: {}, planned: [], opts: { seed: 2, seconds: 10, aim: 'scripted', planned: ['kWheatField'] } as never,
      endAt: t0 + 1000, planEndAt: t0 + 1800 }, () => undefined);
    const took = Date.now() - t0;
    expect(took).toBeLessThan(1800 + 3000);
    expect(r.planned.length + Object.keys(r.layout).length).toBeGreaterThan(0);
  }, 20000);
});
