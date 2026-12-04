// Switching "By hand" / "Helper aims" must simulate nothing: one bundle and one score per layout, kept.
import { beforeEach, describe, expect, it, vi } from 'vitest';

const calls = vi.hoisted(() => ({ harvestView: 0, aimView: 0, evaluate: 0 }));
vi.mock('../engine', () => ({ engine: {
  harvestView: async () => { calls.harvestView++; return { paths: [], launchFrom: [0, 0], traced: { duration: 1, events: [], collected: {}, gold: 0 } }; },
  aimView: async () => { calls.aimView++; return { scores: { human: 1, scripted: 2 } }; },
  evaluate: async () => { calls.evaluate++; return { score: { total: 1 } }; },
} }));
import { evaluateOnce, harvestFor } from './replay';
import type { PlannedBuilding, Town } from '../engine';

const town = () => ({ chars: [] }) as unknown as Town;
beforeEach(() => { calls.harvestView = calls.aimView = calls.evaluate = 0; });

describe('the aim switch', () => {
  const lay = { 1: { x: 1, y: 2, rot: 0 as const } };
  it('both modes share one harvest and one aim report', async () => {
    const t = town();
    const a = harvestFor(lay, [], { aim: 'human' }, t), b = harvestFor(lay, [], { aim: 'scripted' }, t);
    expect(a).toBe(b);
    await a;
    expect(calls).toMatchObject({ harvestView: 1, aimView: 1 });
  });
  it('a planned Gold Mine without its worker keeps its mode (the engine picks the worker)', () => {
    const t = town(), pl = [{ id: 9, type: 'kGoldMine', x: 0, y: 0, rot: 0 }] as unknown as PlannedBuilding[];
    expect(harvestFor(lay, pl, { aim: 'human' }, t)).not.toBe(harvestFor(lay, pl, { aim: 'scripted' }, t));
    expect(harvestFor(lay, pl, { aim: 'human', staff: { 9: 'kA' } }, t)).toBe(harvestFor(lay, pl, { aim: 'scripted', staff: { 9: 'kA' } }, t));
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
