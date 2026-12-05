import { describe, expect, it } from 'vitest';
import { afterEach, beforeEach } from 'vitest';
import { pointsOfGame, recentHarvestsPerDay, remember, wallPoints, type SaveMark, type SavePoint } from './saveHistory';

// the same numbers as engine-rs economy tests recent_harvests_per_day_from_saves
const h = 3600;
describe('recentHarvestsPerDay', () => {
  const pts: SavePoint[] = [[34, 72, 30.73 * h], [39, 81, 35.44 * h], [42, 85, 36.63 * h], [42, 115, 43.44 * h],
    [43, 118, 44.27 * h], [50, 124, 46.92 * h], [50, 125, 47.09 * h]];
  it('measures the last 12 h of play', () => {
    expect(recentHarvestsPerDay(pts, 12 * h)).toEqual([4, 11, 44]);
  });
  it('falls back to the last day change when no day passed in the window', () => {
    expect(recentHarvestsPerDay(pts.slice(0, 4), 2 * h)).toEqual([30, 1, 30]);
  });
  it('never counts less than today already holds', () => {
    const day: SavePoint[] = [[40, 78, 0.5 * h], [41, 80, 1 * h], [42, 81, 2 * h], [42, 90, 3 * h], [42, 120, 9 * h]];
    expect(recentHarvestsPerDay(day, 12 * h)).toEqual([39, 1, 39]);
    // no earlier day seen (the page went live mid-day): today so far, when it beats the lifetime 120 / 42
    expect(recentHarvestsPerDay(day.slice(2), 12 * h)).toEqual([39, 1, 39]);
    expect(recentHarvestsPerDay([[42, 115, 2 * h], [42, 116, 3 * h]], 12 * h)).toBeNull();
    expect(recentHarvestsPerDay([[42, 120, 9 * h]], 12 * h)).toBeNull();
  });
  it('leaves another game out', () => {
    expect(recentHarvestsPerDay([[10, 500, 1], [42, 120, 9 * h]], 12 * h)).toBeNull();
    expect(recentHarvestsPerDay([], 12 * h)).toBeNull();
  });
});

describe('pointsOfGame', () => {
  const mark = (p: SavePoint, k: number[], u: string[]): SaveMark => ({ p, k, u });
  const now = mark([20, 100, 40000], [30, 9000, 50000], ['kDefault', 'kRecaller', 'kItchyFinger']);
  it('keeps an earlier save of the same game', () => {
    const before = mark([10, 20, 36000], [12, 4000, 20000], ['kDefault', 'kRecaller']);
    expect(pointsOfGame([before], now)).toEqual([before.p, now.p]);
  });
  it('leaves another game out, even with lower counters (Codex, PR #267)', () => {
    const other = mark([10, 20, 36000], [12, 4000, 20000], ['kDefault', 'kWimp']);
    expect(pointsOfGame([other], now)).toEqual([now.p]);
    expect(recentHarvestsPerDay(pointsOfGame([other], now))).toBeNull();
    // a counter above this save's: not this game's past
    expect(pointsOfGame([mark([10, 20, 36000], [40, 4000, 20000], ['kDefault'])], now)).toEqual([now.p]);
    // no unlock order: no continuity
    expect(pointsOfGame([mark([10, 20, 36000], [1, 1, 1], [])], now)).toEqual([now.p]);
  });
});

describe('wall clock on the marks (the real-day pace, lib/realPace.ts)', () => {
  const store = new Map<string, string>();
  const g = globalThis as { localStorage?: unknown };
  const had = g.localStorage;
  beforeEach(() => {
    store.clear();
    g.localStorage = { getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, v); } };
  });
  afterEach(() => { g.localStorage = had; });
  const save = (day: number, harvests: number, play: number, u = ['kDefault', 'kRecaller']) =>
    ({ cur_day: day, num_harvests: harvests, stats: { PlayTime: play, NumBattlesPlayed: day, NumKills: 0 }, total_resources_ever: { kGold: harvests }, char_unlock_order: u });
  it('keeps the time a save was first seen, once', () => {
    remember(save(10, 20, 36000), 1000);
    remember(save(10, 20, 36000), 5000); // the same save again: its first time stays
    remember(save(12, 50, 40000), 90_000_000);
    expect(wallPoints(save(12, 50, 40000))).toEqual([[1000, 20], [90_000_000, 50]]);
  });
  it('leaves out marks without a time (before 5 Dec) and another game\'s', () => {
    store.set('bxpSaveMarks', JSON.stringify([{ p: [5, 10, 30000], k: [5, 0, 10], u: ['kDefault'] }]));
    remember(save(10, 20, 36000, ['kDefault', 'kWimp']), 1000);
    remember(save(12, 50, 40000), 2000);
    expect(wallPoints(save(12, 50, 40000))).toEqual([[2000, 50]]);
  });
});
