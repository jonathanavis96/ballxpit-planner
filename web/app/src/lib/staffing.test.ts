// Who works where: the rows the page shows, what the plan sent to the helper carries, and the panel.
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('../engine', () => ({
  engineName: { value: 'test' },
  engine: { evaluate: vi.fn(async () => null), econ: vi.fn(async () => null), load: vi.fn() },
}));

import { h } from 'preact';
import { renderToString } from 'preact-render-to-string';
import { WorkersPanel } from '../components/Workers';
import { staffPlanOf, type SaveBuilding, type SaveChar, type SearchResult, type Town } from '../engine/types';
import * as S from '../state';
import { changeWords, launchCrew, staffPlanKeys, staffRows, staffingChanges } from './staffing';

const ch = (type: string, up: Record<string, number> = {}): SaveChar => ({
  type, name: type, unlocked: true, lvl: 3, cur_xp: 0, state: 'kIdle', worker_building_id: null, worker_building_type: null,
  harvest_upgrades: up, num_battles: 1,
});
const bld = (id: number, type: string, worker: string | null, lvl = 0): SaveBuilding => ({
  id, type, name: type, x: 5, y: 6, rotation: 0, upgrade_lvl: lvl, upgrade_pts: 0, state: 'kNormal',
  scaffold_bounces_needed: 0, worker_char: worker, cells: [],
});
const town = {
  char_worker_order: ['kRecaller', 'kShade', 'kWimp', 'kTiptoer'],
  chars: [ch('kShade'), ch('kWimp', { kExtraGoldMined: 2 }), ch('kRecaller'), ch('kTiptoer', { kExtraGoldMined: 1 })],
  buildings: [bld(41, 'kGoldMine', 'kShade', 2), bld(24, 'kIdleFarm', 'kTiptoer'), bld(70, 'kIdleStoneMine', 'kRecaller'), bld(90, 'kWheatField', null)],
} as unknown as Town;
const staffing = { 41: 'kWimp', 70: null };
const changes = [
  { id: 41, type: 'kGoldMine', name: 'Gold Mine', from: 'kShade', to: 'kWimp' },
  { id: 70, type: 'kIdleStoneMine', name: expect.any(String), from: 'kRecaller', to: null },
];

beforeEach(() => { S.town.value = town; S.helperStatus.value = null; S.planned.value = []; });

describe('staffing rows', () => {
  it('one per building with or losing a worker, changed first; a building not named keeps its worker', () => {
    const rows = staffRows(town, { staffing });
    expect(rows.map((r) => [r.id, r.from, r.to, r.changed])).toEqual([
      [41, 'kShade', 'kWimp', true], [70, 'kRecaller', null, true], [24, 'kTiptoer', 'kTiptoer', false]]);
    expect(rows[0].level).toBe(3);
    // Gold Digger counts only in a Gold Mine
    expect(rows.map((r) => r.goldDigger)).toEqual([true, false, false]);
  });
  it('is empty without staffing, or without a town', () => {
    expect(staffRows(town, {})).toEqual([]);
    expect(staffRows(town, { staffing: {} })).toEqual([]);
    expect(staffRows(null, { staffing })).toEqual([]);
  });
  it('names the changes as layout.py does, and none once the save has them', () => {
    expect(staffingChanges(town, { staffing })).toEqual(expect.arrayContaining(changes));
    const done = { ...town, buildings: [bld(41, 'kGoldMine', 'kWimp'), bld(70, 'kIdleStoneMine', null)] };
    expect(staffingChanges(done, { staffing })).toEqual([]);
  });
  it('the launch crew: the plan\'s own, else the order without those at work', () => {
    expect(launchCrew(town, { staffing, crew: ['kShade'] })).toEqual(['kShade']);
    expect(launchCrew(town, { staffing }, { order: town.char_worker_order })).toEqual(['kRecaller', 'kShade']);
  });
  it('plan keys, and nothing for a layout without staffing', () => {
    expect(staffPlanKeys(town, { staffing, crew: ['kShade'] })).toEqual({ staffing, staffing_changes: expect.arrayContaining(changes), crew: ['kShade'] });
    expect(staffPlanKeys(town, { staffing: {}, crew: ['kShade'] })).toEqual({});
    expect(staffPlanOf({ staffing: {}, crew: [] })).toEqual({});
  });
  it('says what changes', () => {
    expect(changeWords(3, 0)).toBe('3 buildings move');
    expect(changeWords(0, 1)).toBe('1 building changes worker');
    expect(changeWords(1, 2)).toBe('1 building moves, 2 buildings change worker');
  });
});

describe('the plan sent to the helper', () => {
  it('carries an accepted result\'s staffing, and scores with it', () => {
    S.acceptProposal({ layout: {}, planned: [], launch: { x: 1, aim: [0, 1] }, staffing, crew: ['kShade'], evaluation: {} } as unknown as SearchResult);
    expect(S.currentPlan()).toMatchObject({ staffing, staffing_changes: expect.arrayContaining(changes), crew: ['kShade'] });
    expect(S.scoreOpts()).toMatchObject({ staffing });
    expect(S.workerChanges.value).toHaveLength(2);
    S.resetToSave();
    expect(S.currentPlan()).not.toHaveProperty('staffing');
  });
});

describe('the panel', () => {
  const html = (plan: object) => renderToString(h(WorkersPanel, { plan, order: [] }));
  it('shows every row and the order in plain names, and how to do it by hand', () => {
    const s = html({ staffing, crew: ['kRecaller', 'kShade'] });
    for (const t of ['Who works where', 'Launch order', 'The Repentant', 'Gold Digger', 'left without a worker', 'Assign worker', 'View Workers']) expect(s, t).toContain(t);
    expect(s).not.toMatch(/kWimp|kShade|kRecaller|>Wimp</);
  });
  it('one line when nothing changes, and nothing without staffing', () => {
    expect(html({ staffing: { 41: 'kShade' } })).toContain('Everyone is already in the right place.');
    expect(html({})).toBe('');
  });
});
