// Buy next's run belongs to the app, not to its sheet: opening the sheet again shows the run or its result, and only a
// change of the town, the layout or a setting starts it again (4 Dec: every tab switch simulated everything again).
import { beforeEach, describe, expect, it, vi } from 'vitest';

const runs: { signal: AbortSignal; done: (v: unknown) => void; fail: (e: Error) => void; req: Record<string, unknown> }[] = [];
vi.mock('../engine', () => ({
  engine: { buyNext: (req: Record<string, unknown>, _p: unknown, signal: AbortSignal) => new Promise((done, fail) => { runs.push({ signal, done, fail, req }); }) },
}));
vi.mock('../state', async () => {
  const { signal } = await import('@preact/signals');
  return {
    aimMode: signal('human'), demo: signal(false), econ: signal<unknown>(null), evaluation: signal<unknown>(null), goldPerRun: signal<number | null>(null), layout: signal({}), map: signal<unknown>(null),
    route: signal('town'), saveLayout: () => ({}), scoring: signal({ harvestsPerHour: 2 }), searching: signal(false), simFps: signal(null), town: signal<unknown>(null), tuned: signal(null),
  };
});
const st = (await import('../state')) as unknown as Record<string, { value: unknown }>;
const { autoTry, buyAuto, buyState, ensureBuyNext } = await import('./buyStore');
const town = () => ({ num_harvests: 0, stats: {} });
const tick = () => vi.advanceTimersByTimeAsync(0);

beforeEach(async () => {
  vi.useFakeTimers();
  st.town.value = null; st.evaluation.value = null; st.searching.value = false; st.demo.value = false; st.goldPerRun.value = null; st.route.value = 'town';
  await tick();
  runs.length = 0;
});
const load = () => { st.map.value = {}; st.town.value = town(); st.evaluation.value = {}; };

describe('the Buy next run', () => {
  it('starts by itself once after a save loads, and the sheet joins it', async () => {
    load();
    await vi.advanceTimersByTimeAsync(1600);
    expect(runs).toHaveLength(1);
    ensureBuyNext();
    st.evaluation.value = { again: 1 };
    await vi.advanceTimersByTimeAsync(5000);
    expect(runs).toHaveLength(1);
    runs[0].done({ out: {} });
    await tick();
    expect(buyState.value?.view).toEqual({ out: {} });
    ensureBuyNext(); // back on the sheet: the result is there
    expect(runs).toHaveLength(1);
    expect(buyState.value?.prog).toBeNull();
  });

  it('a setting it depends on starts it again, and ends the old run', async () => {
    load();
    ensureBuyNext();
    st.goldPerRun.value = 500;
    ensureBuyNext();
    expect(runs).toHaveLength(2);
    expect(runs[0].signal.aborted).toBe(true);
    runs[0].done({ out: 'old' });
    await tick();
    expect(buyState.value?.view).toBeNull();
  });

  it('gives the cores to a layout search, unless it is on the screen; another save drops it', async () => {
    load();
    await vi.advanceTimersByTimeAsync(1600);
    st.searching.value = true;
    expect(runs[0].signal.aborted).toBe(true);
    expect(buyState.value).toBeNull();
    st.searching.value = false;
    st.route.value = 'upgrades';
    ensureBuyNext();
    st.searching.value = true;
    expect(runs[1].signal.aborted).toBe(false);
    st.town.value = town();
    expect(runs[1].signal.aborted).toBe(true);
    expect(buyState.value).toBeNull();
  });

  it('a background run for settings that have changed since is ended', async () => {
    load();
    await vi.advanceTimersByTimeAsync(1600);
    st.goldPerRun.value = 900;
    expect(runs[0].signal.aborted).toBe(true);
    expect(buyState.value).toBeNull();
    ensureBuyNext();
    expect(runs).toHaveLength(2);
  });

  it('not for the demo town by itself', async () => {
    st.demo.value = true;
    load();
    await vi.advanceTimersByTimeAsync(5000);
    expect(runs).toHaveLength(0);
  });
});

describe('Buy by itself', () => {
  it('is off unless the player turns it on', () => {
    expect(buyAuto.value).toBe(false);
  });
  it('acts once per ranking, and again on the town a purchase reloads (same request, new town)', () => {
    const a = town() as never, b = town() as never;
    expect(autoTry(a, 'k')).toBe(true);
    expect(autoTry(a, 'k')).toBe(false);
    expect(autoTry(a, 'k2')).toBe(true);
    expect(autoTry(b, 'k')).toBe(true);
  });
});
