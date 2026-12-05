// Buy next's purchases through the helper (lib/autobuy): each row kind as the helper's items, groups, moves as the
// plan, Buy all's in-order prefix, and what is missing in plain words.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { buyControl } from '../components/BuyHelper';
import { mockHelper, realHelper, type HelperStatus } from '../helper/client';
import { setDemoStock } from './autobuyDemo';
import type { BuyNextOut, BuyRow, BuyStep } from '../engine/types';
import type { Move } from '../engine/engine-types';
import { autoPick, buyAll, buyFlags, buyHeading, dismantleText, itemText, missingText, netText, relaidMoves, requestOf, rowBuy, rowItems, sellAll, stackAt, stackNs, type BuyCtx } from './autobuy';

const ctx: BuyCtx = {
  level: (id) => ({ 5: 1, 6: 1, 7: 2, 40: 2 } as Record<number, number>)[id],
  typeOf: (id) => ({ 5: 'kWheatField', 6: 'kWheatField', 7: 'kWheatField', 40: 'kFarm', 12: 'kBoulder', 13: 'kBoulder' } as Record<number, string>)[id],
  at: (id) => (id === 12 ? [3, 4] : undefined),
  buildCost: (t) => ({ kGoldMine: { kGold: 300, kStone: 20 }, kWheatField: { kGold: 50 }, kHouse: { kGold: 200, kWood: 10 } } as Record<string, Record<string, number>>)[t],
  upgradeCost: (t, l) => ({ kFarm: [{ kGold: 100 }, { kGold: 200 }, { kGold: 400, kWood: 30 }], kWheatField: [{ kGold: 10 }, { kGold: 20 }, { kGold: 40 }] } as Record<string, Record<string, number>[]>)[t]?.[l],
};
const row = (p: Partial<BuyRow>): BuyRow => ({ key: 'x', kind: 'upgrade', type: null, name: 'X', cost: {}, ...p });
const mv = (id: number, to: [number, number, number]): Move => ({ id, type: 'kWheatField', name: 'Wheat Field', from: [0, 0, 0], to });

