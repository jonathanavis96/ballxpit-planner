// The buy basket (lib/basket): stacked rows as one request, the stock left after them, plain clashes between rows, the
// sheet's title in short form and its steps in place words.
import { describe, expect, it } from 'vitest';
import type { MapInfo } from '../engine/types';
import type { BuyCtx } from './autobuy';
import { basketClash, basketRequest, groupTitle, landPriced, shortTitle, stepLines, stockAfter, type BasketEntry } from './basket';

const fp1 = { w: 1, h: 1, cells: [[0, 0]] };
const fp2 = { w: 2, h: 2, cells: [[0, 0], [1, 0], [0, 1], [1, 1]] };
const b = (id: number, type: string, name: string, role: string, cells: [number, number][]) =>
  ({ id, type, name, role, x: cells[0][0], y: cells[0][1], rot: 0, planned: false, cells });
const m = {
  grid: [40, 30], tiles: [], launch: { x: 0, aim: [0, 1] }, plannable: [],
  chunks: [{ cx: 0, cy: 1, owned: true }, { cx: 1, cy: 1, owned: true }, { cx: 2, cy: 1, owned: false }],
  defs: {
    kFarm: { name: 'Farm', cat: null, fp: [fp2, fp2, fp2, fp2], roles: {} }, kBoulder: { name: 'Boulder', cat: null, fp: [fp1, fp1, fp1, fp1], roles: {} },
    kDenseWheat: { name: 'Dense Wheat', cat: null, fp: [fp1, fp1, fp1, fp1], roles: {} }, kHouse: { name: 'House', cat: null, fp: [fp2, fp2, fp2, fp2], roles: {} },
  },
  buildings: [
    b(1, 'kFarm', 'Farm', 'workstation', [[12, 8], [13, 8], [12, 9], [13, 9]]),
    b(111, 'kBoulder', 'Boulder', 'resource', [[10, 8]]),
    b(112, 'kBoulder', 'Boulder', 'resource', [[12, 6]]),
  ],
} as unknown as MapInfo;
const types: Record<number, string> = { 1: 'kFarm', 111: 'kBoulder', 112: 'kBoulder' };
const ctx: BuyCtx = { level: () => 0, typeOf: (id) => types[id], at: () => undefined, buildCost: () => undefined, upgradeCost: () => undefined };
const e = (key: string, p: Partial<BasketEntry>): BasketEntry => ({ key, title: key, items: [], moves: [], cost: {}, note: null, ...p });

describe('the basket', () => {
  it('is one request in order, the re-laid moves once at the front', () => {
    const a = e('a', { items: [{ kind: 'upgrade', id: 1, type: 'kFarm', cost: { kGold: 100 } }], cost: { kGold: 100 } });
    const c = e('c', { items: [{ kind: 'build', type: 'kDenseWheat', place: [4, 7, 0], cost: { kGold: 50 } }], cost: { kGold: 50 } });
    const req = basketRequest([a, c], [{ id: 111, type: 'kBoulder', name: 'Boulder', from: [10, 8, 0], to: [9, 8, 0] }]);
    expect(req.buys.map((i) => i.kind)).toEqual(['move', 'upgrade', 'build']);
  });
  it('leaves the stock the later rows see (refunds put back)', () => {
    expect(stockAfter({ kGold: 1000, kWood: 10 }, [e('a', { cost: { kGold: 300 } }), e('b', { cost: { kGold: 250, kWood: -12 } })]))
      .toEqual({ kGold: 450, kWood: 22 });
  });
});

