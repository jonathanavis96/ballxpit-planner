// The helper's double-click link: #pair=<one-time code>[&port=N]. The page reads it, swaps the code for the token
// (POST /api/pair, no token sent) and keeps nothing of it in the address bar.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { HELPER_URL, helperBase, pairHelper, readPairLink, realHelper, updateLine, type HelperUpdate, updateNews } from './client';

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

describe('updateLine (the helper .exe updates itself)', () => {
  afterEach(() => vi.unstubAllGlobals());
  const u = (o: Partial<HelperUpdate> = {}): HelperUpdate => ({ version: '0.2.6', active: true, auto: true, phase: 'idle', latest: '0.2.6',
    available: null, staged: false, checked_at: 1, updated: null, failed: null, error: null, ...o });
  it('says nothing for an older helper or a run from source', () => {
    expect(updateLine(undefined)).toBeNull();
    expect(updateLine(u({ active: false }))).toBeNull();
  });
  it('names the version, an update and the switch', () => {
    expect(updateLine(u())).toBe('Helper v0.2.6, up to date.');
    expect(updateLine(u({ updated: { from: '0.2.5', to: '0.2.6', at: 1 } }))).toBe('Helper v0.2.6: updated to v0.2.6 (from v0.2.5).');
    expect(updateLine(u({ available: '0.2.7', staged: true }))).toContain('installs when no job runs');
    expect(updateLine(u({ available: '0.2.7', auto: false }))).toBe('Helper v0.2.6: update available, v0.2.7. Automatic updates are off.');
    expect(updateLine(u({ failed: { version: '0.2.7', at: 1, why: 'x' } }))).toContain('went back to v0.2.6');
    expect(updateLine(u({ phase: 'restarting', available: '0.2.7' }))).toContain('restarting as v0.2.7');
  });
  it('posts the switch to /api/update with the token', async () => {
    const calls: [string, RequestInit][] = [];
    vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => { calls.push([url, init]); return new Response(JSON.stringify(u({ auto: false })), { status: 200 }); }));
    const got = await realHelper('tok').update({ auto: false });
    expect(got.auto).toBe(false);
    expect(calls[0][0]).toBe(`${HELPER_URL}/api/update`);
    expect(calls[0][1].method).toBe('POST');
    expect(JSON.parse(String(calls[0][1].body))).toEqual({ auto: false });
    expect((calls[0][1].headers as Record<string, string>)['X-Helper-Token']).toBe('tok');
  });
});

describe('updateNews: "Helper updated to vX"', () => {
  const now = 1_800_000_000_000;
  const u = { version: '0.3.0', active: true, auto: true, phase: 'idle', latest: '0.3.0', available: null, staged: false,
    checked_at: 1, updated: { from: '0.2.9', to: '0.3.0', at: now / 1000 - 60 }, failed: null, error: null };
  it('names the version that just came in', () => { expect(updateNews(u, null, now)).toBe('0.3.0'); });
  it('says it once', () => { expect(updateNews(u, '0.3.0', now)).toBeNull(); });
  it('is not news after a day, from source, or without an update', () => {
    expect(updateNews({ ...u, updated: { ...u.updated, at: now / 1000 - 90000 } }, null, now)).toBeNull();
    expect(updateNews({ ...u, active: false }, null, now)).toBeNull();
    expect(updateNews({ ...u, updated: null }, null, now)).toBeNull();
    expect(updateNews(undefined, null, now)).toBeNull();
  });
});

describe('realHelper.cpu', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('reads the CPU use with the token', async () => {
    const fetch = vi.fn(async () => new Response(JSON.stringify({ percent: 87.5, cores: 16, at: 1796203124.5 }), { status: 200 }));
    vi.stubGlobal('fetch', fetch);
    await expect(realHelper('tok', helperBase(9001)).cpu()).resolves.toEqual({ percent: 87.5, cores: 16, at: 1796203124.5 });
    const [url, init] = fetch.mock.calls[0] as unknown as [string, RequestInit];
    expect(url).toBe('http://127.0.0.1:9001/api/cpu');
    expect(JSON.stringify(init.headers)).toContain('X-Helper-Token');
  });

  it('is null from an older helper (404), an unreadable answer or no helper', async () => {
    const h = realHelper('tok', helperBase(9001));
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ error: 'not found' }), { status: 404 })));
    await expect(h.cpu()).resolves.toBeNull();
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ percent: null, cores: 4, at: 1 }), { status: 200 })));
    await expect(h.cpu()).resolves.toBeNull();
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    await expect(h.cpu()).resolves.toBeNull();
  });
});
