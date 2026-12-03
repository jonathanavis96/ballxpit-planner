import { beforeEach, describe, expect, it, vi } from 'vitest';

// what the 3D view may reach of the player's helper, and when
describe('the helper the game art is read from', () => {
  const urls: string[] = [];
  beforeEach(() => {
    urls.length = 0;
    vi.stubGlobal('fetch', vi.fn(async (u: RequestInfo | URL) => {
      urls.push(String(u));
      return new Response(JSON.stringify({ version: '0.2.9', mode: 'local', job: null }));
    }));
  });

  it('is there once the helper has answered, stays the same object, and goes when it is forgotten', async () => {
    const S = await import('../state');
    S.helperToken.value = 'tok';
    expect(S.artHelper.value).toBeNull();               // not answered yet
    await S.refreshHelper();
    const h = S.artHelper.value;
    expect(h).not.toBeNull();
    await S.refreshHelper();
    expect(S.artHelper.value).toBe(h);
    S.helperStatus.value = null;                        // away for a moment: what it gave stays on show
    expect(S.artHelper.value).toBe(h);
    S.forgetHelper();
    expect(S.artHelper.value).toBeNull();
  });

  it('in the demo it is only the four art reads, and the same object in either mode', async () => {
    const S = await import('../state');
    S.forgetHelper();
    S.demo.value = true;
    expect(S.artHelper.value).toBeNull();               // no token: nobody to ask
    S.helperToken.value = 'tok';
    const h = S.artHelper.value;
    expect(Object.keys(h!).sort()).toEqual(['assets', 'model', 'scene', 'texture']);
    S.simHelper.value = true;
    expect(S.artHelper.value).toBe(h);
    S.simHelper.value = false;
    expect(S.artHelper.value).toBe(h);
    await h!.assets();
    expect(urls).toEqual([expect.stringMatching(/\/api\/assets$/)]);
    S.demo.value = false;
    S.forgetHelper();
  });
});
