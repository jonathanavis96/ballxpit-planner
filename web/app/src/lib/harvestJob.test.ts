// Harvest now: why the button is off (in plain words), the plan it sends, the forecast against the actual, the step
// clock and the recording, from the helper's harvest job (helper/harvest.py result shapes).
import { describe, expect, it } from 'vitest';
import type { Evaluation, PlanCheck } from '../engine';
import type { Plan } from '../engine/types';
import type { Helper, Job } from '../helper/client';
import { actualOf, fmtPct, fmtSecs, forecastVsActual, harvestBlocker, harvestPlan, jobSeconds, launched, laterOf, notFromHarvest, recordingOf, replayOf } from './harvestJob';
import { failureNote } from './jobOutcome';

const LAUNCH = { x_world: 10.125, aim: [0.2, 0.98] as [number, number], angle_deg: 78.5, player_y_world: -1, order: [] };
const plan: Plan = { launch_exact: LAUNCH, final: [] };
const h = { mock: false } as Helper;
const ok: PlanCheck = { ok: true, changes: [] } as unknown as PlanCheck;
const job = (p: Partial<Job>): Job => ({ id: 'j', kind: 'harvest', status: 'done', steps: [], log: [], ...p });

describe('harvestBlocker', () => {
  it('runs only in Fully automated, with the helper, a layout the writer accepts and an exact launch', () => {
    expect(harvestBlocker({ helper: h, mode: 'auto', plan, check: ok, running: false })).toBeNull();
    expect(harvestBlocker({ helper: h, mode: 'manual', plan, check: ok, running: false })).toMatch(/^Manual mode/);
    expect(harvestBlocker({ helper: null, mode: 'auto', plan, check: ok, running: false })).toMatch(/not connected/);
    expect(harvestBlocker({ helper: h, mode: 'auto', plan, check: ok, running: true })).toMatch(/busy/);
    expect(harvestBlocker({ helper: h, mode: 'auto', plan, check: null, running: false })).toMatch(/Checking/);
    expect(harvestBlocker({ helper: h, mode: 'auto', plan, check: { ok: false, refused: 'overlap', changes: [] } as unknown as PlanCheck, running: false })).toMatch(/refuses this layout \(overlap\)/);
    expect(harvestBlocker({ helper: h, mode: 'auto', plan: { final: [] }, check: ok, running: false })).toMatch(/no exact launch/);
  });
  it('a layout that matches the save can still be harvested (only the launch is used)', () => {
    expect(harvestBlocker({ helper: h, mode: 'auto', plan, check: ok, running: false })).toBeNull();
  });
});

describe('laterOf', () => {
  it('is empty when the field is absent', () => {
    expect(laterOf(null)).toEqual([]);
    expect(laterOf(job({ result: { harvest_gathered: { kWood: 5 } } }))).toEqual([]);
  });
  it('gives one row for one resource', () => {
    expect(laterOf(job({ result: { harvest_gathered_later: { kWood: 38 } } }))).toEqual([{ key: 'wood', label: 'Wood', amount: 38 }]);
  });
  it('orders gold, wheat, wood, stone and drops zero, negative, non-number, kGem and unknown keys', () => {
    const later = { kStone: 4, kGem: 9, kWood: 0, kWheat: 7, kGold: 12, kPotion: 3 } as Record<string, number>;
    expect(laterOf(job({ result: { harvest_gathered_later: later } })).map((x) => [x.key, x.amount])).toEqual([['gold', 12], ['wheat', 7], ['stone', 4]]);
    const bad = { kGold: -1, kWheat: '5', kWood: NaN, kStone: Infinity } as unknown as Record<string, number>;
    expect(laterOf(job({ result: { harvest_gathered_later: bad } }))).toEqual([]);
  });
});

describe('harvestPlan', () => {
  it('keeps a tuned launch, else takes the one the layout was scored at', () => {
    expect(harvestPlan(plan, null)).toBe(plan);
    const ev = { sim: { launchExact: { ...LAUNCH, x_world: 3 } } } as unknown as Evaluation;
    expect(harvestPlan({ final: [] }, ev).launch_exact?.x_world).toBe(3);
    expect(harvestPlan({ final: [] }, null).launch_exact).toBeUndefined();
  });
});

