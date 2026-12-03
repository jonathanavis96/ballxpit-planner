import { describe, expect, it, vi } from 'vitest';
import { signal } from '@preact/signals';
import type { Helper } from '../helper/client';

// the connected helper, as state.ts holds it
const helper = signal<Helper | null>(null);
const helperStatus = signal<unknown>(null);
vi.mock('../state', () => ({ helper, helperStatus }));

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
      helper.value = h;
      helperStatus.value = { ok: true };
      loadGameModels();
      await vi.advanceTimersByTimeAsync(0);
      expect(gameModels.value).toBeNull();
      expect(gameModelsReason.value).toBe('a job is using the game PC');
      await vi.advanceTimersByTimeAsync(30_000);
      expect(h.assets).toHaveBeenCalledTimes(2);
      expect(gameModels.value?.types.has('kFarm')).toBe(true);
      // a helper that just has no models is not asked again
      const none = { mock: false, assets: vi.fn(async () => ({ available: false, reason: 'no install', buildings: {} })) } as unknown as Helper;
      helper.value = none;
      await vi.advanceTimersByTimeAsync(0);
      loadGameModels();
      await vi.advanceTimersByTimeAsync(120_000);
      expect(none.assets).toHaveBeenCalledTimes(1);
    } finally { vi.useRealTimers(); }
  });
});