describe('rowItems: each kind', () => {
  it('one upgrade', () => {
    const r = rowItems(row({ key: 'upgrade:12', id: 12, type: 'kClinic', cost: { kGold: 500 } }), ctx);
    expect(r).toEqual({ ok: true, group: false, moves: [], cost: { kGold: 500 }, items: [{ kind: 'upgrade', id: 12, type: 'kClinic', cost: { kGold: 500 } }] });
  });
  it('a group\'s single row: the one it was scored on, cost each', () => {
    const r = rowItems(row({ key: 'upgrades:kWheatField:3', id: 5, ids: [5, 6, 7], count: 3, type: 'kWheatField', cost: { kGold: 20 } }), ctx);
    expect(r).toEqual({ ok: true, group: false, moves: [], cost: { kGold: 20 }, items: [{ kind: 'upgrade', id: 5, type: 'kWheatField', cost: { kGold: 20 } }] });
  });
  it('upgrade all: every id at the game\'s price, summing to the row\'s total', () => {
    const r = rowItems(row({ key: 'upgrade-all:kWheatField:2', id: 5, ids: [5, 6], count: 2, type: 'kWheatField', cost: { kGold: 40 } }), ctx);
    expect(r.ok && r.group).toBe(true);
    expect(r.ok && r.items).toEqual([{ kind: 'upgrade', id: 5, type: 'kWheatField', cost: { kGold: 20 } }, { kind: 'upgrade', id: 6, type: 'kWheatField', cost: { kGold: 20 } }]);
    // a total that is not the sum of the game's prices: nothing is bought
    expect(rowItems(row({ key: 'upgrade-all:kWheatField:2', id: 5, ids: [5, 6], count: 2, type: 'kWheatField', cost: { kGold: 20 } }), ctx).ok).toBe(false);
  });
  it('upgrade-these: each at its own level, summing to the row', () => {
    const r = rowItems(row({ key: 'upgrade-these:5+6', type: 'kWheatField', upgraded: [5, 6], cost: { kGold: 40 } }), ctx);
    expect(r.ok && r.items).toEqual([{ kind: 'upgrade', id: 5, type: 'kWheatField', cost: { kGold: 20 } }, { kind: 'upgrade', id: 6, type: 'kWheatField', cost: { kGold: 20 } }]);
    expect(rowItems(row({ key: 'upgrade-these:5+6', type: 'kWheatField', upgraded: [5, 6], cost: { kGold: 99 } }), ctx).ok).toBe(false);
  });
  it('a build with its moves', () => {
    const r = rowItems(row({ key: 'build:kGoldMine', kind: 'build', type: 'kGoldMine', place: [4, 7, 1], cost: { kGold: 300, kStone: 20 }, moves: [mv(9, [1, 2, 0])], dismantled: null }), ctx);
    // its moves first, as move items (tools/save_buy.py row_items)
    expect(r).toMatchObject({ ok: true, items: [{ kind: 'move', id: 9, to: [1, 2, 0] }, { kind: 'build', type: 'kGoldMine', place: [4, 7, 1], cost: { kGold: 300, kStone: 20 } }] });
  });
  it('bare land', () => {
    expect(rowItems(row({ key: 'land:2,1', kind: 'land', chunk: [2, 1], cost: { kGold: 400 } }), ctx))
      .toMatchObject({ ok: true, items: [{ kind: 'land', chunk: [2, 1], cost: { kGold: 400 } }] });
  });
  it('land with a building on it: the plot, then the building', () => {
    const r = rowItems(row({ key: 'build:kGoldMine:land2,1', kind: 'land', type: 'kGoldMine', chunk: [2, 1], place: [17, 7, 0], cost: { kGold: 700, kStone: 20 } }), ctx);
    expect(r.ok && r.items).toEqual([{ kind: 'land', chunk: [2, 1], cost: { kGold: 400 } }, { kind: 'build', type: 'kGoldMine', place: [17, 7, 0], cost: { kGold: 300, kStone: 20 } }]);
  });
  it('a filled plot: the plot, then each building in order', () => {
    const fill: NonNullable<BuyRow['fill']> = [
      { type: 'kGoldMine', name: 'Gold Mine', at: [17, 7, 0], gain_h: 5, cost: { kGold: 700, kStone: 20 } },
      { type: 'kWheatField', name: 'Wheat Field', at: [19, 8, 0], gain_h: 1, cost: { kGold: 50 } },
    ];
    const r = rowItems(row({ key: 'landfill:2,1', kind: 'land', type: 'kGoldMine', chunk: [2, 1], place: [17, 7, 0], fill, cost: { kGold: 750, kStone: 20 } }), ctx);
    expect(r.ok && r.items).toEqual([{ kind: 'land', chunk: [2, 1], cost: { kGold: 400 } },
      { kind: 'build', type: 'kGoldMine', place: [17, 7, 0], cost: { kGold: 300, kStone: 20 } }, { kind: 'build', type: 'kWheatField', place: [19, 8, 0], cost: { kGold: 50 } }]);
  });
  it('a bundle with new tiles: the harvester first, then its tiles', () => {
    const r = rowItems(row({ key: 'bundle:40:2', kind: 'bundle', type: 'kFarm', id: 40, level: 4, tiles_added: 2, tile_type: 'kWheatField',
      places: [[90, 3, 4, 0], [91, 5, 4, 0]], moves: [mv(9, [1, 1, 0])], cost: { kGold: 500, kWood: 30 } }), ctx);
    expect(r.ok && r.items).toEqual([{ kind: 'upgrade', id: 40, type: 'kFarm', cost: { kGold: 400, kWood: 30 } }, { kind: 'move', id: 9, to: [1, 1, 0] },
      { kind: 'build', type: 'kWheatField', place: [3, 4, 0], cost: { kGold: 50 } }, { kind: 'build', type: 'kWheatField', place: [5, 4, 0], cost: { kGold: 50 } }]);
    expect(r.ok && r.moves).toHaveLength(1);
  });
  it('a bundle of its tiles in range upgraded', () => {
    const r = rowItems(row({ key: 'bundle:40:0', kind: 'bundle', type: 'kFarm', id: 40, level: 4, tiles_added: 0, upgraded: [5, 7], cost: { kGold: 460, kWood: 30 } }), ctx);
    expect(r.ok && r.items.map((i) => [i.kind, i.kind === 'upgrade' ? i.id : 0, i.cost?.kGold])).toEqual([['upgrade', 40, 400], ['upgrade', 5, 20], ['upgrade', 7, 40]]);
  });
  it('prices that do not add up are not bought', () => {
    expect(rowItems(row({ key: 'bundle:40:0', kind: 'bundle', type: 'kFarm', id: 40, level: 4, tiles_added: 0, upgraded: [5], cost: { kGold: 999 } }), ctx).ok).toBe(false);
  });
  it('a replacement: take the tile down, then the new tiles at their level', () => {
    const r = rowItems(row({ key: 'replace:kBoulder:2:kWheatField:3', kind: 'replace', type: 'kWheatField', id: 12, from_type: 'kBoulder', dismantles: [12], level: 3,
      places: [[90, 3, 4, 0], [91, 4, 4, 0]], refund: { kGold: 380, kWood: 12 }, cost: { kGold: -220, kWood: -12 } }), ctx);
    // a Wheat Field to level 3: 50 + 10 + 20 = 80 gold each; two of them less the refund
    expect(r.ok && r.items).toEqual([{ kind: 'dismantle', id: 12, type: 'kBoulder', cost: { kGold: -380, kWood: -12 } },
      { kind: 'build', type: 'kWheatField', place: [3, 4, 0], to_level: 3, cost: { kGold: 80 } }, { kind: 'build', type: 'kWheatField', place: [4, 4, 0], to_level: 3, cost: { kGold: 80 } }]);
    expect(r.ok && r.cost).toEqual({ kGold: -220, kWood: -12 });
    // several tiles taken down: no price per item (the helper prices them); the row's net price stays
    const m = rowItems(row({ key: 'replace:kBoulder:2:none:1', kind: 'replace', type: null, id: 12, dismantles: [12, 13], refund: { kGold: 500 }, cost: { kGold: -500 } }), ctx);
    expect(m.ok && m.items).toEqual([{ kind: 'dismantle', id: 12, type: 'kBoulder' }, { kind: 'dismantle', id: 13, type: 'kBoulder' }]);
    expect(rowBuy(row({ key: 'replace:kBoulder:2:none:1', kind: 'replace', type: null, id: 12, dismantles: [12, 13], refund: { kGold: 500 }, cost: { kGold: -500 } }), {}, ctx).why).toBeNull();
  });
  it('replacements switched off: the button says so, Buy all passes over them and counts them', () => {
    buyFlags.replace = false;
    try {
      const rep = row({ key: 'replace:kBoulder:2:none:1', kind: 'replace', id: 12, dismantles: [12], label: 'Dismantle Boulder', cost: { kGold: -5 }, afford_now: true });
      expect(rowBuy(rep, {}, ctx).why).toMatch(/replaces tiles/);
      const a = row({ key: 'upgrade:1', id: 1, type: 'kClinic', label: 'Upgrade #1', cost: { kGold: 10 }, afford_now: true });
      const r = buyAll({ rows: [rep, a], order: [], stock: { kGold: 50 } } as never, [rep, a], ctx);
      expect(r.skipped).toBe(1);
      expect(r.steps.map((s) => s.key)).toEqual(['upgrade:1']);
    } finally { buyFlags.replace = true; }
  });
  it('take-downs and net prices in plain words', () => {
    expect(dismantleText({ kind: 'dismantle', id: 12, type: 'kBoulder' }, [3, 4], { kGold: -380, kWood: -12 })).toBe('takes down Boulder #12 at 3,4: refund 380 gold, 12 wood');
    expect(netText({ kGold: 200, kWood: -30 })).toBe('200 gold, less a refund of 30 wood');
    expect(netText({ kGold: -380 })).toBe('a refund of 380 gold');
    expect(netText({ kGold: 1240, kWood: 18 })).toBe('1,240 gold, 18 wood');
  });
  it('not bought here: dismantling other buildings, levels, rough rows', () => {
    const why = (p: Partial<BuyRow>) => { const r = rowItems(row(p), ctx); return r.ok ? null : r.why; };
    expect(why({ key: 'build:kGoldMine:dismantle', kind: 'build', type: 'kGoldMine', place: [1, 1, 0] })).toMatch(/dismantles tiles/);
    expect(why({ key: 'build:kGoldMine', kind: 'build', type: 'kGoldMine', place: [1, 1, 0], dismantled: { id: 3, type: 'kTrophy' } })).toMatch(/dismantles tiles/);
    expect(why({ key: 'level:3', kind: 'level' })).toMatch(/earned in runs/);
    expect(why({ key: 'upgrade:1', id: 1, type: 'kClinic', rough: true })).toMatch(/still being checked/);
  });
});

