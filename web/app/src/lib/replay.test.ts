// harvestFor caches one traced harvest per layout and options, scoped to the loaded save: another save (or the same
// positions written back by the helper) has other stock, construction and upgrades, so it is harvested afresh.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { Town } from '../engine';

const { harvestView, aimView } = vi.hoisted(() => ({
  harvestView: vi.fn(async (..._a: unknown[]) => ({
    launchFrom: [1, 0], paths: [],
    traced: { duration: 1, events: [], stock: {}, need: {}, stockFrom: 'save', collected: {}, gold: 0, speed: [] },
  })),
  aimView: vi.fn(async (..._a: unknown[]) => ({ scores: {} })),
}));
vi.mock('../engine', () => ({ engine: { harvestView, aimView } }));

import { harvestFor } from './replay';

const layout = { 7: { x: 3, y: 4, rot: 0 as const } };
const opts = { scaffold: [], aim: 'human' as const };
const saveA = { chars: [] } as unknown as Town;
const saveB = { chars: [] } as unknown as Town;

beforeEach(() => { harvestView.mockClear(); aimView.mockClear(); });

describe('harvestFor', () => {
  it('reuses the harvest for the same save, layout and options', async () => {
    const a = await harvestFor(layout, [], opts, saveA);
    const b = await harvestFor({ ...layout }, [], { ...opts }, saveA);
    expect(b).toBe(a);
    expect(harvestView).toHaveBeenCalledTimes(1);
  });

  it('harvests afresh for a newly loaded save with the same positions', async () => {
    const a = await harvestFor(layout, [], opts, saveA);
    harvestView.mockClear();
    const b = await harvestFor(layout, [], opts, saveB);
    expect(b).not.toBe(a);
    expect(harvestView).toHaveBeenCalledTimes(1);
    expect(aimView).toHaveBeenCalledTimes(1);
  });
});