describe('plots priced in order (review of #252)', () => {
  it('a later row\'s plot costs 100 gold more for each plot before it', () => {
    const land = (k: string, cx: number) => e(k, { items: [{ kind: 'land', chunk: [cx, 2], cost: { kGold: 300 } }, { kind: 'build', type: 'kHouse', place: [cx * 8, 12, 0], cost: { kGold: 200 } }], cost: { kGold: 500 } });
    const up = e('up', { items: [{ kind: 'upgrade', id: 1, type: 'kFarm', cost: { kGold: 50 } }], cost: { kGold: 50 } });
    const p = landPriced([land('a', 0), up, land('b', 1), land('c', 2)]);
    expect(p.map((x) => x.cost.kGold)).toEqual([500, 50, 600, 700]);
    expect(p.map((x) => x.items[0].cost?.kGold)).toEqual([300, 50, 400, 500]);
    expect(p[2].items[1].cost).toEqual({ kGold: 200 });
    // taking the first out prices the others down again
    expect(landPriced([land('b', 1), land('c', 2)]).map((x) => x.cost.kGold)).toEqual([500, 600]);
  });
});

describe('clashes in a plain line', () => {
  it('none for rows that do not touch', () => {
    const a = e('a', { items: [{ kind: 'upgrade', id: 1, type: 'kFarm' }], cost: { kGold: 100 } });
    const c = e('c', { items: [{ kind: 'build', type: 'kDenseWheat', place: [4, 7, 0] }], cost: { kGold: 50 } });
    expect(basketClash([a, c], { kGold: 200 }, ctx, m)).toBeNull();
  });
  it('two rows upgrading one building', () => {
    const a = e('Upgrade the Farm', { items: [{ kind: 'upgrade', id: 1, type: 'kFarm' }] });
    const c = e('Upgrade the Farm and its tiles', { items: [{ kind: 'upgrade', id: 1, type: 'kFarm' }] });
    expect(basketClash([a, c], {}, ctx, m)).toBe('“Upgrade the Farm” and “Upgrade the Farm and its tiles” both upgrade the Farm: buy one, then run Buy next again.');
  });
  it('a tile one row takes down and another needs', () => {
    const a = e('Swap', { items: [{ kind: 'dismantle', id: 111, type: 'kBoulder' }] });
    const c = e('Upgrade', { items: [{ kind: 'upgrade', id: 111, type: 'kBoulder' }] });
    expect(basketClash([a, c], {}, ctx, m)).toMatch(/^“Swap” takes down the Boulder left of the Farm, which “Upgrade” needs/);
    expect(basketClash([c, a], {}, ctx, m)).toMatch(/^“Swap” takes down the Boulder left of the Farm, which “Upgrade” needs/);
  });
  it('two rows wanting the same ground', () => {
    const a = e('Build Dense Wheat', { items: [{ kind: 'build', type: 'kDenseWheat', place: [4, 7, 0] }] });
    const c = e('Build House', { items: [{ kind: 'build', type: 'kHouse', place: [3, 6, 0] }] });
    expect(basketClash([a, c], {}, ctx, m)).toMatch(/^“Build Dense Wheat” and “Build House” both need the spot .*: buy one, then run Buy next again\.$/);
    // one row's own tiles never clash with each other
    const own = e('Two', { items: [{ kind: 'build', type: 'kDenseWheat', place: [4, 7, 0] }, { kind: 'build', type: 'kDenseWheat', place: [5, 7, 0] }] });
    expect(basketClash([own], {}, ctx, m)).toBeNull();
  });
  it('the same plot twice', () => {
    const a = e('Land A', { items: [{ kind: 'land', chunk: [2, 1] }] });
    const c = e('Land B', { items: [{ kind: 'land', chunk: [2, 1] }] });
    expect(basketClash([a, c], {}, ctx, m)).toMatch(/^“Land A” and “Land B” both buy the plot right of the Farm/);
  });
  it('a later row the stock no longer pays for', () => {
    const a = e('A', { cost: { kGold: 150 } }), c = e('B', { cost: { kGold: 100 } });
    expect(basketClash([a, c], { kGold: 200 }, ctx, m)).toBe('After the ones above it, “B” needs 50 gold more than you have: take one out.');
  });
  it('a building an earlier purchase adds (the engine\'s simulated id)', () => {
    expect(basketClash([e('A', { items: [{ kind: 'upgrade', id: 5001, type: 'kFarm' }] })], {}, ctx, m)).toMatch(/changes a building another purchase adds/);
  });
});

