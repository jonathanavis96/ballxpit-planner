// 4 Dec: on a big, full town with many moves the order search ran for minutes with no limit (and on the page: it froze).
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { mapInfo } from '../engine/core';
import { loadTest } from '../engine/test-engine';
import type { Layout } from '../engine';
import { overlapOrder, sequence } from './sequence';

const S = await loadTest(new Uint8Array(readFileSync(new URL('../engine/fixtures/town.yankai', import.meta.url))));
const map = mapInfo(S);

/** Every building trades places with another of its own size, in one long cycle a size: nothing can go first. */
function shuffled(): Layout {
  const out: Layout = {};
  const groups = new Map<string, typeof map.buildings>();
  for (const b of map.buildings) {
    const k = JSON.stringify(map.defs[b.type].fp[b.rot].cells) + b.rot;
    groups.set(k, [...(groups.get(k) ?? []), b]);
  }
  for (const g of groups.values()) g.forEach((b, i) => { const to = g[(i + 1) % g.length]; out[b.id] = { x: to.x, y: to.y, rot: b.rot }; });
  return out;
}

describe('sequence', () => {
  it('gives up at its time limit on a town where everything moves', () => {
    const t0 = performance.now();
    let steps: unknown[] | null = null;
    try { steps = sequence(map, map.buildings, shuffled(), 3000, 800); } catch (e) { expect((e as Error).message).toBeTruthy(); }
    // far above the limit, far below the minutes it took: one unit of work between two looks at the clock can be slow here
    expect(performance.now() - t0).toBeLessThan(6000);
    if (steps) expect(steps.length).toBeGreaterThan(0);
  }, 60000);

  it('the order that overlaps least is quick', () => {
    const t0 = performance.now();
    expect(overlapOrder(map, map.buildings, shuffled()).length).toBeGreaterThan(40);
    expect(performance.now() - t0).toBeLessThan(5000);
  }, 60000);

  it('still orders a plain move', () => {
    const b = map.buildings[0];
    const free = map.tiles.map(([x, y]) => ({ x, y })).find((t) => {
      const fp = map.defs[b.type].fp[b.rot].cells.map(([a, c]) => `${t.x + a},${t.y + c}`);
      const occ = new Set(map.buildings.filter((q) => q.id !== b.id).flatMap((q) => q.cells.map(([x, y]) => `${x},${y}`)));
      const own = new Set(map.tiles.map(([x, y]) => `${x},${y}`));
      return (t.x !== b.x || t.y !== b.y) && fp.every((k) => own.has(k) && !occ.has(k));
    });
    if (!free) return;
    const steps = sequence(map, map.buildings, { [b.id]: { x: free.x, y: free.y, rot: b.rot } });
    expect(steps.map((s) => s.id)).toEqual([b.id]);
  });
});
