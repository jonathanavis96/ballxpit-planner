// The private bug-report pages: /reports (the page) and /api/reports (the list and each report's file), for the owner only.
//
// Two locks, both needed:
// 1. Cloudflare Access stands in front of /reports and /api/reports on ballxpit.alldonesites.com (an Access application
//    on those two paths, one policy allowing one address, one-time PIN). Set up through the API, never in this repo.
// 2. This module checks Access's token itself, for the day Access is misconfigured or the Worker is reached another way
//    (workers.dev has no Access in front): Cf-Access-Jwt-Assertion (never the cookie), signed RS256 with the team's
//    keys, the right issuer and audience, in date, and its email the one allowed. Missing configuration refuses
//    everything. ACCESS_ISSUER, ACCESS_AUD and ADMIN_EMAIL are Worker secrets (kept through a deploy), so the address
//    is never in the repo, a commit or a log.
//
// Read-only: there is no write or delete route. Every word in a report came from someone's browser, so the page draws
// text with textContent only, and a report's file is always a download (never shown inline by the browser).
import { page } from './reports-page.mjs';
import { summary } from './usage-worker.mjs';

const JWT_HEADER = 'cf-access-jwt-assertion';
const LEEWAY = 60;        // seconds of clock difference allowed on exp and nbf
const KEYS_TTL = 3600e3;  // the team's keys are fetched again after an hour, or when a token names a key not seen
const KEY_RE = /^reports\/[0-9A-Za-z._-]{1,120}$/;
const NO_STORE = { 'Cache-Control': 'no-store, private' };
const SECURITY = {
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'no-referrer',
  'X-Frame-Options': 'DENY',
  'X-Robots-Tag': 'noindex, nofollow',
};

let keyCache = { issuer: '', at: 0, keys: new Map() };

function b64urlBytes(s) {
  const b = atob(s.replace(/-/g, '+').replace(/_/g, '/') + '='.repeat((4 - (s.length % 4)) % 4));
  return Uint8Array.from(b, (c) => c.charCodeAt(0));
}
const b64urlJson = (s) => JSON.parse(new TextDecoder().decode(b64urlBytes(s)));

