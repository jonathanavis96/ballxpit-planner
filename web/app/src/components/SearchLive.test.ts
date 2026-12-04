import { describe, expect, it } from 'vitest';
import { aimChip, handLine, ONE_RUN_BENCH } from './SearchLive';
import { oneRunSeed } from '../engine/local';

describe('the search line', () => {
  const h = { times: 18.2, byHand: 100, byHelper: 1820, secs: 4 };
  it('says how many more layouts than by hand, with the numbers it was measured from', () => {
    expect(handLine(52340, h)).toContain('18x more than the same search aiming by hand');
    expect(handLine(52340, h)).toContain('measured on this computer');
    expect(handLine(10, { ...h, times: 1.83 })).toContain('1.8x more than');
    expect(handLine(10, { ...h, times: 0.5 })).toContain('2.0x fewer than');
    expect(handLine(10, { ...h, times: 1.02 })).toContain('about as many as');
  });
});

describe('one-run searches', () => {
  it('are every search with the helper aiming (its fixed frame time measured or not), never by hand', () => {
    for (const on of [{ aim: 'scripted', frameDt: 1 / 240 }, { aim: 'scripted' }, { aim: 'scripted', frameDt: null }]) {
      expect([0, 1, 2, 3].map((k) => oneRunSeed(on, k))).toEqual([true, true, true, true]);
    }
    for (const o of [{ aim: 'human', frameDt: 1 / 240 }, { aim: 'human' }]) {
      expect([0, 1, 2].some((k) => oneRunSeed(o, k))).toBe(false);
    }
  });
});

describe('the one-run headline', () => {
  it('is the measured number (4 Dec, notes/deterministic-mode.md), short enough for the chip', () => {
    expect(ONE_RUN_BENCH).toBe('up to 11.5x faster than hand aim');
  });
});

describe('the aim chip', () => {
  it('names the helper when the search runs on it', () => {
    expect(aimChip('scripted', { oneRun: 15, where: 'helper' })).toBe("Helper aims · on your PC's helper");
    expect(aimChip('human', { where: 'helper' })).toBe("Aiming by hand · on your PC's helper");
  });
  it('keeps the one-run claim in the browser', () => {
    expect(aimChip('scripted', { oneRun: 15, where: 'browser' })).toBe('Helper aims · up to 11.5x faster than hand aim');
    expect(aimChip('human', { where: 'browser' })).toBe('Aiming by hand');
    expect(aimChip('scripted', null)).toBe('Helper aims');
  });
});
