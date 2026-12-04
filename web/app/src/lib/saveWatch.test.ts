import { describe, expect, it, vi } from 'vitest';
import { createSaveWatch, sameBuildings, startSaveWatch, type WatchHost, type WatchSource } from './saveWatch';

/** A pretend game PC: `file` is what the game last wrote, `stamp` changes with each write. */
function setup() {
  const pc = { file: new Uint8Array([1]), stamp: 's1' as string | null, reads: 0, stamps: 0 };
  const key = {};
  const page = { sha: 'h1' as string | null, busy: false, loads: [] as number[], readable: true, source: true };
  const src: WatchSource = {
    key, every: 3000,
    stamp: async () => { pc.stamps++; return pc.stamp; },
    read: async () => { pc.reads++; return pc.file; },
  };
  const host: WatchHost = {
    source: () => (page.source ? src : null),
    busy: () => page.busy,
    loadedSha1: () => page.sha,
    sha1: async (b) => `h${b[0]}`,
    reload: async (b) => { if (!page.readable) return false; page.loads.push(b[0]); page.sha = `h${b[0]}`; return true; },
  };
  const write = (n: number) => { pc.file = new Uint8Array([n]); pc.stamp = `s${n}`; };
  return { pc, page, w: createSaveWatch(host), write };
}

describe('the save follows the game', () => {
  it('reads the save once to match the open one, then only when the game writes it again', async () => {
    const { pc, page, w, write } = setup();
    expect(await w.tick()).toBe('unchanged'); // the first look: is the open save the file there now?
    expect(await w.tick()).toBe('same');
    expect(await w.tick()).toBe('same');
    expect(pc.reads).toBe(1);
    write(2); // a pit run ended: the game wrote the save
    expect(await w.tick()).toBe('reloaded');
    expect(page.loads).toEqual([2]);
    expect(await w.tick()).toBe('same');
    expect(pc.reads).toBe(2);
  });

  it('a newer save on first look is opened (the game wrote it before the watch started)', async () => {
    const { page, w, write } = setup();
    write(3);
    expect(await w.tick()).toBe('reloaded');
    expect(page.loads).toEqual([3]);
  });

  it('waits while a search or a job runs, then opens it', async () => {
    const { page, w, write } = setup();
    await w.tick();
    page.busy = true;
    write(2);
    expect(await w.tick()).toBe('busy');
    expect(await w.tick()).toBe('busy');
    expect(page.loads).toEqual([]);
    page.busy = false;
    expect(await w.tick()).toBe('reloaded');
    expect(page.loads).toEqual([2]);
  });

  it('a save it cannot read yet (the game still writing) is tried again once the file changes again', async () => {
    const { pc, page, w, write } = setup();
    await w.tick();
    page.readable = false;
    write(2);
    expect(await w.tick()).toBe('unreadable');
    expect(await w.tick()).toBe('same'); // no read every few seconds of a file that does not change
    expect(pc.reads).toBe(2);
    page.readable = true;
    write(4);
    expect(await w.tick()).toBe('reloaded');
    expect(page.loads).toEqual([4]);
  });

  it('a save the page opened itself meanwhile (a job read it) is not opened twice', async () => {
    const { page, w, write } = setup();
    await w.tick();
    write(2);
    page.sha = 'h2';
    expect(await w.tick()).toBe('unchanged');
    expect(page.loads).toEqual([]);
  });

  it('no source (the demo, a file without a handle), no file, no answer: nothing happens', async () => {
    const { pc, page, w } = setup();
    page.source = false;
    expect(await w.tick()).toBe('none');
    page.source = true;
    pc.stamp = null;
    expect(await w.tick()).toBe('same');
    expect(pc.reads).toBe(0);
  });
});

describe('sameBuildings', () => {
  const b = (id: number, x: number, extra: Partial<{ type: string; rot: number; planned: boolean }> = {}) =>
    ({ id, type: extra.type ?? 'kFarm', x, y: 1, rot: extra.rot ?? 0, planned: extra.planned ?? false });
  it('same ids, types and places, planned ones aside', () => {
    expect(sameBuildings([b(1, 2), b(2, 5)], [b(2, 5), b(1, 2), b(9, 9, { planned: true })])).toBe(true);
  });
  it('a building moved, turned, replaced, added or gone', () => {
    expect(sameBuildings([b(1, 2)], [b(1, 3)])).toBe(false);
    expect(sameBuildings([b(1, 2)], [b(1, 2, { rot: 1 })])).toBe(false);
    expect(sameBuildings([b(1, 2)], [b(1, 2, { type: 'kMine' })])).toBe(false);
    expect(sameBuildings([b(1, 2)], [b(1, 2), b(2, 4)])).toBe(false);
    expect(sameBuildings([b(1, 2), b(2, 4)], [b(1, 2)])).toBe(false);
    expect(sameBuildings(undefined, [b(1, 2)])).toBe(false);
  });
});

describe('startSaveWatch', () => {
  it('keeps one chain of looks when the tab comes back while a look is still waiting for the helper', async () => {
    vi.useFakeTimers();
    try {
      let open = 0, max = 0, calls = 0;
      const pending: (() => void)[] = [];
      const w = { tick: () => { calls++; open++; max = Math.max(max, open); return new Promise<'same'>((r) => pending.push(() => { open--; r('same'); })); } };
      const handlers: (() => void)[] = [];
      const doc = { hidden: false, visibilityState: 'visible' as DocumentVisibilityState,
        addEventListener: (_: string, f: () => void) => { handlers.push(f); }, removeEventListener: () => undefined };
      const stop = startSaveWatch(w, () => 1000, doc as never);
      await vi.advanceTimersByTimeAsync(1000);
      expect(calls).toBe(1);                // a look waiting for the helper
      handlers[0]();                        // the tab comes back
      await vi.advanceTimersByTimeAsync(0);
      expect(calls).toBe(2);
      pending.splice(0).forEach((f) => f()); // both answers come
      await vi.advanceTimersByTimeAsync(0);
      await vi.advanceTimersByTimeAsync(1000);
      expect(calls).toBe(3);                // one look a second, not two
      pending.splice(0).forEach((f) => f());
      await vi.advanceTimersByTimeAsync(1000);
      expect(calls).toBe(4);
      stop();
    } finally { vi.useRealTimers(); }
  });
});
