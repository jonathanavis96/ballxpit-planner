import { describe, expect, it } from 'vitest';
import type { Cell } from '../engine/types';
import { fitsAt, turnedPos } from './placement';

const owned = new Set(Array.from({ length: 36 }, (_, i) => `${i % 6},${Math.floor(i / 6)}`));
const box = (x: number, y: number): Cell[] => [[x, y], [x + 1, y], [x, y + 1], [x + 1, y + 1]];

describe('fitsAt (town editor placement)', () => {
  const town = [
    { id: 1, cells: box(0, 0) },
    { id: 2, cells: box(3, 3), planned: true },
  ];
  it('refuses a cell on a planned building', () => {
    expect(fitsAt(1, box(2, 2), town, owned)).toBe(false);
  });
  it('refuses a cell on a built building and off the owned tiles', () => {
    expect(fitsAt(2, box(1, 1), town, owned)).toBe(false);
    expect(fitsAt(1, box(5, 0), town, owned)).toBe(false);
  });
  it('lets a building sit where it is and move to free owned tiles', () => {
    expect(fitsAt(2, box(3, 3), town, owned)).toBe(true);
    expect(fitsAt(1, box(0, 3), town, owned)).toBe(true);
  });
});

describe('turnedPos (Turn / R in the town editor)', () => {
  // a 2x1 footprint: rot 0 and 2 lie along x, rot 1 and 3 stand along y
  const bar = (x: number, y: number): Cell[] => [[x, y], [x + 1, y]];
  const defs = {
    kBar: { name: 'Bar', cat: null, roles: {}, fp: [0, 1, 2, 3].map((r) => ({ cells: r % 2 ? [[0, 0], [0, 1]] as Cell[] : [[0, 0], [1, 0]] as Cell[], w: r % 2 ? 1 : 2, h: r % 2 ? 2 : 1 })) },
  };
  const sel = { id: 1, type: 'kBar', x: 0, y: 0, rot: 0 as const };
  it('turns a building where the turned footprint is free', () => {
    expect(turnedPos(sel, defs, [{ id: 1, cells: bar(0, 0) }], owned)).toEqual({ x: 0, y: 0, rot: 1 });
  });
  it('refuses a turn onto a built or planned neighbour', () => {
    expect(turnedPos(sel, defs, [{ id: 1, cells: bar(0, 0) }, { id: 2, cells: [[0, 1]] }], owned)).toBeNull();
    const plannedNeighbour = { id: 3, cells: [[0, 1]] as Cell[], planned: true };
    expect(turnedPos(sel, defs, [{ id: 1, cells: bar(0, 0) }, plannedNeighbour], owned)).toBeNull();
  });
  it('refuses a turn off the owned land', () => {
    expect(turnedPos({ ...sel, y: 5 }, defs, [{ id: 1, cells: bar(0, 5) }], owned)).toBeNull();
  });
});
