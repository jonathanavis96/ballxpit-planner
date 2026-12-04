// A Buy next order step in the game: land first, then what it removes, then the moves, then the build; and the step's
// picture uses the step's own spot, not the ranked row's.
import { describe, expect, it } from 'vitest';
import type { BuyDetail, BuyRow, BuyStep, MapInfo } from '../engine/types';
import { buyActions, orderMoves, stepDetail } from './buyActions';

const fp1 = { w: 1, h: 1, cells: [[0, 0]] };
const fp2 = { w: 2, h: 2, cells: [[0, 0], [1, 0], [0, 1], [1, 1]] };
const m = {
  grid: [40, 30], tiles: [], chunks: [], launch: { x: 0, aim: [0, 1] }, plannable: [],
  defs: { kForest: { name: 'Forest', cat: null, fp: [fp2, fp2, fp2, fp2], roles: {} }, kWheatField: { name: 'Wheat Field', cat: null, fp: [fp1, fp1, fp1, fp1], roles: {} } },
  buildings: [{ id: 7, type: 'kWheatField', name: 'Wheat Field', x: 12, y: 17, rot: 0, cells: [[12, 17]] }, { id: 9, type: 'kWheatField', name: 'Wheat Field', x: 3, y: 4, rot: 0, cells: [[3, 4]] }],
} as unknown as MapInfo;
const side = { value: 0, rates: {}, harvest: null, launch: { x: 0, aim: [0, 1] } } as unknown as BuyDetail['before'];
const detail = (o: Partial<BuyDetail>): BuyDetail => ({ key: 'k', added: [], moves: [], removed: [], upgraded: [], chunk: null, before: side, after: side, ...o });
const step = (o: Partial<BuyStep>): BuyStep => ({
  step: 1, key: 'k', label: 'L', cost: {}, gain_h: 1, payback_h: 1, wait_h: 0, harvests: 0, at_h: 0, why: '', stock_after: {}, value_after: 0,
  place: null, places: null, moves: null, staff: null, chunk: null, also: [], ...o,
});
const row = (o: Partial<BuyRow>): BuyRow => ({ key: 'k', kind: 'build', type: null, name: 'n', cost: {}, log: [], ...o } as BuyRow);

describe('buy order steps in the game', () => {
  it('lists land, then the removal, then moves, then the build', () => {
    const s = step({ chunk: [1, 3], place: [17, 14, 0], moves: [{ id: 9, type: 'kWheatField', name: 'Wheat Field', from: [3, 4, 0], to: [5, 4, 1] }] });
    const d = detail({ removed: [{ id: 7, type: 'kWheatField', cells: [[12, 17]] }], chunk: [1, 3] });
    const a = buyActions(m, s, row({ kind: 'land', type: 'kForest' }), d);
    expect(a.map((x) => x.kind)).toEqual(['land', 'remove', 'move', 'build']);
    expect(a[0].text).toMatch(/Buy the land plot \(1,3\)/);
    expect(a[1].text).toBe('Remove the Wheat Field at (12,17) (Dismantle)');
    expect(a[2].text).toBe('Move the Wheat Field from (3,4) to (5,4), a quarter turn');
    expect(a[3].text).toBe('Build the Forest at (17,14)');
  });
  it('a replacement: remove the old tile before building the new one', () => {
    // a replacement's spots are [id, x, y, rot] (buynext.rs NEW_ID 5000 and up)
    const a = buyActions(m, step({ places: [[5000, 12, 17, 0]] }), row({ kind: 'replace', type: 'kForest' }), detail({ removed: [{ id: 7, type: 'kWheatField', cells: [[12, 17]] }] }));
    expect(a.map((x) => x.kind)).toEqual(['remove', 'build']);
    expect(a[1].text).toBe('Build the Forest at (12,17)');
    expect(buyActions(m, step({ places: [[5000, 1, 2, 0], [5001, 3, 4, 0]] }), row({ kind: 'replace', type: 'kForest' }), detail({}))[0].text).toBe('Build 2 Forests at (1,2), (3,4)');
  });
  it('bare land is one step; an upgrade is its label', () => {
    expect(buyActions(m, step({ chunk: [2, 2] }), row({ kind: 'land' }), detail({ chunk: [2, 2] })).map((x) => x.kind)).toEqual(['land']);
    expect(buyActions(m, step({ label: 'Upgrade 11 Boulders' }), row({ kind: 'upgrade', type: 'kBoulder' }), detail({}))).toEqual([{ kind: 'upgrade', text: 'Upgrade 11 Boulders' }]);
  });
  it("draws the step's own spot, not the ranked row's", () => {
    const d = detail({ added: [{ id: 99, type: 'kForest', cells: [[8, 15]] }] });
    const p = stepDetail(m, step({ place: [12, 12, 0] }), row({ type: 'kForest' }), d)!;
    expect(p.added[0].cells).toEqual([[12, 12], [13, 12], [12, 13], [13, 13]]);
    expect(stepDetail(m, step({}), row({ type: 'kForest' }), undefined)).toBeNull();
  });
  it('orders moves so each lands on free cells, lifting one aside for a swap', () => {
    const a = (id: number, x: number, y: number) => ({ id, type: 'kWheatField', name: id === 7 ? 'Villa' : 'Home', from: [x, y, 0] as [number, number, number] });
    // 9 moves onto 7's spot, 7 moves away: 7 first
    expect(orderMoves(m, [{ ...a(9, 3, 4), to: [12, 17, 0] }, { ...a(7, 12, 17), to: [1, 1, 0] }], new Set()).map((x) => x.text))
      .toEqual(['Move the Villa from (12,17) to (1,1)', 'Move the Home from (3,4) to (12,17)']);
    // a removed building frees its spot first
    expect(orderMoves(m, [{ ...a(9, 3, 4), to: [12, 17, 0] }], new Set([7])).map((x) => x.text)).toEqual(['Move the Home from (3,4) to (12,17)']);
    // a swap: lift one, move the other, put the first down
    expect(orderMoves(m, [{ ...a(7, 12, 17), to: [3, 4, 0] }, { ...a(9, 3, 4), to: [12, 17, 0] }], new Set()).map((x) => x.text))
      .toEqual(['Move the Villa at (12,17) to any free spot for now', 'Move the Home from (3,4) to (12,17)', 'Put the Villa down at (3,4)']);
    // blocked by a building that stays (not removed, not moving): ends, listing the move as given
    expect(orderMoves(m, [{ ...a(9, 3, 4), to: [12, 17, 0] }], new Set()).map((x) => x.text)).toEqual(['Move the Home from (3,4) to (12,17)']);
    // two moves onto the same cells: ends too
    expect(orderMoves(m, [{ ...a(9, 3, 4), to: [12, 17, 0] }, { ...a(7, 12, 17), to: [12, 17, 0] }], new Set()).length).toBeGreaterThan(0);
  });
});