describe('the row button', () => {
  it('reads Upgrade or Buy', () => {
    expect(rowBuy(row({ key: 'upgrade:1', id: 1, type: 'kClinic', cost: { kGold: 1 } }), { kGold: 5 }, ctx).label).toBe('Upgrade');
    expect(rowBuy(row({ key: 'land:1,1', kind: 'land', chunk: [1, 1], cost: { kGold: 1 } }), { kGold: 5 }, ctx).label).toBe('Buy');
  });
  it('says what is missing when the stock does not pay', () => {
    const b = rowBuy(row({ key: 'build:kGoldMine', kind: 'build', type: 'kGoldMine', place: [1, 1, 0], cost: { kGold: 300, kStone: 20 } }), { kGold: 180, kStone: 0 }, ctx);
    expect(b.why).toBe('needs 120 gold, 20 stone');
    expect(b.items).toEqual([]);
  });
  it('upgrade all buys as many as the stock pays: k of n', () => {
    const r = row({ key: 'upgrade-all:kWheatField:2', id: 5, ids: [5, 6], count: 2, type: 'kWheatField', cost: { kGold: 40 } });
    expect(rowBuy(r, { kGold: 45 }, ctx)).toMatchObject({ label: 'Upgrade', why: null, of: { k: 2, n: 2 }, cost: { kGold: 40 } });
    const b = rowBuy(r, { kGold: 25 }, ctx);
    expect(b).toMatchObject({ why: null, of: { k: 1, n: 2 }, cost: { kGold: 20 } });
    expect(b.items.map((i) => i.kind === 'upgrade' && i.id)).toEqual([5]);
    expect(rowBuy(r, { kGold: 5 }, ctx)).toMatchObject({ why: 'needs 15 gold', of: { k: 0, n: 2 } });
  });
  it('upgrade all with the re-layout\'s moves: only its upgrades are counted, the moves go with at least one', () => {
    const r = row({ key: 'upgrade-all:kWheatField:2', id: 5, ids: [5, 6], count: 2, type: 'kWheatField', cost: { kGold: 40 }, moves: [mv(9, [1, 2, 0])] });
    expect(rowBuy(r, { kGold: 0 }, ctx)).toMatchObject({ why: 'needs 20 gold', items: [], of: { k: 0, n: 2 } });
    const b = rowBuy(r, { kGold: 25 }, ctx);
    expect(b).toMatchObject({ why: null, of: { k: 1, n: 2 }, cost: { kGold: 20 } });
    expect(b.items.map((i) => `${i.kind} ${'id' in i ? i.id : ''}`)).toEqual(['move 9', 'upgrade 5']);
  });
  it('a group\'s single row buys one', () => {
    const r = row({ key: 'upgrades:kWheatField:3', id: 5, ids: [5, 6, 7], type: 'kWheatField', cost: { kGold: 20 } });
    expect(rowBuy(r, { kGold: 45 }, ctx)).toMatchObject({ why: null, of: null, items: [{ kind: 'upgrade', id: 5 }] });
  });
});