async function keyFor(issuer, kid, fetcher) {
  const fresh = keyCache.issuer === issuer && Date.now() - keyCache.at < KEYS_TTL;
  if (fresh && keyCache.keys.has(kid)) return keyCache.keys.get(kid);
  // an unknown kid may be a rotated key: fetch again, but at most once a minute
  if (fresh && Date.now() - keyCache.at < 60e3) return null;
  const r = await fetcher(new URL('/cdn-cgi/access/certs', issuer).toString());
  if (!r.ok) throw new Error(`certs ${r.status}`);
  const { keys = [] } = await r.json();
  const map = new Map();
  for (const k of keys) {
    if (k.kty !== 'RSA' || !k.kid) continue;
    map.set(k.kid, await crypto.subtle.importKey('jwk', { kty: k.kty, n: k.n, e: k.e, alg: 'RS256', ext: true },
      { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['verify']));
  }
  keyCache = { issuer, at: Date.now(), keys: map };
  return map.get(kid) || null;
}

/** Why a request is refused, or null when it may pass. The reason goes to the log at most, never to the client. */
export async function refusal(req, env, fetcher = fetch) {
  const issuer = (env.ACCESS_ISSUER || '').trim().replace(/\/+$/, '');
  const audience = (env.ACCESS_AUD || '').trim();
  const allowed = (env.ADMIN_EMAIL || '').trim().toLowerCase();
  if (!issuer.startsWith('https://') || !audience || !allowed) return 'not configured';
  const token = req.headers.get(JWT_HEADER);
  if (!token) return 'no token';
  const parts = token.split('.');
  if (parts.length !== 3) return 'bad token: shape';
  let head, body;
  try { head = b64urlJson(parts[0]); body = b64urlJson(parts[1]); } catch { return 'bad token: encoding'; }
  if (head.alg !== 'RS256' || typeof head.kid !== 'string') return 'bad token: alg';
  let key;
  try { key = await keyFor(issuer, head.kid, fetcher); } catch (e) { return `keys: ${e.message}`; }
  if (!key) return 'bad token: unknown key';
  let ok = false;
  try {
    ok = await crypto.subtle.verify('RSASSA-PKCS1-v1_5', key, b64urlBytes(parts[2]),
      new TextEncoder().encode(`${parts[0]}.${parts[1]}`));
  } catch { ok = false; }
  if (!ok) return 'bad token: signature';
  const now = Math.floor(Date.now() / 1000);
  if (body.iss !== issuer) return 'bad token: issuer';
  const aud = Array.isArray(body.aud) ? body.aud : [body.aud];
  if (!aud.includes(audience)) return 'bad token: audience';
  if (typeof body.exp !== 'number' || body.exp + LEEWAY < now) return 'bad token: expired';
  if (typeof body.nbf === 'number' && body.nbf - LEEWAY > now) return 'bad token: not yet';
  // a service token or another identity may hold a valid token for this app if the policy ever widens: still no
  if (typeof body.email !== 'string' || body.email.trim().toLowerCase() !== allowed) return 'wrong identity';
  return null;
}

const json = (v, status = 200) => new Response(JSON.stringify(v), {
  status, headers: { 'Content-Type': 'application/json', ...NO_STORE, ...SECURITY },
});

/** One report's row for the page and the alert: the time from its key, the rest from its KV metadata. */
export function row(k) {
  const m = k.metadata || {};
  const t = /^reports\/(\d{8})T(\d{6})/.exec(k.name);
  const time = t ? `${t[1].slice(0, 4)}-${t[1].slice(4, 6)}-${t[1].slice(6)}T${t[2].slice(0, 2)}:${t[2].slice(2, 4)}:${t[2].slice(4)}Z` : null;
  return {
    key: k.name, time, helper: m.helper || null, kind: m.kind || null, job: m.job || null, line: m.line || null,
    bytes: typeof m.bytes === 'number' ? m.bytes : null, zip: (m.type || '').includes('zip') || k.name.endsWith('.zip'),
    test: m.test === true,
  };
}

async function list(env) {
  const out = [];
  let cursor;
  for (let i = 0; i < 20; i++) {   // 20 pages of 1000: far more than the free plan's 1 GB of reports holds
    const r = await env.BUGS.list({ prefix: 'reports/', limit: 1000, cursor });
    out.push(...r.keys.map(row));
    if (r.list_complete || !r.cursor) break;
    cursor = r.cursor;
  }
  out.sort((a, b) => (a.key < b.key ? 1 : a.key > b.key ? -1 : 0));   // newest first: the key starts with its time
  return out;
}

async function file(env, key) {
  if (!KEY_RE.test(key)) return json({ error: 'no such report' }, 404);
  const v = await env.BUGS.get(key, 'arrayBuffer');
  if (!v) return json({ error: 'no such report' }, 404);
  const name = key.slice('reports/'.length);
  return new Response(v, {
    headers: {
      // always a download: a report's bytes came from anyone, the browser must never render them on this origin
      'Content-Type': 'application/octet-stream',
      'Content-Disposition': `attachment; filename="${name}"`,
      'Content-Length': String(v.byteLength),
      ...NO_STORE, ...SECURITY,
    },
  });
}

export function isReportsPath(path) {
  return path === '/reports' || path.startsWith('/reports/') || path === '/api/reports' || path.startsWith('/api/reports/');
}

/** /reports and /api/reports: refused with a bare 403 unless Access's token checks out. */
export async function reports(req, env, fetcher = fetch) {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    return new Response(null, { status: 405, headers: { Allow: 'GET, HEAD', ...NO_STORE, ...SECURITY } });
  }
  const why = await refusal(req, env, fetcher);
  if (why) {
    console.log(`reports: refused (${why})`);
    return new Response('Forbidden', { status: 403, headers: { 'Content-Type': 'text/plain', ...NO_STORE, ...SECURITY } });
  }
  const url = new URL(req.url);
  const path = url.pathname.replace(/\/+$/, '') || '/';
  if (path === '/api/reports/usage') {   // the anonymous usage counts (scripts/usage-worker.mjs)
    if (!env.STATS) return json({ error: 'usage is not counted here' }, 503);
    return json(await summary(env.STATS));
  }
  if (!env.BUGS) return json({ error: 'reports are not kept here' }, 503);
  if (path === '/reports') {
    const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(16))));
    return new Response(page(nonce), {
      headers: {
        'Content-Type': 'text/html; charset=utf-8',
        'Content-Security-Policy': `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'nonce-${nonce}'; `
          + "img-src 'self' blob:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        ...NO_STORE, ...SECURITY,
      },
    });
  }
  if (path === '/api/reports') return json({ reports: await list(env) });
  if (path === '/api/reports/file') return file(env, url.searchParams.get('key') || '');
  return json({ error: 'not found' }, 404);
}

/** for the tests: forget the cached keys */
export function _resetKeys() { keyCache = { issuer: '', at: 0, keys: new Map() }; }
