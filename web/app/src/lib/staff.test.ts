// The Launch panel lists each Gold Mine with the worker the score assumes, and never names kInfluencer (the False
// Messiah), which the save marks unlocked but the game does not offer.
import { describe, expect, it } from 'vitest';
import type { SaveBuilding, SaveChar, Town } from '../engine/types';
import { AD } from './appdata';
import { goldMineStaff, mineLine, selectableChar } from './staff';

const ch = (type: string, extra: Partial<SaveChar> = {}): SaveChar => ({
  type, name: type, unlocked: true, lvl: 0, cur_xp: 0, state: 'kIdle', worker_building_id: null, worker_building_type: null,
  harvest_upgrades: {}, num_battles: 0, ...extra,
});
const mine = (id: number, worker: string | null, state = 'kNormal'): SaveBuilding => ({
  id, type: 'kGoldMine', name: 'Gold Mine', x: 5, y: 6, rotation: 0, upgrade_lvl: 0, upgrade_pts: 0, state,
  scaffold_bounces_needed: 0, worker_char: worker, cells: [],
});
const town = {
  char_worker_order: ['kShade', 'kRecaller'],
  chars: [ch('kShade'), ch('kRecaller'), ch('kCogitator', { lvl: 3 }), ch('kInfluencer'), ch('kLocked', { unlocked: false, lvl: 4 })],
  buildings: [mine(41, 'kShade'), mine(42, null), mine(43, null, 'kScaffold')],
} as unknown as Town;

describe('Gold Mine staff in the Launch panel', () => {
  it('kInfluencer, unlocked at level 0 and never played, is not a character the game offers', () => {
    expect(selectableChar(town, 'kInfluencer')).toBe(false);
    expect(selectableChar(town, 'kLocked')).toBe(false);
    expect(selectableChar(town, 'kShade')).toBe(true); // in the harvest order
    expect(selectableChar(town, 'kCogitator')).toBe(true); // levelled
  });

  it('lists built (not scaffold) and planned Gold Mines with the character the score assumes', () => {
    const rows = goldMineStaff(town, [{ id: 900, type: 'kGoldMine', x: 3, y: 4, rot: 0 }, { id: 901, type: 'kBoulder', x: 1, y: 1, rot: 0 }],
      { 900: 'kCogitator' });
    expect(rows.map((r) => [r.id, r.planned, r.char, r.inSave])).toEqual([
      [41, false, 'kShade', true], [42, false, null, false], [900, true, 'kCogitator', false],
    ]);
    const lines = rows.map(mineLine);
    expect(rows[0].name).toBe(AD.characters.kShade.name); // the display name, not the type
    expect(lines[0]).toBe(`Gold Mine #41: ${rows[0].name}, who already works it in your save.`);
    expect(lines[1]).toMatch(/no worker, so the score counts no gold/);
    expect(lines[2]).toBe(`Planned Gold Mine at tile 3, 4: ${rows[2].name}. Assign ${rows[2].name} to it in the game; moving buildings does not.`);
  });

  it('never names kInfluencer as a Gold Mine worker', () => {
    const rows = goldMineStaff(town, [{ id: 900, type: 'kGoldMine', x: 3, y: 4, rot: 0 }], { 900: 'kInfluencer', 42: 'kInfluencer' });
    const r900 = rows.find((r) => r.id === 900)!;
    expect(r900).toMatchObject({ char: null, name: null, unselectable: true });
    expect(rows.find((r) => r.id === 42)).toMatchObject({ char: null, unselectable: true });
    for (const l of rows.map(mineLine)) expect(l).not.toMatch(/Influencer|False Messiah/);
    expect(mineLine(r900)).toMatch(/a worker the game does not offer/);
  });
});