describe('Sell all stone', () => {
  it('the whole stock in one sale, or why not', () => {
    expect(sellAll('kStone', { kStone: 7009.6 }, true)).toEqual({ ok: true, qty: 7009, item: { kind: 'sell', res: 'kStone', qty: 7009 } });
    expect(sellAll('kStone', { kStone: 0 }, true)).toEqual({ ok: false, why: 'no stone to sell' });
    expect(sellAll('kStone', { kStone: 50 }, false)).toEqual({ ok: false, why: 'no Market in your town' });
    // the Market box's keep (what the plan still needs) is never sold: 17,850 stone, 6,959 kept -> 10,891 (his 13:54 save)
    expect(sellAll('kStone', { kStone: 17850 }, true, 6959)).toEqual({ ok: true, qty: 10891, item: { kind: 'sell', res: 'kStone', qty: 10891 } });
    expect(sellAll('kStone', { kStone: 5000 }, true, 6959)).toEqual({ ok: false, why: 'your full plan needs all your stone' });
  });
  it('in the sheet\'s words', () => {
    expect(itemText({ kind: 'sell', res: 'kStone', qty: 7009 })).toBe('Sell 7,009 stone at the Market');
    expect(buyHeading([{ kind: 'sell', res: 'kStone', qty: 7009 }])).toBe('Sell this');
  });
});

describe('Buy N of one tile kind', () => {
  const st = (n: number, gain: number, ok = true) => ({ n, cost: { kGold: 50 * n }, gain_h: gain, payback_h: gain > 0 ? (50 * n) / gain : null, afford_now: ok, afford_harvests: ok ? 0 : 3 });
  const stack = row({ key: 'stack:kWheatField', kind: 'stack', type: 'kWheatField', name: 'Wheat Field', label: 'Buy 2 Wheat Fields (up to 3 fit)', count: 2,
    cost: { kGold: 100 }, gain_h: 9, payback_h: 100 / 9, afford_now: true, places: [[5000, 1, 1, 0], [5001, 3, 1, 0], [5002, 5, 1, 0]],
    series: [st(1, 5), st(2, 9), st(3, 10, false)] });
  it('the row at the N picked: that N\'s cost, gain, payback, affordability, label and spots', () => {
    expect(stackNs(stack)).toEqual([1, 2, 3]);
    // its own N: the row with only its first N spots (what the steps and the map read)
    expect(stackAt(stack, undefined)).toEqual({ ...stack, places: stack.places!.slice(0, 2) });
    expect(stackAt(stack, 2)).toEqual({ ...stack, places: stack.places!.slice(0, 2) });
    const r3 = stackAt(stack, 3);
    expect(r3).toMatchObject({ count: 3, cost: { kGold: 150 }, gain_h: 10, payback_h: 15, afford_now: false, afford_harvests: 3, label: 'Buy 3 Wheat Fields (up to 3 fit)' });
    expect(r3.places).toHaveLength(3);
    // another N: not the row's own N's per-resource changes or why
    expect(stackAt({ ...stack, rates_delta: { kWheat: 9 }, why: '+9 wheat/h' }, 3)).toMatchObject({ rates_delta: undefined, why: expect.stringContaining('3 new Wheat Fields') });
    expect(stackAt(stack, 1).places).toEqual([[5000, 1, 1, 0]]);
    expect(stackAt(stack, 1).label).toBe('Buy 1 Wheat Field (up to 3 fit)');
    // an N it was not scored at: its own N
    expect(stackAt(stack, 7)).toEqual(stackAt(stack, undefined));
    // never bought by itself either (Buy by itself): the top of the other rows
    const up = row({ key: 'upgrade:12', id: 12, type: 'kClinic', name: 'Clinic', cost: { kGold: 50 }, gain_h: 2, payback_h: 25 });
    expect(autoPick([{ ...stack, gain_h: 9, payback_h: 11 }, up], { kGold: 1000 }, ctx)).toMatchObject({ ok: true, row: { key: 'upgrade:12' } });
    expect(autoPick([stack], { kGold: 1000 }, ctx)).toEqual({ ok: false, why: 'nothing to buy' });
    // never in Buy all (no order: the ranked rows you can afford): its N is the player's
    expect(buyAll({ rows: [stack], order: [], stock: { kGold: 1000 } }, [stack], ctx).items).toEqual([]);
  });
  it('buys N new tiles at the first N spots, each at the game\'s build price, all or nothing', () => {
    expect(rowItems(stackAt(stack, 3), ctx)).toMatchObject({ ok: true, group: false, cost: { kGold: 150 },
      items: [{ kind: 'build', type: 'kWheatField', place: [1, 1, 0], cost: { kGold: 50 } }, { kind: 'build', place: [3, 1, 0] }, { kind: 'build', place: [5, 1, 0] }] });
    expect(rowBuy(stackAt(stack, 3), { kGold: 120 }, ctx)).toMatchObject({ why: 'needs 30 gold', items: [] });
    expect(rowBuy(stackAt(stack, undefined), { kGold: 120 }, ctx)).toMatchObject({ why: null, label: 'Buy', items: [{ place: [1, 1, 0] }, { place: [3, 1, 0] }] });
    // a price that is not N builds: nothing
    expect(rowItems({ ...stack, cost: { kGold: 99 } }, ctx).ok).toBe(false);
  });
});

