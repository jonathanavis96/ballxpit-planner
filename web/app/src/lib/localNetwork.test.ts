// Chrome and Edge's Local Network Access rule blocks https://ballxpit.alldonesites.com from fetching the helper on
// 127.0.0.1 until the player allows it (console: "Permission was denied for this request to access the loopback
// address space"). The page says so before the first connect and, when the helper does not answer, names that cause
// and how to allow it again; Try again sends an unused pairing code once more.
import { afterEach, describe, expect, it, vi } from 'vitest';
import { beforeConnectHint, isChromium, isPublicPage, localNetworkState, offlineMessage } from './localNetwork';

const CHROME_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36';
const EDGE_UA = `${CHROME_UA} Edg/143.0.0.0`;
const FIREFOX_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0';
const site = { protocol: 'https:', hostname: 'ballxpit.alldonesites.com' };
const chrome = { ...site, userAgent: CHROME_UA };
const PLAIN = 'The helper is not answering on this PC. Start it (double-click ballxpit-helper.exe), then try again.';

describe('where the rule applies', () => {
  it('Chrome and Edge, not Firefox', () => {
    expect(isChromium({ userAgent: CHROME_UA })).toBe(true);
    expect(isChromium({ userAgent: EDGE_UA })).toBe(true);
    expect(isChromium({ userAgent: FIREFOX_UA })).toBe(false);
    expect(isChromium({ brands: [{ brand: 'Not A(Brand' }, { brand: 'Microsoft Edge' }] })).toBe(true);
  });
  it('a page from the internet, not one served from this PC', () => {
    expect(isPublicPage(site)).toBe(true);
    for (const hostname of ['localhost', '127.0.0.1', '[::1]', 'app.localhost']) expect(isPublicPage({ protocol: 'http:', hostname })).toBe(false);
  });
});

describe('localNetworkState', () => {
  it('asks under each name the permission has had, and says unknown when the browser knows none', async () => {
    const asked: string[] = [];
    const query = async ({ name }: { name: string }) => {
      asked.push(name);
      if (name !== 'local-network-access') throw new TypeError(`'${name}' is not a valid enum value`);
      return { state: 'denied' };
    };
    await expect(localNetworkState({ permissions: { query } })).resolves.toBe('denied');
    expect(asked).toEqual(['loopback-network', 'local-network-access']);
    await expect(localNetworkState({ permissions: { query: async () => { throw new TypeError('no'); } } })).resolves.toBe('unknown');
    await expect(localNetworkState({})).resolves.toBe('unknown');
  });
});

describe('the messages', () => {
  it('before the first connect: Chrome and Edge will ask, click Allow', () => {
    expect(beforeConnectHint('prompt', chrome)).toMatch(/Chrome and Edge will ask to let this site access other apps and services on this device: click Allow/);
    expect(beforeConnectHint('unknown', chrome)).toMatch(/click Allow/);
    expect(beforeConnectHint('denied', chrome)).toMatch(/Site settings and set "Local network access" to Allow, then double-click the helper again/);
    expect(beforeConnectHint('granted', chrome)).toBeNull();
    expect(beforeConnectHint('prompt', { ...site, userAgent: FIREFOX_UA })).toBeNull();
    expect(beforeConnectHint('prompt', { protocol: 'http:', hostname: 'localhost', userAgent: CHROME_UA })).toBeNull();
  });
  it('when the helper does not answer: the likely cause and how to allow it again', () => {
    const m = offlineMessage(PLAIN, 'prompt', chrome);
    expect(m).toMatch(/likely cause: Chrome or Edge asked to let this site access apps on this device and it was not allowed/);
    expect(m).toMatch(/press Try again and click Allow/);
    expect(m).toMatch(/Site settings and set "Local network access" to Allow, then press Try again/);
    expect(offlineMessage(PLAIN, 'denied', chrome)).toMatch(/blocking the page from reaching the helper.*Local network access/);
    // allowed already, or a browser without the rule: the helper is the likely cause, as before
    expect(offlineMessage(PLAIN, 'granted', chrome)).toBe(PLAIN);
    expect(offlineMessage(PLAIN, 'prompt', { ...site, userAgent: FIREFOX_UA })).toBe(PLAIN);
  });
});

vi.mock('../engine', () => ({ engine: { load: vi.fn(), evaluate: vi.fn(), econ: vi.fn(), search: vi.fn(), checkPlan: vi.fn() } }));

describe('the page, with the browser blocking 127.0.0.1', () => {
  afterEach(() => { vi.unstubAllGlobals(); vi.resetModules(); });

  it('a pairing link that could not reach the helper explains why, and Try again sends the same code', async () => {
    vi.stubGlobal('location', { hash: '', search: '', pathname: '/', ...site });
    vi.stubGlobal('navigator', { userAgent: CHROME_UA, permissions: { query: async () => ({ state: 'prompt' }) } });
    const fetch = vi.fn(async (_url: string, _init?: RequestInit): Promise<Response> => {
      throw new TypeError('Failed to fetch');
    });
    vi.stubGlobal('fetch', fetch);
    const S = await import('../state');

    await S.pairWithHelper('code123456', 9001);
    expect(S.helperError.value).toMatch(/likely cause: Chrome or Edge asked/);
    expect(S.helperOffline.value).toBe(true);

    // the player clicks Allow, then Try again: the same unused code goes to the same port
    fetch.mockImplementation(async (url: string) => new Response(JSON.stringify(
      url.endsWith('/api/pair') ? { token: 'tok' } : { version: '1', mode: 'local', game_running: false, save_path: 'x', save_mtime: 0, save_sha1: '', cloud_synced: null, backups: 0, job: null },
    ), { status: 200 }));
    await S.retryHelper();
    const pairs = fetch.mock.calls.filter(([u]) => String(u).endsWith('/api/pair'));
    expect(pairs.map(([u, init]) => [u, JSON.parse(String(init?.body)).code])).toEqual([
      ['http://127.0.0.1:9001/api/pair', 'code123456'], ['http://127.0.0.1:9001/api/pair', 'code123456'],
    ]);
    expect(S.helperError.value).toBeNull();
    expect(S.helperOffline.value).toBe(false);
    expect(S.helperStatus.value?.mode).toBe('local');
  });
});
