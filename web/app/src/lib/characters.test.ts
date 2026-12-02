// The Characters list is ranked by the next best unlock, with the reason on every row.
import { describe, expect, it } from 'vitest';
import type { SaveBuilding, SaveChar, Town } from '../engine/types';
import { characterRows, rankCharacters, suggestNext } from './characters';

const ch = (type: string, lvl: number, cur_xp = 0): SaveChar => ({
  type, name: type, unlocked: true, lvl, cur_xp, state: 'kIdle', worker_building_id: null, worker_building_type: null,
  harvest_upgrades: {}, num_battles: 0,
});
const house = (id: number, type: string): SaveBuilding => ({
  id, type, name: type, x: 5, y: 6, rotation: 0, upgrade_lvl: 0, upgrade_pts: 0, state: 'kNormal',
  scaffold_bounces_needed: 0, worker_char: null, cells: [],
});
const town = {
  chars: [
    ch('kRecaller', 1),     // Haunted House built, ability off: 2 levels to go
    ch('kEmbedded', 2),     // Veteran's Hut (an aura for houses) built, ability off: 1 level to go
    ch('kShade', 0),        // Mausoleum built, ability off: 3 levels to go, harvest upgrade on the way
    ch('kCogitator', 4),    // Villa built, ability on: next is a harvest upgrade
    ch('kFalconer', 0),     // Falconry Hut not built
    ch('kInfluencer', 0),   // nothing to unlock
  ],
  buildings: [house(1, 'kHauntedHouse'), house(2, 'kVeteranHut'), house(3, 'kMausoleum'), house(4, 'kVilla')],
} as unknown as Town;

describe('rankCharacters', () => {
  const ranked = rankCharacters(characterRows(town), null, town);
  const order = ranked.map((r) => r.row.c.type);

  it('puts a house aura first, then house abilities by XP to the ability, then the rest, then nothing to unlock', () => {
    expect(order[0]).toBe('kEmbedded');
    expect(order.slice(1, 3)).toEqual(['kRecaller', 'kShade']);
    expect(order.at(-1)).toBe('kInfluencer');
    expect(ranked.map((r) => r.rank)).toEqual([1, 2, 3, 4, 5, 6]);
  });

  it('gives every row a reason in plain words', () => {
    for (const r of ranked) expect(r.reason).toMatch(/\.$/);
    const shade = ranked.find((r) => r.row.c.type === 'kShade')!;
    expect(shade.reason).toContain('level 3 brings a harvest upgrade');
    expect(shade.reason).toContain('to level 4 switches on the Mausoleum ability');
    expect(ranked.find((r) => r.row.c.type === 'kInfluencer')!.tier).toBe('done');
  });

  it('suggests the top of the list', () => {
    expect(suggestNext(characterRows(town), null, town)?.row.c.type).toBe('kEmbedded');
  });
});