describe('Replace all of a kind', () => {
  const rall = row({ key: 'replace-all:kBoulder:1:kGraniteSlab:3', kind: 'replace', type: 'kGraniteSlab', from_type: 'kBoulder', level: 3, label: 'Replace all 2 Boulders with 2 Granite Slabs at level 3',
    dismantles: [12, 13], places: [[5000, 3, 4, 0], [5001, 6, 4, 0]], refund: { kGold: 160 }, cost: { kGold: 2000 } });
  it('takes every tile of the kind down, then builds the new ones on their cells at the row\'s level', () => {
    const r = rowItems(rall, ctx);
    expect(r.ok && r.items.map((i) => (i.kind === 'build' ? `build ${i.place[0]},${i.place[1]} lvl ${i.to_level}` : `${i.kind} ${'id' in i ? i.id : ''}`)))
      .toEqual(['dismantle 12', 'dismantle 13', 'build 3,4 lvl 3', 'build 6,4 lvl 3']);
  });
  it('a row the engine left out is never bought (no blueprint: it would only take the tiles down)', () => {
    expect(rowItems({ ...rall, places: [], skip: 'you have no Granite Slab blueprint yet' }, ctx)).toEqual({ ok: false, why: 'you have no Granite Slab blueprint yet' });
  });
});

describe('missing text', () => {
  it('in the page\'s resource order, whole units, crystals named', () => {
    expect(missingText({ kStone: 30, kWood: 120 }, { kStone: 0, kWood: 0 })).toBe('needs 120 wood, 30 stone');
    expect(missingText({ kGold: 10.5 }, { kGold: 10.9 })).toBe('needs 1 gold');
    expect(missingText({ kGem: 2 }, {})).toBe('needs 2 crystals');
    expect(missingText({ kGold: 10 }, { kGold: 10 })).toBeNull();
  });
});

describe('moves as items', () => {
  it('a replacement: take-downs, then its moves, then the new tiles; land: the plot, its moves, then each building', () => {
    const r = rowItems(row({ key: 'replace:kBoulder:1:kWheatField:1', kind: 'replace', type: 'kWheatField', id: 12, dismantles: [12], places: [[90, 3, 4, 0]],
      moves: [mv(5, [3, 4, 0])], cost: {} }), ctx);
    expect(r.ok && r.items.map((i) => i.kind)).toEqual(['dismantle', 'move', 'build']);
    expect(r.ok && r.items[2]).toMatchObject({ to_level: 1, place: [3, 4, 0] });
    const fill: NonNullable<BuyRow['fill']> = [{ type: 'kWheatField', name: 'Wheat Field', at: [19, 8, 0], gain_h: 1, cost: { kGold: 450 } }];
    const l = rowItems(row({ key: 'landfill:2,1', kind: 'land', type: 'kWheatField', chunk: [2, 1], fill, moves: [mv(7, [1, 1, 0])], cost: { kGold: 450 } }), ctx);
    expect(l.ok && l.items.map((i) => i.kind)).toEqual(['land', 'move', 'build']);
  });
  it('the re-laid town Buy next measured on goes first, once per batch (behind its switch)', () => {
    const out = { relayout: { used: true, moves: [mv(1, [0, 0, 0]), mv(2, [5, 5, 1])] } } as never;
    expect(relaidMoves(out)).toHaveLength(2);
    expect(relaidMoves({ relayout: { used: false, moves: [mv(1, [0, 0, 0])] } } as never)).toEqual([]);
    expect(requestOf([{ kind: 'land', chunk: [1, 1] }], relaidMoves(out)).buys.map((i) => i.kind)).toEqual(['move', 'move', 'land']);
    expect(requestOf([], [])).toEqual({ buys: [] });
    buyFlags.relayout = false;
    try { expect(relaidMoves(out)).toEqual([]); } finally { buyFlags.relayout = true; }
  });
});

