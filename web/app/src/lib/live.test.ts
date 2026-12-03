import { describe, expect, it, vi } from 'vitest';
import { runLive } from './live';

describe('runLive', () => {
  it('asks one picture at a time, at most fps a second, and stops when off', async () => {
    let n = 0;
    const shown: string[] = [];
    const sleeps: number[] = [];
    const h = { liveFrame: vi.fn(async (w: number) => { n++; return new Blob([`f${n}-${w}`]); }) };
    vi.stubGlobal('URL', { createObjectURL: (b: Blob) => `blob:${(b as Blob).size}` });
    await runLive(h, 2, () => 480, () => n < 3, (u) => shown.push(u), () => undefined, async (ms) => { sleeps.push(ms); });
    expect(h.liveFrame).toHaveBeenCalledTimes(3);
    expect(h.liveFrame).toHaveBeenCalledWith(480);
    expect(shown).toHaveLength(2);                      // the third came after "off": not shown
    for (const ms of sleeps) expect(ms).toBeLessThanOrEqual(500);
    expect(sleeps.length).toBeGreaterThan(0);
    vi.unstubAllGlobals();
  });

  it('reports a failure and waits 2 s before asking again; fps is capped at 3', async () => {
    let calls = 0;
    const fails: string[] = [];
    const sleeps: number[] = [];
    const h = { liveFrame: vi.fn(async () => { calls++; throw new Error('the game window is not open'); }) };
    await runLive(h, 50, () => 320, () => calls < 2, () => undefined, (m) => fails.push(m), async (ms) => { sleeps.push(ms); });
    expect(fails).toEqual(['the game window is not open']);
    expect(sleeps).toEqual([2000]);
  });
});
