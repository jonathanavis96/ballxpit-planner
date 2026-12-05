// Switching "By hand" / "Helper aims": each mode's replay is simulated once and kept (helper aim plays the helper's own
// exact run, 5 Dec); a score is worked out once per layout, mode and save.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const calls = vi.hoisted(() => ({ harvestView: 0, aimView: 0, evaluate: 0, modes: [] as (string | undefined)[] }));
vi.mock('../engine', () => ({ engine: {
  harvestView: async (_l: unknown, _p: unknown, o: { aim?: string }) => { calls.harvestView++; calls.modes.push(o.aim); return { paths: [], launchFrom: [0, 0], traced: { duration: 1, events: [], collected: {}, gold: 0 } }; },
  aimView: async () => { calls.aimView++; return { scores: { human: 1, scripted: 2 } }; },
  evaluate: async () => { calls.evaluate++; return { score: { total: 1 } }; },
} }));
import { evaluateOnce, harvestFor } from './replay';
import type { Town } from '../engine';

const town = () => ({ chars: [] }) as unknown as Town;
beforeEach(() => { calls.harvestView = calls.aimView = calls.evaluate = 0; });

describe('the aim switch', () => {
  const lay = { 1: { x: 1, y: 2, rot: 0 as const } };
  it('each mode has its own replay, simulated once and kept', async () => {
    const t = town();
    const a = harvestFor(lay, [], { aim: 'human' }, t), b = harvestFor(lay, [], { aim: 'scripted' }, t);
    expect(a).not.toBe(b);
    await Promise.all([a, b]);
    expect(harvestFor(lay, [], { aim: 'human' }, t)).toBe(a);
    expect(harvestFor(lay, [], { aim: 'scripted' }, t)).toBe(b);
    expect(harvestFor(lay, [], {}, t)).toBe(a);   // no mode: by hand
    expect(calls).toMatchObject({ harvestView: 2, aimView: 2 });
  });
  it('helper aim asks the engine in helper aim (its exact run), by hand in hand aim', async () => {
    const t = town();
    calls.modes = [];
    await harvestFor(lay, [], { aim: 'scripted', goal: 'resources' }, t);
    await harvestFor(lay, [], { aim: 'human', goal: 'resources' }, t);
    expect(calls.modes).toEqual(['scripted', 'human']);
  });
  it('a score is worked out once per layout, mode and save', async () => {
    const t = town();
    await evaluateOnce(lay, [], { aim: 'human' }, t);
    await evaluateOnce(lay, [], { aim: 'scripted' }, t);
    await evaluateOnce(lay, [], { aim: 'human' }, t);
    expect(calls.evaluate).toBe(2);
    await evaluateOnce(lay, [], { aim: 'human' }, town());   // another save
    expect(calls.evaluate).toBe(3);
  });
});
