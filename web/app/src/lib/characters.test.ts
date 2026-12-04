// The Characters page: levels and next unlocks, what each house does, how to get the locked characters, the blueprints.
import { describe, expect, it } from 'vitest';
import type { SaveBuilding, SaveChar, Town } from '../engine/types';
import { AD } from './appdata';
import { blueprints, characterRows, lockedCharacters } from './characters';
import { crtSizes } from './crt';
import { houseDoes } from './houses';

const ch = (type: string, lvl: number, cur_xp = 0, unlocked = true): SaveChar => ({
  type, name: type, unlocked, lvl, cur_xp, state: 'kIdle', worker_building_id: null, worker_building_type: null,
  harvest_upgrades: {}, num_battles: 0,
});
const house = (id: number, type: string, state = 'kNormal'): SaveBuilding => ({
  id, type, name: type, x: 5, y: 6, rotation: 0, upgrade_lvl: 0, upgrade_pts: 0, state,
  scaffold_bounces_needed: 0, worker_char: null, cells: [],
});
const bps = (...types: string[]) => types.map((type) => ({ type, has: true }));
const town = {
  chars: [ch('kDefault', 1), ch('kRecaller', 6, 1090), ch('kTiptoer', 0, 0, false), ch('kPackRat', 0, 0, false), ch('kInfluencer', 0)],
  buildings: [house(1, 'kHauntedHouse'), house(2, 'kStoneDomain', 'kScaffold')],
  blueprints: bps('kHauntedHouse', 'kStoneDomain', 'kHiddenTemple', 'kSheriffOffice'),
  level_data: [],
} as unknown as Town;

describe('characterRows', () => {
  it('lists the playable characters with their XP, without the one only Twitch shows', () => {
    const rows = characterRows(town);
    expect(rows.map((r) => r.c.type)).toEqual(['kDefault', 'kRecaller']);
    expect(rows[1]!.shown).toBe(7);
    expect(rows[1]!.xpNeeded).toBe(AD.characters.kRecaller!.xpToNext[6]);
  });

  it('names the next unlock', () => {
    const [warrior, repentant] = characterRows(town);
    expect(warrior!.next).toMatchObject({ shown: 3, what: 'a harvest upgrade' });
    expect(repentant!.next).toMatchObject({ shown: 9, what: 'a stronger Haunted House' });
  });
});

describe('lockedCharacters', () => {
  const locked = lockedCharacters(town);
  const how = (type: string) => locked.find((c) => c.type === type)?.how ?? '';

  it('says where each house stands', () => {
    expect(how('kTunneller')).toBe('The Stone Domain is in your town: finish building it.');
    expect(how('kTiptoer')).toBe('You have the blueprint: build the Hidden Temple (70 wood, 20 stone).');
    expect(how('kPackRat')).toBe('Find the Unstable Tower blueprint in The Heavenly Gates, then build it (100 wood, 30 stone).');
    expect(how('kSentinel')).toContain('The Castle Ramparts (Risen Ballbylon DLC)');
    expect(how('kSentinel')).toContain('100 gem crystals');
    expect(how('kInfluencer')).toContain('Twitch');
  });

  it('covers every character in the game once, and puts what can be built now first', () => {
    const inGame = Object.entries(AD.characters).filter(([, c]) => c.inGame).map(([t]) => t).sort();
    expect([...characterRows(town).map((r) => r.c.type), ...locked.map((c) => c.type)].sort()).toEqual(inGame);
    expect(locked.slice(0, 3).every((c) => c.ready)).toBe(true);
    expect(locked.slice(3).some((c) => c.ready)).toBe(false);
  });
});

describe('houseDoes', () => {
  it('gives the gathering houses the times the game data has', () => {
    for (const t of ['kCozyHome', 'kSingleFamilyHome', 'kHovel', 'kChiseledDwelling']) {
      [3, 6, 8].forEach((lvl, tier) => expect(houseDoes(t, lvl)).toContain(`every ${AD.buildings[t]!.taskSecs[tier]! / 60} minutes`));
    }
  });

  it('has words for every house, with the number of the tier the level gives', () => {
    for (const c of Object.values(AD.characters)) if (c.inGame && c.house) expect(houseDoes(c.house, 8)).toMatch(/^[^#]+$/);
    expect(houseDoes('kVilla', 0)).toBe('nearby wheat regrows 25% faster (from level 4)');
    expect(houseDoes('kVilla', 3)).toBe('nearby wheat regrows 25% faster');
    expect(houseDoes('kCozyHome', 6)).toBe('gathers 2 wood from each forest nearby every 8 minutes');
    expect(houseDoes('kVilla', 6)).toBe('nearby wheat regrows 35% faster');
    expect(houseDoes('kVilla', 8)).toBe('nearby wheat regrows 45% faster');
    expect(houseDoes(null, 8)).toBeNull();
  });
});

describe('blueprints', () => {
  it("follows the game's level order and its own level of each blueprint", () => {
    const { groups } = blueprints(town);
    expect(groups.slice(0, 4).map((g) => g.key)).toEqual(['kGraveyard', 'kSnowy', 'kDesert', 'kShroom']);
    const at = (name: string) => groups.filter((g) => [...g.owned, ...g.missing].some((b) => b.name === name)).map((g) => g.key);
    expect(at('Gold Mine')).toEqual(['kDesert']);       // BuildingUtl.GetBlueprintLvlIdx, not the LevelType's number
    expect(at('Hidden Temple')).toEqual(['kHell']);     // added by InfoDB.Awake
    expect(at('Iron Fortress')).toEqual(['kShroom']);   // its boss's house
    expect(at('Void Trophy')).toEqual(['kMoon']);
  });

  it('counts found and missing', () => {
    const { groups, found, total } = blueprints(town);
    expect(found).toBe(4);
    expect(total).toBe(groups.reduce((n, g) => n + g.owned.length + g.missing.length, 0));
  });
});

describe('crtSizes', () => {
  it('draws whole screen pixels: 500 rows to the screen, never less than one pixel', () => {
    expect(crtSizes(1440, 1)).toEqual({ px: 1, row: 3 });
    expect(crtSizes(900, 1)).toEqual({ px: 1, row: 2 });
    expect(crtSizes(200, 1)).toEqual({ px: 1, row: 1 });
    expect(crtSizes(800, 1.25)).toEqual({ px: 0.8, row: 1.6 });
  });
});
