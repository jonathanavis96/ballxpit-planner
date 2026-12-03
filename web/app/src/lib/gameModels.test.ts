import { describe, expect, it, vi } from 'vitest';
import { sourceFor } from './gameModels';
import { mockHelper, type Helper } from '../helper/client';

describe('game models', () => {
  it('fetches each model and texture once per visit, and again after a failure', async () => {
    let fail = true;
    const h = {
      model: vi.fn(async () => { if (fail) { fail = false; throw new Error('busy'); } return new ArrayBuffer(4); }),
      texture: vi.fn(async () => new Blob(['png'])),
    } as unknown as Helper;
    const src = sourceFor(h, { available: true, reason: null, buildings: { kFarm: { prefab: 'Building_Farm' } } });
    expect([...src.types]).toEqual(['kFarm']);
    await expect(src.model('kFarm', 3)).rejects.toThrow('busy');
    await src.model('kFarm', 3);
    await src.model('kFarm', 3);
    await src.model('kFarm', 2);
    expect(h.model).toHaveBeenCalledTimes(3);           // failed, then level 3 once, then level 2
    await src.texture('T_Village_Misc_Master');
    await src.texture('T_Village_Misc_Master');
    expect(h.texture).toHaveBeenCalledTimes(1);
  });

  it('fetches the town scene once, and only when the helper has one', async () => {
    const h = { scene: vi.fn(async () => new ArrayBuffer(8)) } as unknown as Helper;
    expect(sourceFor(h, { available: true, reason: null, buildings: {} }).scene).toBeNull();
    const src = sourceFor(h, { available: true, reason: null, buildings: {}, scene: true });
    await src.scene!();
    await src.scene!();
    expect(h.scene).toHaveBeenCalledTimes(1);
  });

  it('asks for a resource tile harvested stage (level 0) by number', async () => {
    const { realHelper } = await import('../helper/client');
    const urls: string[] = [];
    const orig = globalThis.fetch;
    globalThis.fetch = vi.fn(async (u: RequestInfo | URL) => { urls.push(String(u)); return new Response(new ArrayBuffer(4)); }) as typeof fetch;
    try {
      const h = realHelper('tok', 'http://127.0.0.1:8766');
      await h.model('kWheatField', 0);
      await h.model('kWheatField', null);
    } finally { globalThis.fetch = orig; }
    expect(urls[0]).toMatch(/kWheatField\.glb\?lvl=0$/);
    expect(urls[1]).toMatch(/kWheatField\.glb$/);
  });

  it('the demo helper has no game models and no live view', async () => {
    const m = mockHelper(() => null);
    expect((await m.assets()).available).toBe(false);
    expect((await m.liveInfo()).available).toBe(false);
    await expect(m.model('kFarm', 1)).rejects.toThrow();
    await expect(m.scene()).rejects.toThrow();
  });
});
