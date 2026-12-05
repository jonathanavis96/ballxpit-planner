// The buy sheet: the title(s) in short form at the top, the numbered steps, then the cost and Yes, buy all N / Not now at
// its foot (a shopping-cart panel on the right, the maintainer 5 Dec; it was the top of a sheet over the list, 4 Dec); no backup
// sentence, no long "Checked on your save" line.
import { describe, expect, it } from 'vitest';
import { h } from 'preact';
import { renderToString } from 'preact-render-to-string';
import { BuySheet, type BuyAsk } from './BuyHelper';
import { mockHelper } from '../helper/client';
import type { BasketEntry } from '../lib/basket';

const e = (key: string, title: string, p: Partial<BasketEntry>): BasketEntry => ({ key, title, items: [], moves: [], cost: {}, note: null, ...p });
const swap = e('swap', "Swap 1/9 Forests (lvl 3) in Lumberyard's reach for 4 Grand Trees (lvl 1)", {
  items: [{ kind: 'dismantle', id: 6, type: 'kForest', cost: { kGold: -350, kWheat: -12 } },
    ...[0, 1, 2, 3].map((k) => ({ kind: 'build' as const, type: 'kGrandTree', place: [7 + (k % 2), 26 + (k >> 1), 0] as [number, number, number], cost: { kGold: 150, kWood: 1 } }))],
  cost: { kGold: 250, kWood: 4, kWheat: -12 },
});
const up = e('up', 'Upgrade the Farm to level 3', { items: [{ kind: 'upgrade', id: 40, type: 'kFarm', cost: { kGold: 100 } }], cost: { kGold: 100 } });
const sheet = (entries: BasketEntry[], clash: string | null = null) => {
  const ask: BuyAsk = { entries, relaid: [], at: () => undefined };
  return renderToString(h(BuySheet, { h: mockHelper(() => null), control: 'ready', ask, clash, onRemove: () => {}, onStarted: () => {}, onClose: () => {} }));
};

describe('the buy sheet', () => {
  it('one row: its short title, the steps, then the cost box, Yes, buy all N and Not now at the foot', () => {
    const s = sheet([swap]);
    expect(s).toContain("Swap 1/9 Forests (lvl 3) in Lumberyard's reach for 4 Grand Trees (lvl 1)");
    expect(s).toMatch(/Costs <b>250 gold, 4 wood, less a refund of 12 wheat<\/b>/);
    expect(s).toContain('Yes, buy all 5');
    expect(s).toContain('Not now');
    expect(s.indexOf('buy-sheet-list')).toBeLessThan(s.indexOf('buy-sheet-foot'));
    expect(s.indexOf('buy-sheet-foot')).toBeLessThan(s.indexOf('Yes, buy all 5'));
    expect(s).toContain('Take down Forest #6: refund 350 gold, 12 wheat');
    expect(s).not.toContain('backs up your save');
    expect(s).not.toContain('Checked on your save');
  });
  it('several rows: one line each with a way to take it out, and the steps of all of them in one count', () => {
    const s = sheet([swap, up]);
    expect(s).toContain('Upgrade the Farm to level 3');
    expect((s.match(/class="icon-btn buy-sheet-rm"/g) ?? []).length).toBe(2);
    expect(s).toContain('Yes, buy all 6');
  });
  it('a clash says why in a plain line and nothing can be bought', () => {
    const s = sheet([swap, up], '“A” and “B” both upgrade the Farm: buy one, then run Buy next again.');
    expect(s).toContain('both upgrade the Farm');
    expect(s).toMatch(/<button[^>]*disabled[^>]*>Yes, buy all 6/);
  });
});
