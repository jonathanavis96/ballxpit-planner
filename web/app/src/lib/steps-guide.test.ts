// The step guide's words and its save check (lib/steps.ts stepReasons, saveStep) on the fixture town's real order.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { mapInfo, moveOrder } from '../engine/core';
import { loadTest } from '../engine/test-engine';
import type { Layout } from '../engine/types';
import { groupSteps, groupsDone, positionsAfter, saveStep, stepReasons } from './steps';

const S = await loadTest(new Uint8Array(readFileSync(new URL('../engine/fixtures/town.yankai', import.meta.url))));
const map = mapInfo(S);
const shape = (b: (typeof map.buildings)[number]) => JSON.stringify(map.defs[b.type].fp[b.rot].cells);
const a = map.buildings.find((x) => map.buildings.some((y) => y.id !== x.id && shape(y) === shape(x)))!;
const b = map.buildings.find((y) => y.id !== a.id && shape(y) === shape(a))!;
const swap: Layout = { [a.id]: { x: b.x, y: b.y, rot: a.rot }, [b.id]: { x: a.x, y: a.y, rot: b.rot } };
const order = moveOrder(S, swap, 5000);
const groups = groupSteps(map, order.steps);

describe('stepReasons', () => {
  it('gives every step a few words', () => {
    const r = stepReasons(map, order.steps, groups);
    expect(r).toHaveLength(groups.length);
    expect(r.every((x) => x.length > 0 && x.split(' ').length <= 14)).toBe(true);
  });

  it('says a lifted building makes room for the one that takes its spot', () => {
    const lone = groupSteps(map, order.steps).map((g, i) => ({ ...g, kind: i === 0 ? 'lift' as const : g.kind, units: i === 0 ? [0] : g.units }));
    const r = stepReasons(map, order.steps, [lone[0]]);
    const taker = order.steps.slice(1).find((s) => s.id !== order.steps[0].id)!;
    expect(r[0]).toBe(`Makes room for the ${map.buildings.find((x) => x.id === taker.id)!.name}`);
  });
});

describe('saveStep', () => {
  const at = (n: number) => {
    // the save's spot of every building that is not where the order ends (what the helper's check gives)
    const end = positionsAfter(map.buildings, order.steps, order.steps.length), pos = positionsAfter(map.buildings, order.steps, n);
    return new Map([...pos].filter(([id, p]) => end.get(id)!.join() !== p.join()).map(([id, p]) => [id, [p[0], p[1], p[2]] as [number, number, number]]));
  };
  it('finds each point of the order', () => {
    for (let n = 0; n <= order.steps.length; n++) expect(saveStep(map, map.buildings, order.steps, at(n)).done).toBe(n);
  });
  it('says which buildings match no step', () => {
    const odd = new Map([[a.id, [a.x + 40, a.y + 40, a.rot] as [number, number, number]]]);
    const r = saveStep(map, map.buildings, order.steps, odd);
    expect(r.done).toBeNull();
    expect(r.off).toContain(a.id);
  });
  it('counts whole steps done', () => {
    expect(groupsDone(groups, 0)).toBe(0);
    expect(groupsDone(groups, order.steps.length)).toBe(groups.length);
  });
});