describe('forecastVsActual', () => {
  it('pairs the forecast with what the save says came in, per resource', () => {
    const rows = forecastVsActual(job({ result: {
      forecast: { gold: { median: 400, p10: 380, p90: 420 }, wood: { median: 100, p10: 90, p90: 110 }, completed: { median: 1, p10: 1, p90: 1 }, timing: 'x' },
      gathered: { kGold: 430, kWood: 95, kStone: 12, kPotion: 1 },
    } }));
    expect(rows).toEqual([
      { key: 'gold', label: 'Gold', forecast: { median: 400, p10: 380, p90: 420 }, actual: 430, diff: 30, inRange: false },
      { key: 'wood', label: 'Wood', forecast: { median: 100, p10: 90, p90: 110 }, actual: 95, diff: -5, inRange: true },
      { key: 'stone', label: 'Stone', forecast: null, actual: 12, diff: null, inRange: null },
    ]);
  });
  it('compares with the harvest\'s own counter, not the saves (job 20261205-235215)', () => {
    // the saves' difference holds the load's idle earnings: 2,148 wheat, of which the harvest brought 564
    const result = {
      forecast: { wheat: { median: 770, p10: 770, p90: 770 }, wood: { median: 769, p10: 769, p90: 769 } },
      gathered: { kGold: 1954, kWheat: 2148, kWood: 2060, kStone: 3005, kGem: 0 },
      harvest_gathered: { kGold: 1454, kWheat: 564, kWood: 1180, kStone: 1635, kGem: 0 },
    };
    expect(actualOf(job({ result }))?.source).toBe('counter');
    const rows = forecastVsActual(job({ result }));
    expect(rows.map((r) => [r.key, r.actual, r.diff])).toEqual([
      ['gold', 1454, null], ['wheat', 564, -206], ['wood', 1180, 411], ['stone', 1635, null],
    ]);
    expect(notFromHarvest(job({ result }))).toEqual([
      { key: 'gold', label: 'Gold', units: 500 }, { key: 'wheat', label: 'Wheat', units: 1584 },
      { key: 'wood', label: 'Wood', units: 880 }, { key: 'stone', label: 'Stone', units: 1370 },
    ]);
  });
  it('does not count the town harvesters\' later units again as earned before the launch', () => {
    // 8 Dec 05:02: the counter stood at wood 1,644 once the workers' units had landed; the Lumberyard's 38 wood landed
    // after, while the summary was open, so the save (written as it closes) holds them too
    const result = {
      gathered: { kGold: 1213, kWheat: 2447, kWood: 1682, kStone: 4206 },
      harvest_gathered: { kGold: 1213, kWheat: 2447, kWood: 1644, kStone: 4106, kGem: 0 },
      harvest_gathered_later: { kWood: 38 },
    };
    expect(laterOf(job({ result }))).toEqual([{ key: 'wood', label: 'Wood', amount: 38 }]);
    expect(notFromHarvest(job({ result }))).toEqual([{ key: 'stone', label: 'Stone', units: 100 }]);
  });
  it('takes the memory trace\'s counter from an older helper, else the saves, and says which', () => {
    const saves = { kGold: 1954, kWheat: 2148, kWood: 2060, kStone: 3005 };
    const traced = job({ result: { gathered: saves, mem_trace: { gathered: { gold: 1454, wheat: 564, wood: 1180, stone: 1635, gem: 0,
      before_launch: { gold: 500 } } } } });
    expect(actualOf(traced)).toEqual({ source: 'counter', values: { kGold: 1454, kWheat: 564, kWood: 1180, kStone: 1635 } });
    const plain = job({ result: { gathered: saves } });
    expect(actualOf(plain)).toEqual({ source: 'saves', values: saves });
    expect(notFromHarvest(plain)).toEqual([]);
    expect(actualOf(job({ result: { written: true } }))).toBeNull();
  });
  it('is empty for a job with neither (a failed one, an apply)', () => {
    expect(forecastVsActual(null)).toEqual([]);
    expect(forecastVsActual(job({ result: { written: true } }))).toEqual([]);
  });
});

