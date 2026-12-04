import { describe, expect, it } from 'vitest';
import { pickIndex } from './nearTie';

const r = (one: number, nextMean?: number, rank0 = 0) => ({ rank: [rank0, 0, -one] as [number, number, number], total: one, nextMean });

describe('the final pick between the searches (layout.py pick_final, next_harvest_scores)', () => {
  it('the best one exact run wins without a near tie', () => {
    expect(pickIndex([r(1000, 900), r(1100, 500), r(900, 999)], false)).toBe(1);
  });
  it('within 0.5 % of the best, the best next harvests win (his 4 Dec 20:08 save, seed 101)', () => {
    // 81,542.5 (next 67,363.8) against 81,420.4 (next 64,550.4): layout.py picked the first; and the other way round too
    expect(pickIndex([r(81420.4, 64550.4), r(81542.5, 67363.8)], false)).toBe(1);
    expect(pickIndex([r(81542.5, 64550.4), r(81420.4, 67363.8)], false)).toBe(1);
  });
  it('a tied best without next harvests ranks after the tied ones that have them', () => {
    expect(pickIndex([r(1000), r(999, 800)], false)).toBe(1);
  });
  it('build first stays above everything, and an unacceptable best is no tie', () => {
    expect(pickIndex([r(2000, 9999, 1), r(1000, 10)], false)).toBe(1);
    expect(pickIndex([r(1000, 10), r(1001, 9999, 1)], false)).toBe(0);
  });
  it('with planned buildings: by the total under build first, no tie break', () => {
    expect(pickIndex([r(1000, 10), r(999, 9999)], true)).toBe(0);
  });
});
