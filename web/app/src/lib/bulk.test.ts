// "Bulk upgrades" (lib/bulk): which rows are bulk, their short titles, each once in a fixed order.
import { describe, expect, it } from 'vitest';
import type { BuyRow } from '../engine';
import { bulkRows, bulkTitle, isBulk } from './bulk';

describe('Bulk upgrades', () => {
  it('short titles, as the maintainer named them (5 Dec)', () => {
    expect(bulkTitle('Replace all 25 Forests with 100 Grand Trees at level 3')).toBe('All 25 Forests → Grand Trees (lvl 3)');
    expect(bulkTitle('Replace all 25 Forests with 100 Grand Trees')).toBe('All 25 Forests → Grand Trees');
    expect(bulkTitle('Replace all 41 Boulders with 41 Granite Slabs')).toBe('All 41 Boulders → Granite Slabs');
    expect(bulkTitle('Replace all 30 Wheat Fields with 30 Dense Wheats')).toBe('All 30 Wheat Fields → Dense Wheat');
    expect(bulkTitle('Replace all 4 Forests with Grand Trees')).toBe('All 4 Forests → Grand Trees');
    expect(bulkTitle('Upgrade all 127 Granite Slabs level 1 -> 2')).toBe('All 127 Granite Slabs → level 2');
    expect(bulkTitle('Buy 12 Grand Trees (up to 82 fit)')).toBe('Buy 12 Grand Trees');
    expect(bulkTitle('Buy 1 Grand Tree (up to 82 fit)')).toBe('Buy 1 Grand Tree');
    expect(bulkTitle('Build Gold Mine')).toBe('Build Gold Mine');
  });
  it('which rows are bulk', () => {
    expect(isBulk({ key: 'replace-all:kForest:kGrandTree', kind: 'replace' })).toBe(true);
    expect(isBulk({ key: 'upgrade-all:kGraniteSlab:1', kind: 'upgrade' })).toBe(true);
    expect(isBulk({ key: 'stack:kGrandTree', kind: 'stack' })).toBe(true);
    expect(isBulk({ key: 'upgrade:12', kind: 'upgrade' })).toBe(false);
    expect(isBulk({ key: 'replace:kForest:3:kGrandTree:1', kind: 'replace' })).toBe(false);
  });
  it('each once, Replace all, then Upgrade all, then Buy N', () => {
    const r = (key: string, kind: BuyRow['kind'] = 'replace') => ({ key, kind });
    const got = bulkRows([r('stack:kGrandTree', 'stack'), r('upgrade:3', 'upgrade'), r('upgrade-all:kGraniteSlab:1', 'upgrade'),
      r('replace-all:kForest:kGrandTree'), r('replace-all:kBoulder:kGraniteSlab'), r('replace-all:kForest:kGrandTree')]);
    expect(got.map((x) => x.key)).toEqual(['replace-all:kForest:kGrandTree', 'replace-all:kBoulder:kGraniteSlab', 'upgrade-all:kGraniteSlab:1', 'stack:kGrandTree']);
  });
});
