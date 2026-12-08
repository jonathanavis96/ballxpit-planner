// The private /reports routes (reports-worker.mjs) and the report metadata the Worker keeps (helper-worker.mjs).
// The Access check is production's code, given a key server of its own: there is no bypass to test instead.
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./helper-file.mjs', () => ({ FILE: { sha256: '0'.repeat(64), size: 1, parts: [{ path: '/download/parts/x-0.bin', size: 1 }] } }));
const { _resetKeys, refusal, reports, row } = await import('./reports-worker.mjs');
const { default: site, plainLine } = await import('./helper-worker.mjs');

const ISSUER = 'https://team.example.cloudflareaccess.com';
const AUD = 'a'.repeat(64);
const EMAIL = 'owner@example.com';
const ENV0 = { ACCESS_ISSUER: ISSUER, ACCESS_AUD: AUD, ADMIN_EMAIL: EMAIL };

const b64u = (bytes) => Buffer.from(bytes).toString('base64url');
async function keyPair(kid) {
  const k = await crypto.subtle.generateKey({ name: 'RSASSA-PKCS1-v1_5', modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: 'SHA-256' }, true, ['sign', 'verify']);
  const jwk = await crypto.subtle.exportKey('jwk', k.publicKey);
  return { kid, priv: k.privateKey, jwk: { kty: 'RSA', kid, n: jwk.n, e: jwk.e, alg: 'RS256', use: 'sig' } };
}
async function token(key, claims = {}, head = {}) {
  const now = Math.floor(Date.now() / 1000);
  const h = b64u(JSON.stringify({ alg: 'RS256', kid: key.kid, typ: 'JWT', ...head }));
  const p = b64u(JSON.stringify({ iss: ISSUER, aud: [AUD], email: EMAIL, iat: now, nbf: now, exp: now + 600, ...claims }));
  const sig = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', key.priv, new TextEncoder().encode(`${h}.${p}`));
  return `${h}.${p}.${b64u(new Uint8Array(sig))}`;
}

function kv(entries) {
  const m = new Map(entries.map(([k, v, meta]) => [k, { v, meta }]));
  return {
    m,
    async list({ prefix }) {
      return { keys: [...m].filter(([k]) => k.startsWith(prefix)).map(([name, x]) => ({ name, metadata: x.meta })), list_complete: true };
    },
    async get(k, type) {
      const x = m.get(k); if (!x) return null;
      if (type === 'arrayBuffer') return typeof x.v === 'string' ? new TextEncoder().encode(x.v).buffer : x.v;
      return typeof x.v === 'string' ? x.v : null;
    },
    async put(k, v, o = {}) { m.set(k, { v, meta: o.metadata }); },
  };
}

let good, other, certs, fetches;
const fetcher = async (u) => { fetches++; expect(u).toBe(`${ISSUER}/cdn-cgi/access/certs`); return new Response(JSON.stringify({ keys: certs })); };
const get = (path, tok, init = {}) => new Request(`https://ballxpit.alldonesites.com${path}`, {
  ...init, headers: { ...(tok ? { 'Cf-Access-Jwt-Assertion': tok } : {}), ...(init.headers || {}) },
});

beforeEach(async () => {
  _resetKeys(); fetches = 0;
  good ??= await keyPair('k1');
  other ??= await keyPair('k2');
  certs = [good.jwk];
});