describe('Buy all', () => {
  const up = (id: number, g: number) => row({ key: `upgrade:${id}`, id, type: 'kClinic', label: `Upgrade #${id}`, cost: { kGold: g }, afford_now: true });
  const step = (n: number, r: BuyRow, p: Partial<BuyStep> = {}): BuyStep => ({
    step: n, key: r.key, label: r.label ?? r.key, cost: r.cost, gain_h: 1, payback_h: 1, wait_h: 0, harvests: 0, at_h: 0, why: '', stock_after: {}, value_after: 0,
    place: null, places: null, moves: null, staff: null, chunk: null, also: [], ...p });
  const out = (rows: BuyRow[], order: BuyStep[], stock: Record<string, number>) => ({ rows, order, stock } as Pick<BuyNextOut, 'order' | 'rows' | 'stock'>);

  it('a repeated replacement takes down each step\'s own tiles (the order\'s dismantles), never the row\'s twice', () => {
    const rep = row({ key: 'replace:kBoulder:3:none:1', kind: 'replace', id: 59, dismantles: [59], label: 'Take down a Boulder', cost: { kGold: -5 }, afford_now: true });
    const ok = buyAll(out([rep], [step(1, rep, { dismantles: [59] }), step(2, rep, { dismantles: [60] })], { kGold: 0 }), [rep], ctx);
    expect(ok.items.filter((i) => i.kind === 'dismantle').map((i) => i.kind === 'dismantle' && i.id)).toEqual([59, 60]);
    expect(ok.stop).toBeNull();
    // an older engine's order (no dismantles on its steps): the second step would take 59 down again, so Buy all stops
    const old = buyAll(out([rep], [step(1, rep), step(2, rep)], { kGold: 0 }), [rep], ctx);
    expect(old.items.filter((i) => i.kind === 'dismantle').map((i) => i.kind === 'dismantle' && i.id)).toEqual([59]);
    expect(old.stop?.why).toMatch(/already taken down/);
  });

  it('a filled plot after another plot uses the step\'s re-scored fill and price, not the row\'s', () => {
    const fill0: NonNullable<BuyRow['fill']> = [{ type: 'kGoldMine', name: 'Gold Mine', at: [17, 7, 0], gain_h: 5, cost: { kGold: 700, kStone: 20 } }];
    const fill1: NonNullable<BuyRow['fill']> = [{ type: 'kGoldMine', name: 'Gold Mine', at: [18, 8, 0], gain_h: 5, cost: { kGold: 800, kStone: 20 } }];
    const plot = row({ key: 'land:3,1', kind: 'land', chunk: [3, 1], cost: { kGold: 400 }, afford_now: true });
    const lf = row({ key: 'landfill:2,1', kind: 'land', type: 'kGoldMine', chunk: [2, 1], place: [17, 7, 0], fill: fill0, cost: { kGold: 700, kStone: 20 }, afford_now: true });
    const r = buyAll(out([plot, lf], [step(1, plot), step(2, lf, { fill: fill1, cost: { kGold: 800, kStone: 20 } })], { kGold: 5000, kStone: 100 }), [plot, lf], ctx);
    expect(r.stop).toBeNull();
    expect(r.items.filter((i) => i.kind === 'build')).toEqual([{ kind: 'build', type: 'kGoldMine', place: [18, 8, 0], cost: { kGold: 300, kStone: 20 } }]);
  });

  it('a step with the re-scored row buys its targets, not the ranked row\'s (a bundle\'s upgraded tiles)', () => {
    const b = row({ key: 'bundle:40:0', kind: 'bundle', type: 'kFarm', id: 40, level: 4, tiles_added: 0, upgraded: [5, 7], cost: { kGold: 460, kWood: 30 }, afford_now: true });
    const r = buyAll(out([b], [step(1, b, { row: { ...b, upgraded: [5, 6], cost: { kGold: 440, kWood: 30 } }, cost: { kGold: 440, kWood: 30 } })], { kGold: 5000, kWood: 100 }), [b], ctx);
    expect(r.stop).toBeNull();
    expect(r.items.filter((i) => i.kind === 'upgrade').map((i) => i.id)).toEqual([40, 5, 6]);
  });

  it('a group upgrade after a replacement skips the tile that replacement took down', () => {
    const rep = row({ key: 'replace:kWheatField:1:kBoulder:1', kind: 'replace', id: 5, dismantles: [5], label: 'Replace', cost: { kGold: 10 }, afford_now: true });
    const grp = row({ key: 'upgrade-all:kWheatField:2', kind: 'upgrade', type: 'kWheatField', ids: [5, 6], label: 'Upgrade all 2 Wheat Fields level 2 -> 3', cost: { kGold: 40 }, afford_now: true });
    const r = buyAll(out([rep, grp], [step(1, rep), step(2, grp)], { kGold: 1000 }), [rep, grp], ctx);
    const ups = r.items.filter((i) => i.kind === 'upgrade').map((i) => i.id);
    expect(r.items.some((i) => i.kind === 'dismantle' && i.id === 5)).toBe(true);
    expect(ups).toEqual([6]);
  });

  it('stops before a step that moves a building an earlier step adds (the engine\'s simulated id)', () => {
    const a = up(1, 10);
    const b = row({ key: 'build:kFarm', kind: 'build', type: 'kFarm', label: 'Build Farm', place: [3, 3, 0], cost: { kGold: 10 }, afford_now: true });
    const r = buyAll(out([a, b], [step(1, a), step(2, b, { moves: [mv(5000, [9, 9, 0])] })], { kGold: 100 }), [a, b], ctx);
    expect(r.items.map((i) => i.kind)).toEqual(['upgrade']);
    expect(r.stop?.why).toMatch(/earlier step adds/);
  });

  it('takes the steps in order while the stock pays, and stops at the first it does not (never skipping ahead)', () => {
    const a = up(1, 100), b = up(2, 500), c = up(3, 10);
    const r = buyAll(out([a, b, c], [step(1, a), step(2, b), step(3, c)], { kGold: 300 }), [a, b, c], ctx);
    expect(r.items.map((i) => i.kind === 'upgrade' && i.id)).toEqual([1]);
    expect(r.cost).toEqual({ kGold: 100 });
    expect(r.stop).toEqual({ label: 'Upgrade #2', why: 'needs 300 gold' });
  });
  it('uses the step\'s own spot and moves, and merges the moves into one plan', () => {
    const g = row({ key: 'build:kGoldMine', kind: 'build', type: 'kGoldMine', label: 'Build Gold Mine', place: [1, 1, 0], cost: { kGold: 300, kStone: 20 }, moves: [] });
    const r = buyAll(out([g], [step(1, g, { place: [8, 9, 2], moves: [mv(4, [2, 2, 0])] })], { kGold: 1000, kStone: 50 }), [g], ctx);
    expect(r.items).toEqual([{ kind: 'move', id: 4, to: [2, 2, 0] }, { kind: 'build', type: 'kGoldMine', place: [8, 9, 2], cost: { kGold: 300, kStone: 20 } }]);
    expect(r.stop).toBeNull();
  });
  it('a group step is one upgrade, the next building each time (the step\'s re-scored row)', () => {
    const grp = row({ key: 'upgrades:kWheatField:3', id: 5, ids: [5, 6, 7], type: 'kWheatField', label: 'Upgrade 3 Wheat Fields', cost: { kGold: 20 } });
    const r = buyAll(out([grp], [step(1, grp, { row: grp }), step(2, grp, { row: { ...grp, id: 6, ids: [6, 7] } })], { kGold: 100 }), [grp], ctx);
    expect(r.items.map((i) => i.kind === 'upgrade' && i.id)).toEqual([5, 6]);
  });
  it('an upgrade all step is every one of them, at their total', () => {
    const all = row({ key: 'upgrade-all:kWheatField:2', id: 5, ids: [5, 6], count: 2, type: 'kWheatField', label: 'Upgrade all 2 Wheat Fields level 2 -> 3', cost: { kGold: 40 } });
    const r = buyAll(out([all], [step(1, all)], { kGold: 100 }), [all], ctx);
    expect(r.items.map((i) => i.kind === 'upgrade' && i.id)).toEqual([5, 6]);
    expect(r.cost).toEqual({ kGold: 40 });
    expect(buyAll(out([all], [step(1, all)], { kGold: 30 }), [all], ctx).stop?.why).toBe('needs 10 gold');
  });
  it('stops at a step it cannot buy here', () => {
    const a = up(1, 10);
    const d = row({ key: 'build:kGoldMine:dismantle', kind: 'build', type: 'kGoldMine', place: [1, 1, 0], label: 'Build Gold Mine, dismantling', cost: { kGold: 1 } });
    const r = buyAll(out([a, d, up(2, 1)], [step(1, a), step(2, d), step(3, up(2, 1))], { kGold: 100 }), [], ctx);
    expect(r.steps).toHaveLength(1);
    expect(r.stop?.why).toMatch(/dismantles tiles/);
  });
  it('without an order: the ranked rows you can afford now, in rank order, with the same running stock', () => {
    const a = up(1, 60), b = { ...up(2, 1), afford_now: false }, c = up(3, 60);
    const r = buyAll(out([a, b, c], [], { kGold: 100 }), [a, b, c], ctx);
    expect(r.items.map((i) => i.kind === 'upgrade' && i.id)).toEqual([1]);
    expect(r.stop).toEqual({ label: 'Upgrade #3', why: 'needs 20 gold' });
  });
  it('the sheet\'s heading', () => {
    expect(buyHeading([{ kind: 'upgrade', id: 1, type: 'kClinic', cost: {} }])).toBe('Upgrade this');
    expect(buyHeading([{ kind: 'land', chunk: [1, 1], cost: {} }, { kind: 'build', type: 'kGoldMine', place: [1, 1, 0], cost: {} }, { kind: 'build', type: 'kGoldMine', place: [1, 1, 0], cost: {} }])).toBe('Buy these 3');
  });
});

