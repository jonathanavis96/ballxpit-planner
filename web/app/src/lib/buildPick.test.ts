import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import type { Town } from '../engine/types';
import { AD } from './appdata';
import { FALLBACK_TOP, filterPick, pickOrder } from './buildPick';

const town = JSON.parse(readFileSync(new URL('../../../../data/fixtures/save-2dec-1531.json', import.meta.url), 'utf8')) as Town;
const plannable = Object.entries(AD.buildings).filter(([, d]) => d.inGame).map(([type, d]) => ({ type, name: d.name }));

describe('building picker order', () => {
  it('puts buildings the town can build first, with a reason, then the rest A to Z', () => {
    const [top, rest] = pickOrder(town, plannable);
    expect(top.length).toBeGreaterThan(0);
    expect(top.length).toBeLessThanOrEqual(10);
    const owned = new Set(town.blueprints.filter((b) => b.has).map((b) => b.type));
    for (const p of top) {
      expect(owned.has(p.type) || AD.buildings[p.type].starter).toBe(true);
      expect(p.why).toBeTruthy();
    }
    expect(rest.map((p) => p.name)).toEqual([...rest.map((p) => p.name)].sort((a, b) => a.localeCompare(b)));
    expect(new Set([...top, ...rest].map((p) => p.type)).size).toBe(plannable.length);
  });
  it('falls back to a fixed list without blueprints, and filters by every typed word', () => {
    const [top] = pickOrder({ ...town, blueprints: [] }, plannable);
    expect(top.map((p) => p.type)).toEqual(FALLBACK_TOP.filter((t) => plannable.some((p) => p.type === t)));
    expect(filterPick(plannable, 'gold mi').map((p) => p.type)).toEqual(['kGoldMine']);
  });
});
