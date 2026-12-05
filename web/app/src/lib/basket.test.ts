// The buy basket (lib/basket): stacked rows as one request, the stock left after them, plain clashes between rows, the
// sheet's title in short form and its steps in place words.
import { describe, expect, it } from 'vitest';
import type { MapInfo } from '../engine/types';
import type { BuyCtx } from './autobuy';
import { addEntry, basketClash, entriesConflict, basketRequest, groupTitle, landPriced, shortTitle, stepLines, stockAfter, type BasketEntry } from './basket';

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

// the maintainer's basket of 5 Dec ~14:5x, row by row as he pressed them ("conflicting list or something wont work"): rows
// that touch the same tiles, plots or cells never sit in the basket together; the newer replaces the older.
describe('conflicting rows: the newer replaces the older (5 Dec)', () => {
  const fp4 = { w: 2, h: 2, cells: [[0, 0], [1, 0], [0, 1], [1, 1]] };
  const one = (name: string) => ({ name, cat: null, fp: [fp1, fp1, fp1, fp1], roles: {} });
  const forests = [201, 202, 203].map((id, i) => b(id, 'kForest', 'Forest', 'resource', [[20 + 2 * i, 4], [21 + 2 * i, 4], [20 + 2 * i, 5], [21 + 2 * i, 5]]));
  const town = {
    ...m,
    defs: { ...m.defs, kForest: { name: 'Forest', cat: null, fp: [fp4, fp4, fp4, fp4], roles: {} }, kGrandTree: one('Grand Tree'),
      kGraniteSlab: one('Granite Slab'), kGatherersHut: one("Gatherer's Hut") },
    buildings: [...m.buildings, ...forests],
  } as unknown as MapInfo;
  const swap = (id: number, cells: [number, number][], to: string) =>
    [{ kind: 'dismantle' as const, id, type: id >= 200 ? 'kForest' : 'kBoulder' }, ...cells.map(([x, y]) => ({ kind: 'build' as const, type: to, place: [x, y, 0] as [number, number, number] }))];
  const allForests = e('allF', { title: 'Replace all 25 Forests with 100 Grand Trees (lvl 3)', items: forests.flatMap((f) => swap(f.id, f.cells as [number, number][], 'kGrandTree')), cost: { kGold: 900 } });
  const allBoulders = e('allB', { title: 'Replace all 41 Boulders with 41 Granite Slabs', items: [...swap(111, [[10, 8]], 'kGraniteSlab'), ...swap(112, [[12, 6]], 'kGraniteSlab')], cost: { kGold: 400 } });
  const wheat = e('wheat', { title: 'Replace 1/25 Forests (lvl 3) with 4 Dense Wheats', items: swap(201, forests[0].cells as [number, number][], 'kDenseWheat'), cost: { kGold: 200 } });
  const grandN = e('grandN', { title: '+2 Grand Trees (up to 82 fit)', items: [[30, 10], [31, 10]].map(([x, y]) => ({ kind: 'build' as const, type: 'kGrandTree', place: [x, y, 0] as [number, number, number] })), cost: { kGold: 100 } });
  const plot = e('plot', { title: "Buy land + Gatherer's Hut, 2 Grand Trees, 1 Forest", items: [{ kind: 'land', chunk: [2, 1] },
    { kind: 'build', type: 'kGatherersHut', place: [17, 12, 0] }, { kind: 'build', type: 'kGrandTree', place: [18, 12, 0] }, { kind: 'build', type: 'kGrandTree', place: [19, 12, 0] },
    { kind: 'build', type: 'kForest', place: [17, 13, 0] }], cost: { kGold: 600 } });
  const lumber = e('lumber', { title: "Replace 1/6 Forests in Lumberyard's reach for 4 Grand Trees", items: swap(202, forests[1].cells as [number, number][], 'kGrandTree'), cost: { kGold: 150 } });
  const hut = e('hut', { title: "Gatherer's Hut right of the Single Family Home", items: [{ kind: 'build', type: 'kGatherersHut', place: [34, 10, 0] }], cost: { kGold: 80 } });
  const press = (rows: BasketEntry[]) => rows.reduce<{ entries: BasketEntry[]; notes: (string | null)[] }>((acc, r) => {
    const n = addEntry(acc.entries, r, town);
    return { entries: n.entries, notes: [...acc.notes, n.replaced] };
  }, { entries: [], notes: [] });

  it('his mix as he pressed it: the single-Forest row replaces Replace all; the rest stay and buy cleanly', () => {
    const got = press([allForests, allBoulders, wheat, grandN, plot, lumber, hut]);
    expect(got.entries.map((x) => x.key)).toEqual(['allB', 'wheat', 'grandN', 'plot', 'lumber', 'hut']);
    expect(got.notes).toEqual([null, null, 'Replaced: “Replace all 25 Forests with 100 Grand Trees (lvl 3)”, it used the same Forest.', null, null, null, null]);
    expect(got.entries[1].note).toMatch(/^Replaced: “Replace all 25 Forests/);
    // what is left never clashes: "Yes, buy all" buys exactly the list, at its cost
    expect(basketClash(got.entries, { kGold: 100000 }, ctx, town)).toBeNull();
    expect(stockAfter({ kGold: 100000 }, got.entries)).toEqual({ kGold: 100000 - 400 - 200 - 100 - 600 - 150 - 80 });
  });
  it('Replace all pressed last takes out every single-Forest row it covers, in one note', () => {
    const got = press([wheat, allBoulders, lumber, hut, allForests]);
    expect(got.entries.map((x) => x.key)).toEqual(['allB', 'hut', 'allF']);
    expect(got.notes[4]).toBe('Replaced: “Replace 1/25 Forests (lvl 3) with 4 Dense Wheats”, it used the same Forest; “Replace 1/6 Forests in Lumberyard\'s reach for 4 Grand Trees”, it used the same Forest.');
    expect(basketClash(got.entries, { kGold: 100000 }, ctx, town)).toBeNull();
  });
  it('a fill on the same cells as another row conflicts (never recounted): the newer one stays', () => {
    const fill = e('fill', { title: '+2 Grand Trees (up to 82 fit)', items: [{ kind: 'build', type: 'kGrandTree', place: [34, 10, 0] }, { kind: 'build', type: 'kGrandTree', place: [35, 10, 0] }] });
    expect(entriesConflict(hut, fill, town)).toBe('it needed the same ground');
    expect(press([hut, fill]).entries.map((x) => x.key)).toEqual(['fill']);
    // a fill on its own cells sits beside the others
    expect(entriesConflict(grandN, allForests, town)).toBeNull();
  });
  it('the same plot, a moved building, several of a kind', () => {
    const plot2 = e('plot2', { title: 'Buy land + Forest', items: [{ kind: 'land', chunk: [2, 1] }, { kind: 'build', type: 'kForest', place: [20, 12, 0] }] });
    expect(entriesConflict(plot, plot2, town)).toBe('it bought the same plot');
    const mv = e('mv', { title: 'Build House', items: [{ kind: 'build', type: 'kHouse', place: [0, 0, 0] }], moves: [{ id: 111, type: 'kBoulder', name: 'Boulder', from: [10, 8, 0], to: [9, 8, 0] }] });
    expect(entriesConflict(allBoulders, mv, town)).toBe('it used the same Boulder');
    const two = e('two', { title: 'Upgrade 2 Forests', items: [{ kind: 'upgrade', id: 201, type: 'kForest' }, { kind: 'upgrade', id: 202, type: 'kForest' }] });
    expect(entriesConflict(allForests, two, town)).toBe('it used the same Forests');
    // pressing a row already in the basket keeps one copy
    expect(addEntry([hut], hut, town).entries).toHaveLength(1);
  });
});