describe('the helper calls', () => {
  const ok = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
  const req = { buys: [{ kind: 'move' as const, id: 4, to: [2, 2, 0] as [number, number, number] }, { kind: 'upgrade' as const, id: 12, type: 'kClinic', cost: { kGold: 500 } }] };
  afterEach(() => vi.unstubAllGlobals());

  it('the check and the purchase post the list as it is', async () => {
    const fetch = vi.fn(async (url: string) => (url.endsWith('/check') ? ok({ ok: false, refused: 'the save has 120 gold' }) : ok({ job: '20261204-1200-buy-abc' }, 202)));
    vi.stubGlobal('fetch', fetch);
    const h = realHelper('tok');
    await expect(h.buyCheck!(req)).resolves.toEqual({ ok: false, refused: 'the save has 120 gold' });
    await expect(h.buy!(req)).resolves.toBe('20261204-1200-buy-abc');
    const calls = fetch.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map((c) => c[0])).toEqual(['http://127.0.0.1:8766/api/buy/check', 'http://127.0.0.1:8766/api/buy']);
    for (const [, init] of calls) { expect(init.method).toBe('POST'); expect(JSON.parse(String(init.body))).toEqual(req); }
  });

  it('a press needs a helper that offers buying, else it says why', () => {
    const h = realHelper('tok');
    const st = (buy?: boolean) => ({ version: 't', mode: 'local', game_running: true, save_path: 'x', save_mtime: 0, save_sha1: 's', cloud_synced: null,
      backups: 0, job: null, controls: { new_layout: false, auto_harvest: false, ...(buy === undefined ? {} : { buy }) } }) as HelperStatus;
    expect(buyControl(null, null)).toBe('no-helper');
    expect(buyControl(h, null)).toBe('no-helper');
    expect(buyControl(h, st())).toBe('not-offered');
    expect(buyControl(h, st(false))).toBe('not-offered');
    expect(buyControl(h, st(true))).toBe('ready');
  });

  it('the demo helper checks against the stock and plays a buy job through', async () => {
    const h = mockHelper(() => null);
    setDemoStock({ kGold: 600 });
    const c = await h.buyCheck!(req);
    expect(c).toMatchObject({ ok: true, cost: { kGold: 500 }, stock_before: { kGold: 600 }, stock_after: { kGold: 100 } });
    expect((await h.buyCheck!({ buys: [...req.buys, ...req.buys] })).ok).toBe(false);
    const id = await h.buy!(req);
    expect((await h.job(id)).kind).toBe('buy');
  });
});

