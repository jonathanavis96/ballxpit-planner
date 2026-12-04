// The Characters page's Guild Hall line: the upgrades, the gain, the cost, and what unlocks re-rolls.
import { describe, expect, it } from 'vitest';
import type { Town } from '../engine/types';
import { costLine, hasGuildHall, noRerollLine, pctText, unlockLine, upgradeList } from './reroll';

const town = (buildings: { type: string; state: string }[], bps: string[] = []) =>
  ({ buildings, blueprints: bps.map((type) => ({ type, has: true })), chars: [] } as unknown as Town);

describe('re-roll wording', () => {
  it('names the upgrades with their counts', () => {
    expect(upgradeList({ kFasterWheat: 2, kHarvestSpeed: 1 })).toBe('Wheat Harvester ×2, Sprinter');
  });
  it('rounds the gain', () => {
    expect(pctText(3.44)).toBe('+3.4 %');
    expect(pctText(12.6)).toBe('+13 %');
  });
  it('gives the cost a try and on average', () => {
    expect(costLine({ cost: 200, expRerolls: 1, expCost: 200, paybackH: 10 })).toBe('200 g a try · usually 1 try · pays back in 10 h');
    expect(costLine({ cost: 200, expRerolls: 3.2, expCost: 1150, paybackH: 60 })).toBe('200 g a try · about 3 tries, 1,150 g · pays back in 60 h');
  });
});

describe('no re-roll worth it', () => {
  it('names the best small gain', () => {
    expect(noRerollLine({ name: 'The Warrior', best: { kPierceStone: 1 }, gainPct: 0.23 })).toBe('Guild Hall: no re-roll gains 1 % (best: The Warrior to Stonepiercer, +0.2 %).');
    expect(noRerollLine(null)).toBe('Guild Hall: every character\'s harvest upgrades are already the best.');
  });
});

describe('Guild Hall', () => {
  it('counts only a built one', () => {
    expect(hasGuildHall(town([{ type: 'kGuildHall', state: 'kNormal' }]))).toBe(true);
    expect(hasGuildHall(town([{ type: 'kGuildHall', state: 'kScaffold' }]))).toBe(false);
  });
  it('says what unlocks re-rolls', () => {
    expect(unlockLine(town([{ type: 'kGuildHall', state: 'kScaffold' }]))).toBe('Finish the Guild Hall to re-roll harvest upgrades.');
    expect(unlockLine(town([], ['kGuildHall']))).toBe('Build a Guild Hall to re-roll harvest upgrades.');
    expect(unlockLine(town([]))).toMatch(/^A Guild Hall re-rolls harvest upgrades \(blueprint: .*Desert.*\)\.$/);
  });
});
