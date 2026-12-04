import { describe, expect, it } from 'vitest';
import { clock, SEARCH_MAX_INDEX, SEARCH_TIMES, timeAt, timeIndex, timeLong, timeShort } from './searchTime';
import { usedOf } from '../components/SearchLive';
import { listPlace } from '../components/BuildingPicker';

describe('the time-to-search scale', () => {
  it('is 5 s steps to 5 min, 30 s steps to 10 min, 60 s steps to 30 min', () => {
    expect(SEARCH_TIMES[0]).toBe(5);
    expect(SEARCH_TIMES[SEARCH_MAX_INDEX]).toBe(1800);
    for (let i = 1; i < SEARCH_TIMES.length; i++) {
      const t = SEARCH_TIMES[i], step = t - SEARCH_TIMES[i - 1];
      expect(step).toBe(t <= 300 ? 5 : t <= 600 ? 30 : 60);
    }
  });
  it('gives the fine part (5-300 s) about two thirds of the track', () => {
    const share = timeIndex(300) / SEARCH_MAX_INDEX;
    expect(share).toBeGreaterThan(0.62);
    expect(share).toBeLessThan(0.72);
  });
  it('steps one local step per arrow key (one index)', () => {
    expect(timeAt(timeIndex(30) + 1)).toBe(35);
    expect(timeAt(timeIndex(300) + 1)).toBe(330);
    expect(timeAt(timeIndex(600) + 1)).toBe(660);
    expect(timeAt(timeIndex(1800) + 1)).toBe(1800);
    expect(timeAt(-1)).toBe(5);
  });
  it('keeps every time it has on the track (the demo\'s 10 s and the default 30 s)', () => {
    for (const t of [10, 30, 300, 600, 1800]) expect(timeAt(timeIndex(t))).toBe(t);
  });
  it('reads in seconds under a minute, minutes above', () => {
    expect(timeShort(45)).toBe('45 s');
    expect(timeShort(60)).toBe('1 min');
    expect(timeShort(90)).toBe('1:30 min');
    expect(timeShort(720)).toBe('12 min');
    expect(timeLong(1)).toBe('1 second');
    expect(timeLong(45)).toBe('45 seconds');
    expect(timeLong(90)).toBe('1 minute 30 seconds');
    expect(timeLong(1800)).toBe('30 minutes');
    expect(clock(42.9)).toBe('42 s');
    expect(clock(245)).toBe('4:05');
  });
  it('shows a long run\'s progress on one clock', () => {
    expect(usedOf(12_345, 30_000)).toBe('12.3 s of 30 s');
    expect(usedOf(12_345, 1_800_000)).toBe('0:12 of 30:00');
    expect(usedOf(1_799_999, 1_800_000)).toBe('29:59 of 30:00');
  });
});

describe('where the building list opens', () => {
  const r = (top: number, left = 20, width = 300) => ({ left, top, bottom: top + 40, width });
  it('opens below with room below', () => {
    const p = listPlace(r(200), 1440, 900);
    expect(p.up).toBe(false);
    expect(p.top).toBe(244);
    expect(p.maxHeight).toBe(320);
  });
  it('flips up near the bottom of the window', () => {
    const p = listPlace(r(800), 1440, 900);
    expect(p.up).toBe(true);
    expect(p.bottom).toBe(900 - 800 + 4);
    expect(p.maxHeight).toBe(320);
  });
  it('stays below while 200 px fit, and never runs under the sticky masthead', () => {
    expect(listPlace(r(600), 1440, 900).up).toBe(false);
    const p = listPlace(r(300), 390, 360, 170); // a short phone window: 8 px below, 126 px between it and the masthead
    expect(p.up).toBe(true);
    expect(p.maxHeight).toBe(300 - 4 - 170);
  });
  it('fits the window\'s width', () => {
    const p = listPlace(r(100, 300, 400), 390, 800);
    expect(p.left + p.width).toBeLessThanOrEqual(390 - 8);
    expect(p.left).toBeGreaterThanOrEqual(8);
  });
});