describe('the Access check', () => {
  it('passes the one allowed identity, any case', async () => {
    expect(await refusal(get('/reports', await token(good)), ENV0, fetcher)).toBe(null);
    expect(await refusal(get('/reports', await token(good, { email: 'Owner@Example.com' })), ENV0, fetcher)).toBe(null);
    expect(fetches).toBe(1);   // the keys are cached
  });

  it('refuses everything without its configuration', async () => {
    const t = await token(good);
    for (const drop of ['ACCESS_ISSUER', 'ACCESS_AUD', 'ADMIN_EMAIL']) {
      expect(await refusal(get('/reports', t), { ...ENV0, [drop]: '' }, fetcher)).toBe('not configured');
    }
  });

  it('refuses a missing, forged, foreign, stale or other-identity token', async () => {
    const env = ENV0;
    expect(await refusal(get('/reports'), env, fetcher)).toBe('no token');
    expect(await refusal(get('/reports', 'x.y.z'), env, fetcher)).toMatch(/^bad token/);
    expect(await refusal(get('/reports', await token(other)), env, fetcher)).toBe('bad token: unknown key');
    expect(await refusal(get('/reports', await token(other, {}, { kid: 'k1' })), env, fetcher)).toBe('bad token: signature');
    expect(await refusal(get('/reports', await token(good, { aud: ['b'.repeat(64)] })), env, fetcher)).toBe('bad token: audience');
    expect(await refusal(get('/reports', await token(good, { iss: 'https://evil.example' })), env, fetcher)).toBe('bad token: issuer');
    expect(await refusal(get('/reports', await token(good, { exp: Math.floor(Date.now() / 1000) - 3600 })), env, fetcher)).toBe('bad token: expired');
    expect(await refusal(get('/reports', await token(good, { email: 'someone@example.com' })), env, fetcher)).toBe('wrong identity');
    expect(await refusal(get('/reports', await token(good, { email: undefined })), env, fetcher)).toBe('wrong identity');
    expect(await refusal(get('/reports', await token(good, {}, { alg: 'HS256' })), env, fetcher)).toBe('bad token: alg');
    // the cookie alone is never enough
    expect(await refusal(get('/reports', null, { headers: { Cookie: `CF_Authorization=${await token(good)}` } }), env, fetcher)).toBe('no token');
  });

  it('a rotated key is fetched again', async () => {
    expect(await refusal(get('/reports', await token(good)), ENV0, fetcher)).toBe(null);
    certs = [good.jwk, other.jwk];
    vi.useFakeTimers({ now: Date.now() + 61e3, toFake: ['Date'] });
    try { expect(await refusal(get('/reports', await token(other)), ENV0, fetcher)).toBe(null); } finally { vi.useRealTimers(); }
    expect(fetches).toBe(2);
  });
});

describe('/reports and /api/reports', () => {
  const zip = new Uint8Array([0x50, 0x4b, 3, 4, 1, 2, 3]).buffer;
  const bugs = () => kv([
    ['reports/20261204T150000-aaaa1111-j1.zip', zip, { type: 'application/zip', job: 'j1', helper: '0.2.25', bytes: 7, kind: 'harvest', line: 'The harvest stopped.' }],
    ['reports/20261204T160000-bbbb2222.json', '{"line":"x"}', { type: 'application/json', job: '', helper: '', bytes: 12, kind: '', line: 'x', test: true }],
    ['limit/day/2026-12-04', '2', undefined],
  ]);

  it('without a good token every route is a bare 403, the page too', async () => {
    const env = { ...ENV0, BUGS: bugs() };
    for (const p of ['/reports', '/reports/', '/api/reports', '/api/reports/file?key=reports/20261204T160000-bbbb2222.json']) {
      const r = await reports(get(p, await token(other, {}, { kid: 'k1' })), env, fetcher);
      expect(r.status).toBe(403);
      expect(await r.text()).toBe('Forbidden');
    }
    const r = await reports(get('/reports'), { BUGS: bugs() }, fetcher);
    expect(r.status).toBe(403);
  });

  it('the page, with a nonce CSP and no caching', async () => {
    const r = await reports(get('/reports', await token(good)), { ...ENV0, BUGS: bugs() }, fetcher);
    expect(r.status).toBe(200);
    const csp = r.headers.get('Content-Security-Policy');
    const nonce = /'nonce-([^']+)'/.exec(csp)[1];
    const html = await r.text();
    expect(html).toContain(`<script nonce="${nonce}">`);
    expect(html).not.toContain('innerHTML');
    expect(r.headers.get('Cache-Control')).toMatch(/no-store/);
    expect(csp).toContain("frame-ancestors 'none'");
  });

  it('lists reports newest first with their facts, no counters', async () => {
    const r = await reports(get('/api/reports', await token(good)), { ...ENV0, BUGS: bugs() }, fetcher);
    const { reports: list } = await r.json();
    expect(list.map((x) => x.key)).toEqual(['reports/20261204T160000-bbbb2222.json', 'reports/20261204T150000-aaaa1111-j1.zip']);
    expect(list[1]).toMatchObject({ time: '2026-12-04T15:00:00Z', helper: '0.2.25', kind: 'harvest', job: 'j1', line: 'The harvest stopped.', zip: true, test: false });
    expect(list[0]).toMatchObject({ zip: false, test: true, helper: null, kind: null });
  });

  it("a report's file is always a download, and only a report's", async () => {
    const env = { ...ENV0, BUGS: bugs() };
    const t = await token(good);
    const r = await reports(get('/api/reports/file?key=reports/20261204T150000-aaaa1111-j1.zip', t), env, fetcher);
    expect(r.status).toBe(200);
    expect(r.headers.get('Content-Type')).toBe('application/octet-stream');
    expect(r.headers.get('Content-Disposition')).toBe('attachment; filename="20261204T150000-aaaa1111-j1.zip"');
    expect(new Uint8Array(await r.arrayBuffer())[0]).toBe(0x50);
    for (const k of ['limit/day/2026-12-04', 'reports/../limit/day/2026-12-04', 'reports/a"b', 'reports/missing.zip']) {
      expect((await reports(get(`/api/reports/file?key=${encodeURIComponent(k)}`, t), env, fetcher)).status).toBe(404);
    }
  });

  it('the usage counts: refused without a good token, served with one, 503 without their store', async () => {
    const STATS = { prepare: (sql) => ({ bind() { return this; }, sql }), async batch(sts) { return sts.map(() => ({ results: [] })); } };
    expect((await reports(get('/api/reports/usage'), { ...ENV0, STATS }, fetcher)).status).toBe(403);
    const r = await reports(get('/api/reports/usage', await token(good)), { ...ENV0, STATS }, fetcher);
    expect(r.status).toBe(200);
    expect(r.headers.get('Cache-Control')).toMatch(/no-store/);
    expect(await r.json()).toMatchObject({ installs: [], days: [], totals: [] });
    // the usage counts do not need the bug reports' store, nor the other way round
    expect((await reports(get('/api/reports/usage', await token(good)), ENV0, fetcher)).status).toBe(503);
  });

  it('reads only: any other method is refused', async () => {
    const r = await reports(get('/api/reports', await token(good), { method: 'DELETE' }), { ...ENV0, BUGS: bugs() }, fetcher);
    expect(r.status).toBe(405);
  });

  it('row: a key without a time still lists', () => {
    expect(row({ name: 'reports/odd.json' })).toMatchObject({ time: null, line: null, zip: false });
  });
});

