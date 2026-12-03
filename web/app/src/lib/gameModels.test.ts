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

  it('the demo helper has no game models and no live view', async () => {
    const m = mockHelper(() => null);
    expect((await m.assets()).available).toBe(false);
    expect((await m.liveInfo()).available).toBe(false);
    await expect(m.model('kFarm', 1)).rejects.toThrow();
  });
});
