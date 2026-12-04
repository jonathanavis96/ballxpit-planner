import { describe, expect, it } from 'vitest';
import gamedata from '../data/gamedata.json';
import { AD } from './appdata';
import { buildingDoes, perLevel, type LevelParams } from './buildingDoes';

const G = (gamedata as unknown as { buildings: Record<string, { levels?: { params?: LevelParams }[]; units?: Record<string, string> }> }).buildings;
const does = (t: string) => buildingDoes(t, G[t]?.levels?.map((l) => l.params ?? {}) ?? null, G[t]?.units);

describe('what a blueprint does', () => {
  it("takes each level's numbers from the game data, with the game's unit", () => {
    expect(does('kAbbey')).toMatchObject({ text: '5 / 10 / 15% more XP', steps: 'level 1 / 2 / 3' });
    expect(does('kIdleFarm').text).toBe('with a worker in it, gathers up to 1 / 2 / 3 wheat from each wheat field next to it every 6 / 5 / 4 minutes');
    expect(does('kWatchTower').text).toBe('adds 2 / 3 / 4 seconds to the harvest clock');
    expect(does('kGoldMine').text).toContain('at most 2 / 3 / 4, up to 100 times a harvest');
    expect(does('kCrystalCavern').text).toContain('30 / 40 / 50% chance');
    expect(does('kBarracks').text).toBe('+1 / 2 / 3 / 4 / 5 Strength for everyone');
  });
  it('a statue: the levels the data states, and no others', () => {
    expect(does('kDexterityStatue')).toMatchObject({ text: '+1 / 2 / 3 / 4 / 5 / 6 Dexterity for everyone', steps: 'levels 1 to 6 of 11' });
  });
  it('a scaling building: the stat, and no amount the data does not state', () => {
    expect(does('kMilitaryAcademy')).toEqual({ text: "raises Strength scaling; the game's data does not say by how much", steps: null, values: null });
  });
  it('a house: its three tiers', () => {
    const h = Object.entries(AD.buildings).find(([, b]) => b.inGame && b.housesChar && b.blueprintLevels.length)![0];
    expect(does(h).text).toBeTruthy();
    expect(does(h).steps).toBe('its character at level 4 / 7 / 9');
  });
  it('every blueprint in the game has words, but the ones the game\'s data does not describe', () => {
    const none = Object.entries(AD.buildings).filter(([t, b]) => b.inGame && b.blueprintLevels.length && !does(t).text).map(([t]) => t).sort();
    expect(none).toEqual(['kFloatingFortress', 'kFloatingFortress2', 'kFloatingFortress3', 'kFloatingFortress4']);
    expect(does('kFloatingFortress')).toMatchObject({ text: null, values: '5 / 10 / 15' });
  });
  it('a missing value leaves the sentence out, never half of it', () => {
    expect(buildingDoes('kAbbey', null).text).toBeNull();
    expect(buildingDoes('kAbbey', [{ bonus: '5' }, { bonus: '?' }, { bonus: '15' }], { bonus: '%' }).text).toBeNull();
  });
  it('perLevel', () => {
    expect(perLevel(['100', '100', '100'])).toBe('100');
    expect(perLevel(['30%', '40%'])).toBe('30 / 40%');
    expect(perLevel([])).toBeNull();
  });
});
