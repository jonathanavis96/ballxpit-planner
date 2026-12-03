import { describe, expect, it, vi } from 'vitest';
import { signal } from '@preact/signals';
import type { Helper } from '../helper/client';

// the connected helper, as state.ts holds it
const artHelper = signal<Helper | null>(null);
vi.mock('../state', () => ({ artHelper }));

describe('game models from a game PC that is busy', () => {
  it('asks again when the helper says when', async () => {
    vi.useFakeTimers();
    try {
      const { loadGameModels, gameModels, gameModelsReason } = await import('./gameModels');
      let n = 0;
      const h = {
        mock: false,
        assets: vi.fn(async () => (++n === 1
          ? { available: false, reason: 'a job is using the game PC', buildings: {}, retry_s: 30 }
          : { available: true, reason: null, buildings: { kFarm: { prefab: 'Building_Farm' } } })),
      } as unknown as Helper;
      artHelper.value = h;
      loadGameModels();
      await vi.advanceTimersByTimeAsync(0);
      expect(gameModels.value).toBeNull();
      expect(gameModelsReason.value).toBe('a job is using the game PC');
      await vi.advanceTimersByTimeAsync(30_000);
      expect(h.assets).toHaveBeenCalledTimes(2);
      expect(gameModels.value?.types.has('kFarm')).toBe(true);
      // a helper that just has no models is not asked again
      const none = { mock: false, assets: vi.fn(async () => ({ available: false, reason: 'no install', buildings: {} })) } as unknown as Helper;
      artHelper.value = none;
      await vi.advanceTimersByTimeAsync(0);
      loadGameModels();
      await vi.advanceTimersByTimeAsync(120_000);
      expect(none.assets).toHaveBeenCalledTimes(1);
    } finally { vi.useRealTimers(); }
  });

  it('a helper that does not answer is asked again, the page says why, and it stops after a while', async () => {
    vi.useFakeTimers();
    try {
      const { loadGameModels, retryGameModels, gameModels, gameModelsReason, gameArt } = await import('./gameModels');
      let up = false;
      const h = {
        mock: false,
        assets: vi.fn(async () => {
          if (!up) throw new Error('not answering');
          return { available: true, reason: null, buildings: { kFarm: { prefab: 'Building_Farm' } } };
        }),
      } as unknown as Helper;
      artHelper.value = null;
      expect(gameArt.value).toBe('none');
      artHelper.value = h;
      expect(gameArt.value).toBe('asking');
      loadGameModels();
      await vi.advanceTimersByTimeAsync(0);
      expect(gameArt.value).toBe('missing');
      expect(gameModelsReason.value).toBe('not answering');
      await vi.advanceTimersByTimeAsync(3_000);
      expect(h.assets).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(3_600_000);
      expect(h.assets).toHaveBeenCalledTimes(6);       // the first and five more, then it leaves the helper alone
      up = true;
      retryGameModels();
      await vi.advanceTimersByTimeAsync(0);
      expect(gameArt.value).toBe('ready');
      expect(gameModels.value?.types.has('kFarm')).toBe(true);
      artHelper.value = null;                          // disconnected: back to the planner's own
      expect(gameArt.value).toBe('none');
      expect(gameModels.value).toBeNull();
    } finally { vi.useRealTimers(); }
  });
});
