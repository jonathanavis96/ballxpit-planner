// The order of moves is engine-rs's (order.rs, with its own tests); here: what the page gets from it.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { mapInfo, moveOrder } from './core';
import { loadTest } from './test-engine';
import type { Layout } from './types';

const S = await loadTest(new Uint8Array(readFileSync(new URL('./fixtures/town.yankai', import.meta.url))));
const map = mapInfo(S);

describe('moveOrder', () => {
  it('swaps two buildings of one shape in three moves, with their names', () => {
    const shape = (b: (typeof map.buildings)[number]) => JSON.stringify(map.defs[b.type].fp[b.rot].cells);
    const a = map.buildings.find((x) => map.buildings.some((y) => y.id !== x.id && shape(y) === shape(x)))!;
    const b = map.buildings.find((y) => y.id !== a.id && shape(y) === shape(a))!;
    const to: Layout = { [a.id]: { x: b.x, y: b.y, rot: a.rot }, [b.id]: { x: a.x, y: a.y, rot: b.rot } };
    const r = moveOrder(S, to, 5000);
    expect(r.ok).toBe(true);
    expect(r.steps.map((s) => s.parking)).toEqual([true, false, false]);
    expect(new Set(r.steps.map((s) => s.name))).toEqual(new Set([a.name, b.name]));
    expect(r.steps[0].from.slice(0, 2)).toEqual(r.steps[0].id === a.id ? [a.x, a.y] : [b.x, b.y]);
  });

  it('without time, gives the order that overlaps least', () => {
    const [a, b] = map.buildings;
    const r = moveOrder(S, { [a.id]: { x: b.x, y: b.y, rot: a.rot } }, -1);
    expect(r.ok).toBe(false);
    expect(r.steps.map((s) => s.id)).toEqual([a.id]);
  });
});
