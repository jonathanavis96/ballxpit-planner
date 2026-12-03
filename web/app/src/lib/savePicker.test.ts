import { describe, expect, it, vi } from 'vitest';
import { createSavePicker, PICKER_ID, type HandleStore, type SaveHandle } from './savePicker';

const file = (name: string) => new File([new Uint8Array([1, 2, 3])], name);
const handle = (name: string, perm: PermissionState = 'granted'): SaveHandle => ({
  kind: 'file', name, getFile: async () => file(name), queryPermission: async () => perm,
});
const memStore = (): HandleStore & { h?: SaveHandle } => {
  const s: HandleStore & { h?: SaveHandle } = { get: async () => s.h, set: async (h) => { s.h = h; } };
  return s;
};

describe('save picker', () => {
  it('falls back to <input type=file> where there is no showOpenFilePicker (Firefox, Safari)', async () => {
    const p = createSavePicker({}, memStore());
    expect(p.native).toBe(false);
    expect(await p.pick()).toBeNull();
    expect(await p.last()).toBeNull();
  });

  it('opens with the fixed id the first time, then starts in the last picked file and keeps its handle', async () => {
    const store = memStore();
    const first = handle('meta1.yankai');
    const showOpenFilePicker = vi.fn().mockResolvedValueOnce([first]).mockResolvedValueOnce([handle('meta1.yankai')]);
    const p = createSavePicker({ showOpenFilePicker }, store);
    expect(p.native).toBe(true);
    const f = await p.pick();
    expect(f?.name).toBe('meta1.yankai');
    expect(showOpenFilePicker.mock.calls[0][0].id).toBe(PICKER_ID);
    expect(showOpenFilePicker.mock.calls[0][0].startIn).toBeUndefined();
    expect(store.h).toBe(first);
    await p.pick();
    expect(showOpenFilePicker.mock.calls[1][0].id).toBe(PICKER_ID);
    expect(showOpenFilePicker.mock.calls[1][0].startIn).toBe(first);
  });

  it('a cancelled picker is null, not an error', async () => {
    const abort = Object.assign(new Error('cancelled'), { name: 'AbortError' });
    const p = createSavePicker({ showOpenFilePicker: vi.fn().mockRejectedValue(abort) }, memStore());
    expect(await p.pick()).toBeNull();
  });

  it('a kept handle the picker refuses as startIn is dropped and the picker tried once more', async () => {
    const store = memStore();
    store.h = handle('gone.yankai');
    const showOpenFilePicker = vi.fn()
      .mockRejectedValueOnce(Object.assign(new Error('not found'), { name: 'NotFoundError' }))
      .mockResolvedValueOnce([handle('meta1.yankai')]);
    const p = createSavePicker({ showOpenFilePicker }, store);
    expect((await p.pick())?.name).toBe('meta1.yankai');
    expect(showOpenFilePicker).toHaveBeenCalledTimes(2);
    expect(showOpenFilePicker.mock.calls[1][0].startIn).toBeUndefined();
    expect(store.h?.name).toBe('meta1.yankai');
  });

  it('offers the last save again only while reading it is still granted', async () => {
    const store = memStore();
    const p = createSavePicker({ showOpenFilePicker: vi.fn() }, store);
    expect(await p.last()).toBeNull();
    store.h = handle('meta1.yankai', 'prompt');
    expect(await p.last()).toBeNull();
    store.h = handle('meta1.yankai', 'granted');
    expect((await p.last())?.name).toBe('meta1.yankai');
  });
});
