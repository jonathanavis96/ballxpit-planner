// The re-roll advice run gives the cores up when a layout search starts.
import { describe, expect, it, vi } from 'vitest';
import type { Town } from '../engine/types';

let aborted = false;
vi.mock('../engine', () => ({
  engine: {
    reroll: (_req: unknown, _p: unknown, signal: AbortSignal) => new Promise((_, rej) => {
      signal.addEventListener('abort', () => { aborted = true; rej(new DOMException('stopped', 'AbortError')); });
    }),
  },
}));
vi.mock('./buyStore', () => ({ currentBuyRequest: () => ({ aim: 'human', harvestsPerHour: 1, harvestsPerHourSource: 'test' }) }));

describe('rerollStore', () => {
  it('stops an unfinished run when a search starts', async () => {
    const { ensureReroll, rerollState } = await import('./rerollStore');
    const { searching } = await import('../state');
    const t = { chars: [], buildings: [], blueprints: [] } as unknown as Town;
    ensureReroll(t);
    expect(rerollState.value?.prog).not.toBeNull();
    searching.value = true;
    await Promise.resolve();
    expect(aborted).toBe(true);
    expect(rerollState.value).toBeNull();
    searching.value = false;
  });
});