describe('the sheet in words', () => {
  it('a row in short form', () => {
    expect(shortTitle("Swap one of 9 Forests (level 3) in Lumberyard #29's reach for 4 Grand Trees"))
      .toBe("Swap 1/9 Forests (lvl 3) in Lumberyard's reach for 4 Grand Trees (lvl 1)");
    expect(shortTitle("Swap one of 9 Forests (level 3) in Lumberyard #29's reach for 4 Grand Trees at level 2"))
      .toBe("Swap 1/9 Forests (lvl 3) in Lumberyard's reach for 4 Grand Trees (lvl 2)");
    expect(shortTitle('Build Gold Mine')).toBe('Build Gold Mine');
    expect(groupTitle('Upgrade 20 Dense Wheats level 2 -> 3 (each)', 17, 20)).toBe('Upgrade 17/20 Dense Wheats to lvl 3');
    expect(groupTitle('Upgrade 20 Dense Wheats level 2 -> 3 (each)', 20, 20)).toBe('Upgrade 20 Dense Wheats to lvl 3');
    expect(groupTitle('Upgrade all 42 Granite Slabs level 1 -> 2', 28, 42)).toBe('Upgrade 28/42 Granite Slabs to lvl 2');
    expect(groupTitle('Upgrade all 42 Granite Slabs level 1 -> 2', 42, 42)).toBe('Upgrade 42 Granite Slabs to lvl 2');
  });
  it('steps by place: a take-down, a tile where it stood, the next beside it', () => {
    const lines = stepLines([
      { kind: 'move', id: 112, to: [20, 8, 0] },
      { kind: 'dismantle', id: 111, type: 'kBoulder', cost: { kGold: -350, kWheat: -12 } },
      { kind: 'build', type: 'kDenseWheat', place: [10, 8, 0], cost: { kGold: 150 } },
      { kind: 'build', type: 'kDenseWheat', place: [11, 8, 0], cost: { kGold: 150 } },
      { kind: 'build', type: 'kDenseWheat', place: [4, 7, 0], cost: { kGold: 150 } },
    ], [], m, () => undefined);
    expect(lines.map((l) => l.text)).toEqual([
      'Take down Boulder #111 left of the Farm: refund 350 gold, 12 wheat',
      'Build Dense Wheat where Boulder #111 stood',
      'Build Dense Wheat right of the one in step 2',
      'Build Dense Wheat below and left of the Farm',
    ]);
    expect(lines.map((l) => l.off)).toEqual([true, false, false, false]);
    expect(lines.every((l) => !/\(\d+,\d+\)/.test(l.text))).toBe(true);
  });
  it('several tiles on one taken-down building: the first names it, the next ones the tile beside them', () => {
    const big = { ...m, buildings: [...m.buildings, b(7, 'kHouse', 'House', 'house', [[2, 8], [3, 8], [2, 9], [3, 9]])] } as unknown as MapInfo;
    const lines = stepLines([
      { kind: 'dismantle', id: 7, type: 'kHouse' },
      { kind: 'build', type: 'kBoulder', place: [2, 8, 0] }, { kind: 'build', type: 'kBoulder', place: [3, 8, 0] },
      { kind: 'build', type: 'kBoulder', place: [2, 9, 0] },
    ], [], big, () => undefined);
    expect(lines.slice(1).map((l) => l.text)).toEqual(['Build Boulder where House #7 stood', 'Build Boulder right of the one in step 2', 'Build Boulder above the one in step 2']);
    // no price of its own (priced as part of its row): none shown
    expect(lines[1].cost).toBeNull();
    expect(stepLines([{ kind: 'build', type: 'kBoulder', place: [2, 8, 0] }], [{}], big, () => undefined)[0].cost).toBeNull();
  });
});
