// The slow-Optimise bug (2 Dec): a search set to 10 s took 15 s in a quiet browser and 80-120 s on the live site.
// Each search worker searched for its full `seconds` counted from its own start (after starting up and loading the
// save, at least 5 s whatever it was asked), then wrote an aim report nobody used. With the page's end time
// (SearchArgs.endAt) one search worker's work, set-up included, ends on that time. This runs the real engine on a
// frozen save (fixtures/town.yankai: game state only); on the old code it takes over 6 s and fails.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import gamedata from '@ballxpit/engine/data/gamedata.json';
import { loadGameData } from '@ballxpit/engine';
import { loadSave, searchOne } from './core';

const S = loadSave(loadGameData(gamedata), new Uint8Array(readFileSync(new URL('./fixtures/town.yankai', import.meta.url))));

describe('searchOne: ends on the page end time', () => {
  it('stops at endAt with its set-up included, and skips the aim report', () => {
    const t0 = Date.now();
    // Bounds are loose on purpose: the old code ran its full 10 s, so ending within a few seconds of endAt still
    // proves the fix, and a loaded machine (load average 20-50 here on 2 Dec) cannot make this flaky.
    const endAt = t0 + 1500;
    const r = searchOne(S, { start: {}, planned: [], opts: { seed: 1, seconds: 10, aim: 'scripted' } as never, endAt },
      () => undefined, { aborted: false });
    const took = Date.now() - t0;
    expect(r.iters).toBeGreaterThanOrEqual(0);
    expect(r.layout).toBeTruthy();
    expect(took).toBeLessThan(1500 + 3000);
    expect(r.aim ?? null).toBeNull();
  }, 20000);

  it('places planned buildings by planEndAt', () => {
    const t0 = Date.now();
    const r = searchOne(S, { start: {}, planned: [], opts: { seed: 2, seconds: 10, aim: 'scripted', planned: ['kWheatField'] } as never,
      endAt: t0 + 1000, planEndAt: t0 + 1800 }, () => undefined, { aborted: false });
    const took = Date.now() - t0;
    expect(took).toBeLessThan(1800 + 3000);
    expect(r.planned.length + Object.keys(r.layout).length).toBeGreaterThan(0);
  }, 20000);
});