describe('costsByItem: the helper checked steps priced per purchase', () => {
  it('sums a tile built to level 3 (a build and two upgrades) into its one purchase', async () => {
    const { costsByItem } = await import('./autobuy');
    const steps: { kind: string; cost: Record<string, number>; item: number }[] = [
      { kind: 'dismantle', cost: { kGold: -480, kWood: -12 }, item: 1 },
      { kind: 'build', cost: { kGold: 100, kWheat: 1 }, item: 3 },
      { kind: 'upgrade', cost: { kGold: 300, kWheat: 3 }, item: 3 },
      { kind: 'upgrade', cost: { kGold: 300, kWheat: 3 }, item: 3 },
    ];
    // purchase 2 is a move: no step of its own
    expect(costsByItem(steps, 3)).toEqual([{ kGold: -480, kWood: -12 }, undefined, { kGold: 700, kWheat: 7 }]);
  });
  it('falls back to one step per purchase when the helper sends no item', async () => {
    const { costsByItem } = await import('./autobuy');
    expect(costsByItem([{ cost: { kGold: 5 } }, { cost: { kWood: 2 } }], 2)).toEqual([{ kGold: 5 }, { kWood: 2 }]);
  });
});

describe('ownedText: an upgrade row\'s owned count and levels', () => {
  it('names how many the town has, how many the row raises, the next level and the highest', async () => {
    const { ownedText } = await import('./autobuy');
    const town = [...Array(20)].map(() => ({ type: 'kDenseWheat' })).concat([{ type: 'kFarm' }]);
    const r = row({ key: 'upgrade-all:kDenseWheat:3', kind: 'upgrade', type: 'kDenseWheat', name: 'Dense Wheat', level: 3, ids: [...Array(17).keys()] });
    // how many the town has said as "owned", never "×20" (5 Dec: read as a stack size)
    expect(ownedText(r, town)).toMatch(/^Dense Wheat · upgrade 17 from level 2 to level 3 of \d+ · 20 owned$/);
    expect(ownedText({ ...r, ids: [...Array(20).keys()] }, town)).toMatch(/^Dense Wheat · upgrade all 20 from level 2 to level 3 of \d+ · 20 owned$/);
    expect(ownedText({ ...r, key: 'upgrades:kDenseWheat:3' }, town)).toMatch(/^Dense Wheat · upgrade one to level 3 of \d+ · 20 owned$/);
    expect(ownedText(row({ kind: 'build', type: 'kFarm' }), town)).toBeNull();
  });
});

describe('nextGives: the next level in a few words', () => {
  it('a resource tile: what each holds and how fast it grows back, against now', async () => {
    const { nextGives } = await import('./upgrades');
    expect(nextGives('kDenseWheat', 1)).toMatch(/^Each holds \d+ instead of \d+ and grows back every [\d.]+ min instead of [\d.]+ min$/);
    expect(nextGives('kDenseWheat', 99)).toBe('');
  });
});

describe('autoPick: what Buy by itself buys', () => {
  const up = (p: Partial<BuyRow>) => row({ key: 'upgrade:12', id: 12, type: 'kClinic', name: 'Clinic', label: 'Upgrade the Clinic', cost: { kGold: 500 }, gain_h: 20, payback_h: 25, ...p });
  it('the top row when it pays back and the stock pays for it', () => {
    const p = autoPick([up({}), up({ key: 'upgrade:13', id: 13 })], { kGold: 600 }, ctx);
    expect(p.ok && p.row.key).toBe('upgrade:12');
    expect(p.ok && p.buy.items).toEqual([{ kind: 'upgrade', id: 12, type: 'kClinic', cost: { kGold: 500 } }]);
  });
  it('never a lower row: the top one short of resources buys nothing', () => {
    const p = autoPick([up({ cost: { kGold: 900 } }), up({ key: 'upgrade:13', id: 13, cost: { kGold: 10 } })], { kGold: 600 }, ctx);
    expect(p.ok).toBe(false);
    expect(!p.ok && p.why).toContain('Upgrade the Clinic');
  });
  it('nothing that does not pay back, is rough, or has a skip note', () => {
    expect(autoPick([up({ gain_h: 0, payback_h: null })], { kGold: 600 }, ctx).ok).toBe(false);
    expect(autoPick([up({ gain_h: -3 })], { kGold: 600 }, ctx).ok).toBe(false);
    expect(autoPick([up({ rough: true })], { kGold: 600 }, ctx).ok).toBe(false);
    expect(autoPick([up({ skip: 'upgrading the same tile brings more' })], { kGold: 600 }, ctx).ok).toBe(false);
    expect(autoPick([], { kGold: 600 }, ctx)).toEqual({ ok: false, why: 'nothing to buy' });
  });
  it('a group only when the stock pays for all of it', () => {
    const g = (stock: number) => autoPick([row({ key: 'upgrade-all:kWheatField:2', id: 5, ids: [5, 6], count: 2, type: 'kWheatField', name: 'Wheat Field', cost: { kGold: 40 }, gain_h: 5, payback_h: 12 })], { kGold: stock }, ctx);
    expect(g(40).ok).toBe(true);
    const part = g(25);
    expect(part.ok).toBe(false);
    expect(!part.ok && part.why).toContain('1 of the 2');
  });
});
