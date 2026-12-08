import { describe, expect, it } from 'vitest';
import type { Replay } from './replay';
import { gainSplit, tallyShare } from './tally';
import { signedScore } from './format';

// one harvest of 10 s: 4 wheat at 2 s and 4 more at 6 s, 3 coins at 5 s, 2 build points at 8 s; no wood
const rep = {
  launchX: 0, duration: 10, workers: [], stock: {}, need: {}, stockFrom: 'save',
  events: [[2, 0, 1, 'take', 4], [5, 0, 2, 'gold', 3], [6, 0, 1, 'take', 4], [8, 0, 3, 'bp', 2]],
  totals: { collected: { kWheat: 8 }, gold: 3, bp: 2 },
} as unknown as Replay;

describe('the counter above a replay', () => {
  it('starts at 0 and stands at the whole figure once the harvest is over', () => {
    for (const r of [undefined, 'kWheat', 'kGold', 'kWood']) {
      expect(tallyShare(rep, {}, 0, r)).toBe(0);
      expect(tallyShare(rep, { kWheat: 8, kGold: 3, bp: 2 }, 10, r)).toBe(1);
      expect(tallyShare(rep, {}, 12, r)).toBe(1);
    }
  });

  it('follows what each resource has gathered so far', () => {
    expect(tallyShare(rep, { kWheat: 4 }, 3, 'kWheat')).toBe(0.5);
    expect(tallyShare(rep, { kWheat: 4, kGold: 3 }, 5.5, 'kGold')).toBe(1);
    // everything together: 4 + 3 of 13
    expect(tallyShare(rep, { kWheat: 4, kGold: 3 }, 5.5)).toBeCloseTo(7 / 13);
  });

  it('follows the clock for a resource this harvest does not gather', () => {
    expect(tallyShare(rep, { kWheat: 4 }, 2.5, 'kWood')).toBe(0.25);
  });

  it('never goes past the whole figure', () => {
    expect(tallyShare(rep, { kWheat: 9 }, 9, 'kWheat')).toBe(1);
  });
});

describe('the split of the town value difference', () => {
  const side = (total: number, bp?: number) => ({ total, metrics: bp === undefined ? [] : [{ key: 'v_bp', points: bp }] });
  const ev = (a: ReturnType<typeof side>, b: ReturnType<typeof side>, econ = true) => ({ econ, score: a, save: b }) as never;

  it('splits the 8 Dec search into build points and the rest', () => {
    const s = gainSplit(ev(side(467405.5, 157525.1), side(302597.7, 10)))!;
    expect(s.bp).toBeCloseTo(157515.1, 1);
    expect(s.rest).toBeCloseTo(7292.7, 1);
    expect(s.bp + s.rest).toBeCloseTo(s.d, 6);
    expect(`${signedScore(s.bp)} ${signedScore(s.rest)}`).toContain('157,515');
  });

  it('shows a negative part with its sign', () => {
    const s = gainSplit(ev(side(1000, 600), side(1100, 100)))!;
    expect(s.rest).toBe(-600);
  });

  it('is null without build points or without an economy value', () => {
    expect(gainSplit(ev(side(10), side(5)))).toBeNull();
    expect(gainSplit(ev(side(10, 0.5), side(5, 0.2)))).toBeNull();
    expect(gainSplit(ev(side(10, 500), side(5, 1), false))).toBeNull();
  });
});
