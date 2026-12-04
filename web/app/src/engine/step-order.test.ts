// Buy next's "In the game, in this order": a purchase's moves are ordered by engine-rs (order.rs step_order, through
// wasm stepOrder), replay-checked there; the page only says them (lib/buyActions.ts orderText). Until 4 Dec a TypeScript
// sequencer (orderMoves) ordered them on the page.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { loadTest } from './test-engine';

const S = await loadTest(new Uint8Array(readFileSync(new URL('./fixtures/town.yankai', import.meta.url))));
type TB = { id: number; type: string; x: number; y: number; rotation: number; state: string };
const town = S.town as unknown as { buildings: TB[] };
const after = (f: (b: TB[]) => TB[]) => ({ ...town, buildings: f(town.buildings.map((b) => ({ ...b }))) });
const twins = (() => {
  const by = new Map<string, TB[]>();
  for (const b of town.buildings) if (b.state === 'kNormal') (by.get(b.type) ?? by.set(b.type, []).get(b.type)!).push(b);
  return [...by.values()].find((v) => v.length >= 2)!;
})();

describe('a purchase\'s moves in the game\'s order, from engine-rs', () => {
  it('a swap of two buildings: one is parked, the other moves, the first is put down', () => {
    const [a, b] = twins;
    const o = S.eng.stepOrder(town, after((l) => l.map((x) => (x.id === a.id ? { ...x, x: b.x, y: b.y } : x.id === b.id ? { ...x, x: a.x, y: a.y } : x))), 500);
    expect(o.ok).toBe(true);
    const ids = o.steps.map((s: { id: number }) => s.id);
    expect(new Set(ids)).toEqual(new Set([a.id, b.id]));
    expect(o.steps.some((s: { parking: boolean }) => s.parking)).toBe(true);
    expect(o.steps.length).toBe(3);
  });
  it('a building removed by the purchase frees its spot first: the move needs no parking', () => {
    const [a, b] = twins;
    const o = S.eng.stepOrder(town, after((l) => l.filter((x) => x.id !== a.id).map((x) => (x.id === b.id ? { ...x, x: a.x, y: a.y } : x))), 500);
    expect(o.ok).toBe(true);
    expect(o.steps).toHaveLength(1);
    expect(o.steps[0]).toMatchObject({ id: b.id, to: [a.x, a.y, b.rotation], parking: false });
  });
  it('nothing moved: no steps', () => {
    expect(S.eng.stepOrder(town, town, 100).steps).toHaveLength(0);
  });
});
