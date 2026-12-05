// Harvests a real day (lib/realPace.ts): the helper's log first, then the browser's marks, else the page rate x 24.
import { describe, expect, it } from 'vitest';
import { DAY_MS, bestPace, helperPointsFor, paceLabel, realPace } from './realPace';
import { paceOf } from './reroll';

const NOW = Date.UTC(2026, 11, 5, 11, 18);
const H = 3_600_000;
// his saves (5 Dec: data/save.json history, data/now/*/save.json and the live save copied read-only at 13:18 SAST)
const his: [number, number][] = [
  [Date.UTC(2026, 11, 2, 2, 58), 16], [Date.UTC(2026, 11, 3, 12, 29), 71], [Date.UTC(2026, 11, 4, 3, 30), 92],
  [Date.UTC(2026, 11, 4, 11, 1), 108], [Date.UTC(2026, 11, 5, 0, 8), 133], [NOW, 140]];

describe('real pace', () => {
  it('counts harvests between the oldest point of the last 7 days and the newest', () => {
    const p = realPace(his, 'helper', NOW)!;
    expect(p.harvests).toBe(124);
    expect(p.days).toBeCloseTo((NOW - his[0]![0]) / DAY_MS, 9);
    expect(Math.round(p.perDay)).toBe(37);
    expect(paceLabel(p)).toBe('at your 37 harvests a day, last 3 days');
  });
  it('leaves out points older than 7 days and points of a later save than the newest', () => {
    const p = realPace([[NOW - 9 * DAY_MS, 0], [NOW - 2 * DAY_MS, 100], [NOW, 140], [NOW - H, 999]], 'browser', NOW)!;
    expect(p).toEqual({ perDay: 20, days: 2, harvests: 40, source: 'browser' });
    expect(paceLabel(p)).toBe('at your 20 harvests a day, last 2 days');
  });
  it('waits for a day of data', () => {
    expect(realPace([[NOW - 20 * H, 10], [NOW, 40]], 'helper', NOW)).toBeNull();
    expect(realPace([], 'helper', NOW)).toBeNull();
    expect(realPace([[NOW, 40]], 'helper', NOW)).toBeNull();
    expect(paceLabel({ perDay: 1, days: 1.2, harvests: 1, source: 'browser' })).toBe('at your 1 harvest a day, last day');
  });
  it('takes the helper first, the browser when the helper has no day of data', () => {
    const browser: [number, number][] = [[NOW - 3 * DAY_MS, 70], [NOW, 140]];
    expect(bestPace(his, browser, NOW)!.source).toBe('helper');
    expect(bestPace([[NOW - H, 139], [NOW, 140]], browser, NOW)).toEqual({ perDay: 70 / 3, days: 3, harvests: 70, source: 'browser' });
    expect(bestPace(null, browser, NOW)!.source).toBe('browser');
    expect(bestPace(null, [], NOW)).toBeNull();
  });
  it('turns into the payback pace, else the page rate x 24', () => {
    const p = realPace(his, 'helper', NOW)!;
    expect(paceOf(2.75, p)).toEqual({ perDay: p.perDay, label: 'at your 37 harvests a day, last 3 days' });
    expect(paceOf(2.75, null)).toEqual({ perDay: 66, label: 'at 66 harvests a day' });
    expect(paceOf(null, p)).toBeNull();
  });
  it("uses the helper's history only for a save read from that helper (Codex, PR #303)", () => {
    const o = { demo: false, fromHelper: true, sameHelper: true, points: his };
    expect(helperPointsFor(o)).toBe(his);
    expect(helperPointsFor({ ...o, fromHelper: false })).toBeNull(); // a file: another player's, another slot
    expect(helperPointsFor({ ...o, demo: true })).toBeNull();
    expect(helperPointsFor({ ...o, sameHelper: false })).toBeNull();
    // then another player's file is paced by its own marks, never the helper's
    const theirs: [number, number][] = [[NOW - 2 * DAY_MS, 10], [NOW, 20]];
    expect(bestPace(helperPointsFor({ ...o, fromHelper: false }), theirs, NOW)).toEqual({ perDay: 5, days: 2, harvests: 10, source: 'browser' });
  });
});
