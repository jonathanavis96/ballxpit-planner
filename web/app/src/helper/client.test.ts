// The helper's double-click link: #pair=<one-time code>[&port=N]. The page reads it, swaps the code for the token
// (POST /api/pair, no token sent) and keeps nothing of it in the address bar.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HELPER_URL, helperBase, pairHelper, readPairLink, realHelper } from './client';

describe('readPairLink', () => {
  it('reads the code and the port', () => {
    expect(readPairLink('#pair=Ab3_x-9Zq1w2e3r4')).toEqual({ code: 'Ab3_x-9Zq1w2e3r4', port: null });
    expect(readPairLink('#pair=Ab3_x-9Zq1w2e3r4&port=9001')).toEqual({ code: 'Ab3_x-9Zq1w2e3r4', port: 9001 });
    expect(readPairLink('#/pair=Ab3_x-9Zq1w2e3r4')).toEqual({ code: 'Ab3_x-9Zq1w2e3r4', port: null });
  });
  it('ignores routes and anything odd', () => {
    for (const h of ['', '#/start', '#/town', '#pair=', '#pair=short', '#pair=bad%20chars!!', '#pair=Ab3_x-9Zq1w2e3r4&port=99999999', '#x=1&pair=Ab3_x-9Zq1w2e3r4']) {
      expect(readPairLink(h)).toBeNull();
    }
  });
});

describe('pairHelper', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('posts only the code and returns the token', async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ token: 'tok', version: '0.2.0' }), { status: 200 }));
    vi.stubGlobal('fetch', fetch);
    await expect(pairHelper('code123456', helperBase(9001))).resolves.toBe('tok');
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('http://127.0.0.1:9001/api/pair');
    expect(init.method).toBe('POST');
    expect(JSON.parse(String(init.body))).toEqual({ code: 'code123456' });
    expect(JSON.stringify(init.headers)).not.toContain('X-Helper-Token');
  });

  it('says what went wrong', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: 'pairing code expired or already used' }), { status: 401 })));
    await expect(pairHelper('code123456')).rejects.toMatchObject({ code: 'token' });
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    await expect(pairHelper('code123456')).rejects.toMatchObject({ code: 'offline' });
  });

  it('uses the default port unless told otherwise', () => {
    expect(helperBase(null)).toBe(HELPER_URL);
    expect(helperBase(8766)).toBe(HELPER_URL);
  });
});

describe('characterArt', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('fetches each listed sprite with the token and skips any that fail', async () => {
    const png = new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' });
    const fetch = vi.fn(async (url: string) => {
      if (url.endsWith('/api/art/characters')) return new Response(JSON.stringify({ available: true, characters: { kDefault: {}, kShade: {}, 'k../x': {} } }));
      if (url.endsWith('/kDefault.png')) return new Response(png, { status: 200, headers: { 'Content-Type': 'image/png' } });
      return new Response(JSON.stringify({ error: 'no art' }), { status: 404 });
    });
    vi.stubGlobal('fetch', fetch);
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: () => 'blob:art' }));
    const art = await realHelper('tok').characterArt();
    expect(art).toEqual({ kDefault: 'blob:art' });
    const calls = fetch.mock.calls as unknown as [string, RequestInit][];
    expect(calls.map(([u]) => u.replace(HELPER_URL, ''))).toEqual(['/api/art/characters', '/api/art/character/kDefault.png', '/api/art/character/kShade.png']);
    for (const [, init] of calls) expect(JSON.stringify(init.headers)).toContain('tok');
  });
});
