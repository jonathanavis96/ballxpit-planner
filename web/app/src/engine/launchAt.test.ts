import { describe, expect, it } from 'vitest';
import { GAME_CLOCK_AHEAD_S, LAUNCH_IN_S, launchSecsOf, secsSinceSave } from './launchAt';

// a save written at local 2026-12-05 10:00:00, read at local 10:05:00 (layout_now.secs_since_save: 300 s)
const local = (y: number, mo: number, d: number, h: number, mi: number, s = 0) => new Date(y, mo, d, h, mi, s);
const s2040Of = (t: Date) => (t.getTime() - t.getTimezoneOffset() * 60000) / 1000 - Date.UTC(2040, 0, 1) / 1000 + GAME_CLOCK_AHEAD_S;

describe('launchAt (layout_now.py secs_since_save + --launch-in)', () => {
  const saved = { seconds_since_2040: s2040Of(local(2026, 11, 5, 10, 0)) };
  it('counts local seconds since the save', () => {
    expect(secsSinceSave(saved, local(2026, 11, 5, 10, 5))).toBe(300);
    expect(launchSecsOf(saved, local(2026, 11, 5, 10, 5))).toBe(300 + LAUNCH_IN_S);
  });
  it('a clock up to 2 min behind the save is 0; further, or over a day, is not plausible', () => {
    expect(secsSinceSave(saved, local(2026, 11, 5, 9, 59))).toBe(0);
    expect(secsSinceSave(saved, local(2026, 11, 5, 9, 57))).toBeNull();
    expect(secsSinceSave(saved, local(2026, 11, 6, 10, 1))).toBeNull();
  });
  it('no timestamp: the median stock', () => {
    expect(launchSecsOf(undefined)).toBeUndefined();
    expect(launchSecsOf({ seconds_since_2040: null })).toBeUndefined();
  });
});
