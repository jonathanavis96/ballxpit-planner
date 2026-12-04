// Places in a player's words: no grid coordinate or #id left in a Buy next row's text, and what a row points at.
import { describe, expect, it } from 'vitest';
import type { MapInfo } from '../engine/types';
import { buildingWords, placeText, plotWords, rowTargets, shiftWords, spotWords } from './place';

const fp1 = { w: 1, h: 1, cells: [[0, 0]] };
const fp2 = { w: 2, h: 2, cells: [[0, 0], [1, 0], [0, 1], [1, 1]] };
const b = (id: number, type: string, name: string, role: string, cells: [number, number][]) =>
  ({ id, type, name, role, x: cells[0][0], y: cells[0][1], rot: 0, planned: false, cells });
// two plots owned side by side (x 0-15, y 6-11), a row of plots above and below them not owned
const m = {
  grid: [40, 30], tiles: [], launch: { x: 0, aim: [0, 1] }, plannable: [],
  chunks: [
    { cx: 0, cy: 2, owned: false }, { cx: 1, cy: 2, owned: false },
    { cx: 0, cy: 1, owned: true }, { cx: 1, cy: 1, owned: true }, { cx: 2, cy: 1, owned: false },
    { cx: 0, cy: 0, owned: false }, { cx: 1, cy: 0, owned: false },
  ],
  defs: {
    kFarm: { name: 'Farm', cat: null, fp: [fp2, fp2, fp2, fp2], roles: {} }, kBoulder: { name: 'Boulder', cat: null, fp: [fp1, fp1, fp1, fp1], roles: {} },
    kDenseWheat: { name: 'Dense Wheat', cat: null, fp: [fp1, fp1, fp1, fp1], roles: {} }, kHouse: { name: 'House', cat: null, fp: [fp2, fp2, fp2, fp2], roles: {} },
  },
  buildings: [
    b(1, 'kFarm', 'Farm', 'workstation', [[12, 8], [13, 8], [12, 9], [13, 9]]),
    b(2, 'kHouse', 'House', 'house', [[2, 8], [3, 8], [2, 9], [3, 9]]),
    b(3, 'kHouse', 'House', 'house', [[6, 10], [7, 10], [6, 11], [7, 11]]),
    b(111, 'kBoulder', 'Boulder', 'resource', [[10, 8]]),
    b(112, 'kBoulder', 'Boulder', 'resource', [[12, 6]]),
  ],
} as unknown as MapInfo;

describe('places in words', () => {
  it('names a plot by its neighbour and its row of plots', () => {
    expect(plotWords(m, 2, 1)).toBe('the plot right of the Farm (2nd row from the top)');
    expect(plotWords(m, 1, 2)).toBe('the plot above the Farm (top row)');
    expect(plotWords(m, 0, 0)).toBe('the plot below and left of the Farm (bottom row)');
    expect(spotWords(m, 12, 8)).toBe("the Farm's spot");
  });
  it('names a building alone when it is one of a kind, else by its neighbour', () => {
    expect(buildingWords(m, 1)).toBe('the Farm');
    expect(buildingWords(m, 111)).toBe('the Boulder left of the Farm');
    expect(buildingWords(m, 112)).toBe('the Boulder below the Farm');
    expect(buildingWords(m, 999, 'Dense Wheat')).toBe('the Dense Wheat');
  });
  it('says a move as tiles from where it stands', () => {
    expect(shiftWords(2, 0)).toBe('2 tiles right');
    expect(shiftWords(-1, -3)).toBe('1 tile left and 3 down');
    expect(shiftWords(0, 1)).toBe('1 tile up');
    expect(shiftWords(0, 0)).toBe('where it is');
  });
  it('names a spot, and a spot on land not owned yet', () => {
    expect(spotWords(m, 15, 9)).toBe('the spot right of the Farm');
    expect(spotWords(m, 20, 9)).toBe('the new plot');
  });
  it('leaves no grid coordinate or #id in an engine row text', () => {
    expect(placeText(m, 'Buy land (2,1) (nothing built on it)')).toBe('Buy the plot right of the Farm (2nd row from the top) (nothing built on it)');
    expect(placeText(m, 'Buy land (2,1) + Dense Wheat at (17,8)')).toBe('Buy the plot right of the Farm (2nd row from the top) + Dense Wheat on the new plot');
    expect(placeText(m, 'Replace Boulder #111 at (10,8) with Dense Wheat')).toBe('Replace the Boulder left of the Farm with Dense Wheat');
    expect(placeText(m, 'Upgrade Farm #1 at (12,8) to level 3')).toBe('Upgrade the Farm to level 3');
    expect(placeText(m, 'Dismantle Boulder #112 at (12,6)')).toBe('Dismantle the Boulder below the Farm');
    expect(placeText(m, 'on the cells of #111, #112')).toBe('on the cells of the Boulder left of the Farm, the Boulder below the Farm');
    expect(placeText(m, 'Makes room by moving Boulder #111 to (15,9)')).toBe('Makes room by moving the Boulder left of the Farm to the spot right of the Farm');
    for (const t of ['Buy land (0,0)', 'Swap Boulder #111 at (10,8) for Dense Wheat', 'Build a Farm at (4,7)']) expect(placeText(m, t)).not.toMatch(/\(-?\d+, ?-?\d+\)|#\d/);
    expect(placeText(m, 'Replace one of 42 Boulders with Dense Wheat')).toBe('Replace one of 42 Boulders with Dense Wheat');
    expect(placeText(null, 'Buy land (2,1)')).toBe('Buy land (2,1)');
  });
  it("points at the row's plot, buildings and new cells", () => {
    expect(rowTargets(m, { kind: 'land', type: null, chunk: [2, 1] })).toEqual({ chunk: [2, 1], ids: [], cells: [] });
    expect(rowTargets(m, { kind: 'replace', type: 'kDenseWheat', dismantles: [111, 4040], places: [[5000, 10, 8, 0]] }))
      .toEqual({ chunk: null, ids: [111], cells: [[10, 8]] });
    expect(rowTargets(m, { kind: 'build', type: 'kFarm', place: [4, 6, 0] }).cells).toEqual([[4, 6], [5, 6], [4, 7], [5, 7]]);
  });
});
