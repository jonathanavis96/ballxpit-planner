import { describe, expect, it, vi } from 'vitest';
import { glbTextures, prefetchTown, sourceFor, useGameModels } from './gameModels';
import type { BuildingView } from '../engine';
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

  /** a GLB with only its JSON chunk */
  function glb(doc: unknown): ArrayBuffer {
    const json = new TextEncoder().encode(JSON.stringify(doc));
    const buf = new ArrayBuffer(20 + json.length), v = new DataView(buf);
    v.setUint32(0, 0x46546c67, true); v.setUint32(4, 2, true); v.setUint32(8, buf.byteLength, true);
    v.setUint32(12, json.length, true); v.setUint32(16, 0x4e4f534a, true);
    new Uint8Array(buf, 20).set(json);
    return buf;
  }

  it('is drawn by default on every visit: an old "off" kept in localStorage no longer counts', () => {
    expect(useGameModels.value).toBe(true);
    expect(localStorage.getItem('gameModels')).toBeNull();
  });

  it('prefetches a town: each model once, the textures they name, the scene; stops when the view is gone', async () => {
    const model = glb({ materials: [{ extras: { texture: 'Atlas' } }], extras: { effects: [{ texture: 'Smoke' }, { texture: null }] } });
    expect(glbTextures(model)).toEqual(['Atlas', 'Smoke']);
    expect(glbTextures(new ArrayBuffer(4))).toEqual([]);
    const h = { model: vi.fn(async () => model), texture: vi.fn(async () => new Blob(['png'])), scene: vi.fn(async () => glb({})) };
    const src = sourceFor(h as unknown as Helper, { available: true, reason: null, buildings: { kFarm: { prefab: 'F' }, kWheat: { prefab: 'W' } }, scene: true });
    const town = [{ id: 1, type: 'kFarm', lvl: 1, role: 'wall' }, { id: 2, type: 'kFarm', lvl: 1, role: 'wall' },
      { id: 3, type: 'kWheat', lvl: null, role: 'resource' }, { id: 4, type: 'kOther', lvl: 0, role: 'wall' }] as unknown as BuildingView[];
    await prefetchTown(src, town, () => true);
    expect(h.model.mock.calls).toEqual([['kFarm', 2], ['kWheat', 3]]);
    expect(h.texture).toHaveBeenCalledTimes(2);
    expect(h.scene).toHaveBeenCalledTimes(1);
    const h2 = { model: vi.fn(async () => model), texture: vi.fn(), scene: vi.fn() };
    await prefetchTown(sourceFor(h2 as unknown as Helper, { available: true, reason: null, buildings: { kFarm: { prefab: 'F' } } }), town, () => false);
    expect(h2.model).not.toHaveBeenCalled();
  });
});