describe('Report a bug keeps the kind and the plain line', () => {
  it('stores them in the metadata, and the test mark when asked', async () => {
    const BUGS = kv([]);
    const req = new Request('https://ballxpit.alldonesites.com/api/bug-report', {
      method: 'POST', body: '{"line":"x"}',
      headers: { 'Content-Type': 'application/json', 'Content-Length': '12', 'X-Report-Job': 'j9', 'X-Report-Helper': '0.2.26',
        'X-Report-Kind': 'harvest', 'X-Report-Line': encodeURIComponent('The game did not\nload — try again'), 'X-Report-Test': '1',
        'CF-Connecting-IP': '203.0.113.7' },
    });
    const r = await site.fetch(req, { BUGS }, { waitUntil() {} });
    expect(r.status).toBe(201);
    const [key, { meta }] = [...BUGS.m].find(([k]) => k.startsWith('reports/'));
    expect(key).toMatch(/^reports\/\d{8}T\d{6}-[0-9a-f]{8}-j9\.json$/);
    expect(meta).toEqual({ type: 'application/json', job: 'j9', helper: '0.2.26', bytes: 12, kind: 'harvest', line: 'The game did not load — try again', test: true });
    expect(new TextEncoder().encode(JSON.stringify(meta)).length).toBeLessThan(1024);
  });

  it('plainLine: one line, bounded, never throws', () => {
    expect(plainLine(null)).toBe('');
    expect(plainLine('%E0%A4%A')).toBe('%E0%A4%A');
    expect(plainLine(encodeURIComponent('a b\tc'))).toBe('a b c');
    expect(plainLine(encodeURIComponent('‮evil​ ⁦x⁩'))).toBe('evil x');
    const emoji = plainLine(encodeURIComponent('a'.repeat(198) + '\u{1F600}\u{1F600}\u{1F600}'));
    expect(Array.from(emoji).length).toBe(200);
    expect(emoji.endsWith('\u{1F600}…')).toBe(true);   // never half an emoji
    const long = plainLine(encodeURIComponent('é'.repeat(500)));
    expect(long.length).toBe(200);
    expect(new TextEncoder().encode(long).length).toBeLessThan(700);
  });

  it('the /reports routes go through the Worker, refused without Access', async () => {
    const r = await site.fetch(get('/api/reports'), { BUGS: kv([]) }, { waitUntil() {} });
    expect(r.status).toBe(403);
  });
});
