import { describe, expect, it } from 'vitest';
import type { BuildingView, Cell, Evaluation, MapInfo } from '../engine/types';
import type { Town } from '../engine/types';
import { constructionLayout, wayBackFor, wayBackRecord, workerOrder } from './harvest';

const one = { name: 'x', cat: null, roles: {}, fp: [0, 1, 2, 3].map(() => ({ cells: [[0, 0]] as Cell[], w: 1, h: 1 })) };
const bv = (id: number, type: string, x: number, y: number, extra: Partial<BuildingView> = {}): BuildingView => ({
  id, type, name: type, x, y, rot: 0, w: 1, h: 1, lvl: 1, state: 'kBuilt', planned: false, role: 'other' as BuildingView['role'],
  cells: [[x, y]], card: [], ...extra,
});

describe('constructionLayout', () => {
  // Codex's case: a one-cell scaffold at (4,0), the launch lane on (0,0) and a planned building on (1,0).
  const tiles: Cell[] = Array.from({ length: 6 }, (_, x) => [x, 0] as Cell);
  const map = { grid: [6, 1], tiles, chunks: [], launch: { x: 0, aim: [0, 1] }, defs: { kAlchemist: one, kPlan: one }, plannable: [], buildings: [] } as unknown as MapInfo;
  const scaffold = bv(10, 'kAlchemist', 4, 0, { state: 'kScaffold' });
  const plannedB = bv(20, 'kPlan', 1, 0, { planned: true });
  const ev = {
    buildings: [scaffold, plannedB],
    relations: { rays: [{ from: [0.5, 0], to: [0.5, 5], hit: null, path: [[0, 0]] }], ranges: [], uncovered: [], moved: [], problems: [] },
  } as unknown as Evaluation;

  it('never moves a scaffold onto a planned building', () => {
    const { layout, moves } = constructionLayout(map, ev, { 10: { x: 4, y: 0, rot: 0 } }, []);
    expect(moves.length).toBe(1);
    expect(layout[10]).toEqual({ x: 2, y: 0, rot: 0 });
  });
});

describe('the construction way back', () => {
  const town = [bv(10, 'kAlchemist', 2, 0), bv(11, 'kBoneyard', 5, 0)];
  const moves = [{ id: 10, name: 'kAlchemist', from: { x: 4, y: 0, rot: 0 as const }, to: { x: 2, y: 0, rot: 0 as const } }];
  const rec = wayBackRecord(moves, town.map((b) => ({ ...b, x: b.id === 10 ? 4 : b.x })));

  it('is offered on the save written after the construction harvest: same buildings, standing where it put them', () => {
    expect(wayBackFor(rec, town)).toEqual({ 10: { x: 4, y: 0, rot: 0 } });
  });
  it('is not offered on another town, where the same id is another building or stands elsewhere', () => {
    expect(wayBackFor(rec, [bv(10, 'kFarm', 2, 0)])).toBeNull();
    expect(wayBackFor(rec, [bv(10, 'kAlchemist', 3, 1)])).toBeNull();
    expect(wayBackFor(rec, [])).toBeNull();
  });
  it('ignores a record from before the check (no types or positions stored)', () => {
    expect(wayBackFor({ ids: [10], layout: { 10: { x: 4, y: 0, rot: 0 } } } as never, town)).toBeNull();
  });
});

describe('workerOrder', () => {
  // Codex P3 at 8617423: the save marks kInfluencer (the False Messiah) unlocked at level 0, but the game never offers it.
  const ch = (type: string, lvl: number, extra = {}) => ({ type, name: type, unlocked: true, lvl, num_battles: 0, harvest_upgrades: {}, ...extra });
  const town = { chars: [ch('kDefault', 3), ch('kInfluencer', 0), ch('kShade', 0)], char_worker_order: ['kDefault', 'kShade'] } as unknown as Town;
  const map = { launch: { x: 0, aim: [0, 1] }, buildings: [] } as unknown as MapInfo;

  it('leaves out a character the game does not offer', () => {
    const types = workerOrder(town, null, map).rows.map((r) => r.type);
    expect(types).not.toContain('kInfluencer');
    expect(types).toEqual(expect.arrayContaining(['kDefault', 'kShade']));
  });
});
