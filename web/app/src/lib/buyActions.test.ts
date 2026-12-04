// A Buy next order step in the game: land first, then what it removes, then the moves, then the build; and the step's
// picture uses the step's own spot, not the ranked row's.
import { describe, expect, it } from 'vitest';
import type { BuyDetail, BuyRow, BuyStep, MapInfo } from '../engine/types';
import { buyActions, orderText, stepDetail } from './buyActions';

const fp1 = { w: 1, h: 1, cells: [[0, 0]] };
const fp2 = { w: 2, h: 2, cells: [[0, 0], [1, 0], [0, 1], [1, 1]] };
const m = {
  grid: [40, 30], tiles: [], chunks: [], launch: { x: 0, aim: [0, 1] }, plannable: [],
  defs: { kForest: { name: 'Forest', cat: null, fp: [fp2, fp2, fp2, fp2], roles: {} }, kWheatField: { name: 'Wheat Field', cat: null, fp: [fp1, fp1, fp1, fp1], roles: {} } },
  // resource tiles name no place: with no other building every spot is "the spot" (lib/place.test.ts has the words)
  buildings: [{ id: 7, type: 'kWheatField', name: 'Wheat Field', role: 'resource', x: 12, y: 17, rot: 0, cells: [[12, 17]] }, { id: 9, type: 'kWheatField', name: 'Wheat Field', role: 'resource', x: 3, y: 4, rot: 0, cells: [[3, 4]] }],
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
    expect(a[0].text).toBe('Buy the 1st plot from the left, outlined in red');
    expect(a[1].text).toBe('Remove the Wheat Field (Dismantle)');
    expect(a[2].text).toBe('Move the Wheat Field from the spot to the spot, a quarter turn');
    expect(a[3].text).toBe('Build the Forest at the spot');
  });
  it('a replacement: remove the old tile before building the new one', () => {
    // a replacement's spots are [id, x, y, rot] (buynext.rs NEW_ID 5000 and up)
    const a = buyActions(m, step({ places: [[5000, 12, 17, 0]] }), row({ kind: 'replace', type: 'kForest' }), detail({ removed: [{ id: 7, type: 'kWheatField', cells: [[12, 17]] }] }));
    expect(a.map((x) => x.kind)).toEqual(['remove', 'build']);
    expect(a[1].text).toBe('Build the Forest at the spot');
    expect(buyActions(m, step({ places: [[5000, 1, 2, 0], [5001, 3, 4, 0]] }), row({ kind: 'replace', type: 'kForest' }), detail({}))[0].text).toBe('Build 2 Forests at the spot, the spot');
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
  it("says engine-rs's order of the moves as it is, a parked building put down later", () => {
    const o = { ok: true, error: null, steps: [
      { step: 1, id: 7, from: [12, 17, 0], to: [20, 20, 0], turns: 0, parking: true },
      { step: 2, id: 9, from: [3, 4, 0], to: [12, 17, 1], turns: 1, parking: false },
      { step: 3, id: 7, from: [20, 20, 0], to: [3, 4, 0], turns: 0, parking: false },
    ] } as const;
    expect(orderText(m, o as never).map((x) => x.text)).toEqual(['Move the Wheat Field from the spot to the spot for now',
      'Move the Wheat Field from the spot to the spot, a quarter turn', 'Put the Wheat Field down at the spot']);
    // an order step's own order comes before its moves as listed
    const s = step({ moves: [{ id: 9, type: 'kWheatField', name: 'Wheat Field', from: [3, 4, 0], to: [12, 17, 1] }], order: o as never });
    expect(buyActions(m, s, row({ kind: 'upgrade' }), detail({})).filter((x) => x.kind === 'move').length).toBe(3);
  });
});
