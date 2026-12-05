// A page opened before a deploy reloads once when the old build's chunks are gone (lib/staleChunk), never in a loop.
import { describe, expect, it, vi } from 'vitest';
import { freshImport, installStaleChunkReload, isStaleChunk, reloadOnce, RELOAD_GAP_MS } from './staleChunk';

const store = () => { const m = new Map<string, string>(); return { getItem: (k: string) => m.get(k) ?? null, setItem: (k: string, v: string) => void m.set(k, v) }; };
const GONE = 'Failed to fetch dynamically imported module: https://ballxpit.alldonesites.com/assets/web-B0x1kWUf.js';

describe('a chunk of an earlier build', () => {
  it('is told apart from other errors (Chrome, Firefox, Safari words)', () => {
    expect(isStaleChunk(new TypeError(GONE))).toBe(true);
    expect(isStaleChunk('error loading dynamically imported module: /assets/Apply-x.js')).toBe(true);
    expect(isStaleChunk(new TypeError('Importing a module script failed.'))).toBe(true);
    expect(isStaleChunk(new Error('No save loaded yet.'))).toBe(false);
    expect(isStaleChunk(undefined)).toBe(false);
  });
  it('reloads once; a second failure within the gap does not reload again; a later deploy may', () => {
    const s = store(), reload = vi.fn();
    expect(reloadOnce(s, reload, 1_000_000)).toBe(true);
    expect(reloadOnce(s, reload, 1_000_000 + 5_000)).toBe(false);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(reloadOnce(s, reload, 1_000_000 + RELOAD_GAP_MS + 1)).toBe(true);
    expect(reload).toHaveBeenCalledTimes(2);
  });
  it('no reload when the storage cannot say (it could loop)', () => {
    const reload = vi.fn();
    expect(reloadOnce({ getItem: () => { throw new Error('blocked'); }, setItem: () => undefined }, reload)).toBe(false);
    expect(reload).not.toHaveBeenCalled();
  });
  it('a dynamic import still fails to its caller; other failures never reload', async () => {
    await expect(freshImport(() => Promise.reject(new Error('offline')))).rejects.toThrow('offline');
    await expect(freshImport(() => Promise.resolve(7))).resolves.toBe(7);
  });
  it('listens for Vite\'s preload error and for uncaught stale-chunk rejections', () => {
    const on = vi.fn();
    installStaleChunkReload({ addEventListener: on } as unknown as Window);
    expect(on.mock.calls.map((c) => c[0])).toEqual(['vite:preloadError', 'unhandledrejection']);
  });
});
