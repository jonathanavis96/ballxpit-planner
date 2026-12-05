import { describe, expect, it } from 'vitest';
import type { PlayRow, PlayUnlock } from '../engine';
import { runGoldLine, splitPlay, whyNot, xpLine } from './playRows';

const u = (o: Partial<PlayUnlock>): PlayUnlock => ({ shown: 3, upgrades: 0, houseTier: null, house: null, xpLeft: 857, gainH: 0, gainPct: 0, ...o });
const row = (char: string, rank: number, tier: PlayRow['tier'], target: PlayUnlock | null, perKxp = 0): PlayRow =>
  ({ char, name: char, rank, tier, target, perKxp, scores: 1 });

// the engine's rows on his save of 4 Dec 17:16 (helper aim, his own launch): one unlock adds to the harvest
const rows = [
  row('kEmbedded', 2, 'later', u({ shown: 7, houseTier: 2, xpLeft: 384, gainH: 0.8 })),
  row('kSisyphus', 1, 'value', u({ shown: 7, houseTier: 2, xpLeft: 1646, gainH: 132.9, gainPct: 0.148 }), 80.8),
  row('kPhysicist', 4, 'later', u({ shown: 3, upgrades: 1, xpLeft: 857 })),
  row('kCohabitants', 9, 'later', u({ shown: 9, houseTier: 3, xpLeft: 2629, gainH: -156, gainPct: -0.174 })),
  row('kSpendthrift', 7, 'later', u({ shown: 7, houseTier: 2, xpLeft: 1369, gainH: 54.7, gainPct: 0.061 })),
  row('kRadicalAI', 20, 'done', null),
];

describe('who to play next on the page', () => {
  it('numbers only the unlocks that add to the town, the rest after in the engine order', () => {
    const { ranked, rest } = splitPlay(rows);
    expect(ranked.map((r) => r.char)).toEqual(['kSisyphus']);
    expect(rest.map((r) => r.char)).toEqual(['kEmbedded', 'kPhysicist', 'kSpendthrift', 'kCohabitants', 'kRadicalAI']);
  });
  it('gives the XP to the unlock, and the gain per XP when it is ranked', () => {
    expect(xpLine(rows[1]!)).toBe('1,646 XP away · +81/h per 1,000 XP');
    expect(xpLine(rows[2]!)).toBe('857 XP away');
    expect(xpLine(rows[5]!)).toBeNull();
    // the Veteran's Hut's bonus (its house in range) is named beside the XP
    expect(xpLine(row('kEmbedded', 2, 'later', u({ xpLeft: 384, xpBonus: 0.25 })))).toBe("384 XP away (+25 % XP: Veteran's Hut)");
  });
  it('says in a few words why a row is not ranked', () => {
    expect(whyNot(rows[1]!)).toBeNull();
    expect(whyNot(rows[2]!)).toBe('No upgrade it could pick lifts your harvest.');
    // a character that does not go out on the harvest: its upgrades act on nothing, said as such
    expect(whyNot({ ...rows[2]!, harvests: false })).toBe('It does not go out on your harvest (not in your workers’ order), so a harvest upgrade does nothing yet.');
    expect(whyNot({ ...rows[2]!, harvests: true })).toBe('No upgrade it could pick lifts your harvest.');
    expect(whyNot(rows[0]!)).toBe('+0.8/h: under 0.1 % of your town.');
    expect(whyNot(row('kPackRat', 5, 'later', u({ shown: 7, houseTier: 2, xpLeft: 876 })))).toBe('Its house’s new strength adds nothing to the harvest.');
    expect(whyNot(rows[3]!)).toBe('It would lower your harvest (−156/h).');
    expect(whyNot(rows[4]!)).toBe('+55/h: under 0.1 % of your town.');
    expect(whyNot(rows[5]!)).toBeNull();
    expect(whyNot(row('kX', 3, 'later', u({ upgrades: 1, houseTier: 1 })))).toBe('Adds nothing to your harvest yet.');
  });
  it('names the gold a house pays during runs', () => {
    expect(runGoldLine(row('kPhysicist', 1, 'value', u({ shown: 7, houseTier: 2, house: 'kLab', gainH: 40, runGoldH: 33.4 })))).toBe(
      '+33 gold/h from runs (its house pays for a completed level)');
    expect(runGoldLine(row('kShade', 2, 'later', u({ houseTier: 2, house: 'kMausoleum', runGoldH: 0.2 })))).toBeNull();
    expect(runGoldLine(rows[2]!)).toBeNull();
  });
});