describe('the clock and the recording', () => {
  it('times the job from its start, to its end once it has one', () => {
    expect(jobSeconds(job({ created: 100, finished: 172.5 }))).toBe(72.5);
    expect(jobSeconds(job({ created: 100, finished: null }), 130)).toBe(30);
    expect(jobSeconds(job({ steps: [{ name: 'a', ok: true, detail: '', at: 4.2, secs: 4.2 }] }))).toBe(4.2);
    expect(fmtSecs(2.44)).toBe('2.4 s');
    expect(fmtSecs(42.4)).toBe('42 s');
    expect(fmtSecs(65)).toBe('1 min 05 s');
    expect(fmtSecs(119.6)).toBe('2 min 00 s');
    expect(fmtSecs(59.7)).toBe('1 min 00 s');
    expect(fmtSecs(9.97)).toBe('10 s');
    expect(fmtSecs(null)).toBe('');
  });
  it('prefers the trimmed recording, and links only a web address', () => {
    expect(recordingOf(job({ result: { recording: 'recordings/a.mp4', recording_trimmed: 'recordings/a-trimmed.mp4' } }))).toEqual({ href: null, path: 'recordings/a-trimmed.mp4' });
    expect(recordingOf(job({ result: { recording: 'https://example.test/a.mp4' } }))?.href).toBe('https://example.test/a.mp4');
    expect(recordingOf(job({ result: {} }))).toBeNull();
  });
  it('reads the replay check of a recorded harvest', () => {
    expect(replayOf(job({ result: { replay: { exact: 3782, game: 3782, pct: 100 } } }))).toEqual({ ok: true, exact: 3782, game: 3782, pct: 100 });
    expect(replayOf(job({ result: { replay: { error: 'not kept with the job: memtrace.csv' } } }))).toEqual({ ok: false, error: 'not kept with the job: memtrace.csv' });
    expect(replayOf(job({ result: { replay: { exact: 0, game: 0 } } }))).toBeNull();
    expect(replayOf(job({ result: {} }))).toBeNull();
    expect(replayOf(job({ result: { replay: { exact: 10, game: 20, gold: { replay: 1242, game: 1401, rolls: 'generator' } } } })))
      .toEqual({ ok: true, exact: 10, game: 20, pct: 50, gold: { replay: 1242, game: 1401, generator: true } });
    expect(replayOf(job({ result: { replay: { exact: 10, game: 20, gold: { replay: 1263, game: 1401, rolls: 'generator', known: 366, hits: 396 } } } })))
      .toEqual({ ok: true, exact: 10, game: 20, pct: 50, gold: { replay: 1263, game: 1401, generator: true, known: 366, hits: 396 } });
    expect(replayOf(job({ result: { replay: { exact: 10, game: 20, gold: { replay: 1242, game: 1401, rolls: 'simulated' } } } })))
      .toEqual({ ok: true, exact: 10, game: 20, pct: 50 });
    expect(fmtPct(100)).toBe('100');
    expect(fmtPct((100 * 3781) / 3782)).toBe('99.9');   // never rounded up to a 100 that is not
    expect(fmtPct(97.6)).toBe('97');
  });
});

describe('a failed harvest says what happened to the save and the game', () => {
  const fail = (steps: Job['steps'], result: Job['result']) => job({ status: 'failed', steps, result });
  it('before anything was written', () => {
    expect(failureNote(fail([{ name: 'town matches the plan', ok: false, detail: 'stale' }], {}))).toMatch(/Nothing was written and nothing was launched/);
  });
  it('after the write, before the launch', () => {
    expect(failureNote(fail([{ name: 'aim', ok: false, detail: 'off' }], { written: true }))).toMatch(/already written.*nothing was launched/);
  });
  it('after the launch: the harvest happened', () => {
    const j = fail([{ name: 'launch', ok: true, detail: '' }, { name: 'summary', ok: false, detail: 'no summary' }], { written: true });
    expect(launched(j)).toBe(true);
    expect(failureNote(j)).toMatch(/already launched/);
  });
});
