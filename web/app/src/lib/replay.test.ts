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

  it('works the aim report out again when a scoring setting changes (goal, harvests per hour, site minimum)', async () => {
    const saveC = { chars: [] } as unknown as Town;
    const a = await harvestFor(layout, [], { ...opts, goal: 'mixed', harvestsPerHour: 0.5 }, saveC);
    for (const o of [{ goal: 'build' as const, harvestsPerHour: 0.5 }, { goal: 'mixed' as const, harvestsPerHour: 2 },
                     { goal: 'mixed' as const, harvestsPerHour: 0.5, siteMinBp: 8 }]) {
      aimView.mockClear();
      const b = await harvestFor(layout, [], { ...opts, ...o }, saveC);
      expect(b).not.toBe(a);
      expect(aimView).toHaveBeenCalledTimes(1);
      expect(aimView.mock.calls[0][2]).toMatchObject(o);
    }
  });

  it('does not depend on the order the options were written in', async () => {
    const saveD = { chars: [] } as unknown as Town;
    const a = await harvestFor(layout, [], { aim: 'human', goal: 'resources', scaffold: [] }, saveD);
    harvestView.mockClear();
    const b = await harvestFor(layout, [], { scaffold: [], goal: 'resources', aim: 'human' }, saveD);
    expect(b).toBe(a);
    expect(harvestView).not.toHaveBeenCalled();
  });
});

describe('sitesNeed', () => {
  it('adds what every build site still needs at the launch (his 4 Dec save: 56+40+56+24+40+15 = 231)', async () => {
    const { sitesNeed } = await import('./replay');
    const rep = { need: { 33: 56, 38: 40, 47: 56, 189: 24, 197: 40, 305: 15 } } as unknown as Parameters<typeof sitesNeed>[0];
    expect(sitesNeed(rep)).toBe(231);
    expect(sitesNeed({ need: {} } as unknown as Parameters<typeof sitesNeed>[0])).toBe(0);
  });
});

describe('bpOutOf', () => {
  it('is what the sites need when that is above 0 ("15 / 231"), else the harvest\'s own build points', async () => {
    const { bpOutOf } = await import('./replay');
    type R = Parameters<typeof bpOutOf>[0];
    expect(bpOutOf({ need: { 33: 56, 38: 40, 47: 56, 189: 24, 197: 40, 305: 15 }, totals: { bp: 15 } } as unknown as R)).toBe(231);
    expect(bpOutOf({ need: {}, totals: { bp: 15 } } as unknown as R)).toBe(15);
    expect(bpOutOf({ totals: { bp: 6300 } } as unknown as R)).toBe(6300);
  });
});
