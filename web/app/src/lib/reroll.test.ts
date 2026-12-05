// The Characters page's Guild Hall line: the upgrades, the gain, the cost, and what unlocks re-rolls.
import { describe, expect, it } from 'vitest';
import type { Town } from '../engine/types';
import { costLine, daysText, guideLine, hasGuildHall, noRerollLine, notWorthLine, paceOf, paysBack, pctText, ruleGain, ruleLine, topLine, topShown, unlockLine, upgradeList } from './reroll';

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

describe('stopping rule (the Juggler, 5 Dec: 13 types, 3 picks, Gold Digger valued)', () => {
  const gd = { kExtraGoldMined: 1 };
  it('says the rule in words', () => {
    expect(ruleLine({ best: { kExtraGoldMined: 3 }, need: { kExtraGoldMined: 3 }, needExact: true, outcomes: 1, minGainPct: 1.7 })).toBe('Re-roll to: Gold Digger ×3');
    expect(ruleLine({ best: { kExtraGoldMined: 1, kHarvestSpeed: 2 }, need: gd, needExact: true, outcomes: 144, minGainPct: 0.6 })).toBe('Re-roll until it has Gold Digger');
    expect(ruleLine({ best: { kExtraGoldMined: 2, kHarvestSpeed: 1 }, need: { kExtraGoldMined: 2 }, needExact: true, outcomes: 13, minGainPct: 1.1 })).toBe('Re-roll until it has at least Gold Digger ×2');
    expect(ruleLine({ best: { kExtraGoldMined: 1, kHarvestSpeed: 2 }, need: gd, needExact: false, outcomes: 40, minGainPct: 0.8 })).toBe('Re-roll until it gains at least +0.8 % (always with Gold Digger)');
    expect(ruleLine({ best: { kHarvestSpeed: 3 }, need: {}, needExact: false, outcomes: 9, minGainPct: 1.2 })).toBe('Re-roll until it gains at least +1.2 %');
  });
  it('names a rule two or three outcomes reach, and its average gain', () => {
    expect(ruleLine({ best: { kFasterWheat: 1 }, need: {}, needExact: false, outcomes: 2, minGainPct: 2.1, set: [{ kFasterWheat: 1 }, { kHarvestSpeed: 1 }] }))
      .toBe('Re-roll until it is Wheat Harvester or Sprinter');
    expect(ruleLine({ best: { kFasterWheat: 2 }, need: { kFasterWheat: 1 }, needExact: false, outcomes: 3, minGainPct: 2.1,
      set: [{ kFasterWheat: 1, kWheatRange: 1 }, { kFasterWheat: 2 }, { kFasterWheat: 1, kFasterStone: 1 }] }))
      .toBe('Re-roll until it is Wheat Harvester + Long Sickle, Wheat Harvester ×2 or Wheat Harvester + Demolitionist');
    expect(ruleGain({ outcomes: 2, gainPct: 2.13 })).toBe('+2.1 % on average');
    expect(ruleGain({ outcomes: 1, gainPct: 1.7 })).toBe('+1.7 %');
    expect(topShown({ gainPct: 2.1 }, { gainPct: 2.13 })).toBe(false);
    expect(topShown({ gainPct: 0.6 }, { gainPct: 1.7 })).toBe(true);
  });
  it('says what to take at every pick', () => {
    expect(guideLine(['kExtraGoldMined'])).toBe('Each pick, take: Gold Digger when offered; otherwise either.');
    expect(guideLine(['kExtraGoldMined', 'kFasterWheat', 'kHarvestSpeed'])).toBe('Each pick, take: Gold Digger, else Wheat Harvester, else Sprinter; otherwise either.');
    expect(guideLine([])).toBe('');
  });
  it('counts the payback in days at the page pace', () => {
    // 6 harvests an hour: 144 a day; a gain of +600/h is 100 a harvest, 14,400 a day
    const pace = paceOf(6)!;
    expect(pace).toEqual({ perDay: 144, label: 'at 144 harvests a day' });
    expect(paceOf(null)).toBeNull();
    expect(daysText(0.4)).toBe('under a day');
    expect(daysText(1.2)).toBe('about 1 day');
    expect(daysText(3.4)).toBe('about 3 days');
    expect(costLine({ cost: 300, expRerolls: 2.4, expCost: 1050, paybackH: 72 }, 6, pace))
      .toBe('300 g a try · about 2 tries, 1,050 g · pays back in about 3 days at 144 harvests a day');
    expect(paysBack({ paybackH: 168 }, 6, pace)).toBe(true);
    expect(paysBack({ paybackH: 169 }, 6, pace)).toBe(false);
  });
  it('calls a slow payback not worth the gold', () => {
    const pace = paceOf(6);
    expect(notWorthLine({ paybackH: 520 }, 6, pace)).toBe('Re-roll: not worth the gold (best pays back in about 22 days at 144 harvests a day).');
    // his card before (5 Dec): Gold Digger ×3, about 275 tries, 7,596,814 g, 12,692 h
    expect(topLine({ best: { kExtraGoldMined: 3 }, gainPct: 1.7, cost: 300, expRerolls: 274.6, expCost: 7596814, paybackH: 12692 }, 6, pace))
      .toBe('Biggest gain: Gold Digger ×3 +1.7 %, not worth the gold (pays back in about 529 days at 144 harvests a day).');
    expect(topLine({ best: { kExtraGoldMined: 3 }, gainPct: 1.7, cost: 300, expRerolls: 3.2, expCost: 1150, paybackH: 60 }, 6, pace))
      .toBe('Biggest gain: Gold Digger ×3 +1.7 % · 300 g a try · about 3 tries, 1,150 g · pays back in about 3 days at 144 harvests a day');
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
