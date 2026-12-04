// A helper that connects aims the harvest by default, unless the player chose who aims (the aim switch or the play mode).
import { beforeEach, describe, expect, it, vi } from 'vitest';

const { status } = vi.hoisted(() => ({ status: vi.fn(async () => ({})) }));
vi.mock('../helper/client', async (orig) => ({ ...(await orig<typeof import('../helper/client')>()),
  // the page reaches the helper through realHelper (fetch): a helper that answers its status
  realHelper: () => ({ status }) }));
vi.mock('../engine', () => ({ engine: { evaluate: vi.fn(), econ: vi.fn(async () => null), load: vi.fn(), search: vi.fn() } }));

describe('who aims', () => {
  beforeEach(() => { localStorage.clear(); vi.resetModules(); });
  const fresh = async () => import('../state');

  it('is the helper once it answers, for a player who never chose', async () => {
    const S = await fresh();
    expect(S.aimMode.value).toBe('human');
    await S.connectHelper('t');
    expect([S.aimMode.value, S.playMode.value]).toEqual(['scripted', 'auto']);
  });
  it('stays by hand when the player chose Manual or the aim switch', async () => {
    for (const choose of [(S: Awaited<ReturnType<typeof fresh>>) => S.setPlayMode('manual'), (S: Awaited<ReturnType<typeof fresh>>) => S.chooseAim('human')]) {
      localStorage.clear(); vi.resetModules();
      const S = await fresh();
      choose(S);
      await S.connectHelper('t');
      expect(S.aimMode.value).toBe('human');
    }
  });
});
