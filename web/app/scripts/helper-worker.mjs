// The only Worker code on the site: /download/ballxpit-helper.exe, joined from its parts (scripts/cf-output.mjs says
// why), and POST /api/bug-report (below). The parts are piped through untouched, so it costs next to no CPU time.
// It also answers every request no asset matches (Cloudflare runs the Worker for those; a real asset runs no code).
// public/_headers matches on the path alone, so without this a missing /assets/ file was a 404 browsers kept for a year.
import { FILE } from './helper-file.mjs';

const HEADERS = {
  'Content-Type': 'application/vnd.microsoft.portable-executable',
  'Content-Disposition': 'attachment; filename="ballxpit-helper.exe"',
  // no-transform: the edge must not compress it, the size the helper checks is the file's own
  'Cache-Control': 'public, max-age=300, must-revalidate, no-transform',
  'X-Content-Type-Options': 'nosniff',
  'Referrer-Policy': 'strict-origin-when-cross-origin',
  ETag: `"${FILE.sha256}"`,
};

// An answer that is not the file (a 404, a 405) is never kept.
async function asset(req, env) {
  const r = await env.ASSETS.fetch(req);
  if (r.ok || r.status === 304) return r;
  const out = new Response(r.body, r);
  out.headers.set('Cache-Control', 'no-store');
  return out;
}

async function part(env, url, p) {
  const r = await env.ASSETS.fetch(new Request(new URL(p.path, url)));
  if (r.status !== 200 || !r.body) throw new Error(`${p.path}: ${r.status}`);
  return r.body;
}

// Report a bug (the site's error lines, src/lib/bugReport.ts): the helper's zip of one job (its record, log and frames, user
// folder names taken out) or a small JSON, kept in the KV namespace BUGS for us to read (scripts/bug-reports.sh).
// No login; nothing is ever served back. Only a zip or JSON, at most MAX_REPORT bytes.
const MAX_REPORT = 24 * 1024 * 1024;   // a KV value holds 25 MiB at most
const PER_HOUR = 10;    // reports from one address an hour (the address is hashed for the count, never kept)
const PER_DAY = 200;    // reports from everyone a day: KV's free plan writes 1000 values a day

// one more against a limit, false when it is reached. Best effort: KV refuses a second write to one key within a second
// (two players reporting at once, Codex #222), and a count that could not be written never loses the report itself
// (each report has its own key); the counts are near enough for a limit on bug reports
// A burst that slips past the counts is still bounded by the free plan itself: 1000 KV writes a day, 24 MiB a report,
// 1 GB in all (security review, #222: an atomic limiter would need a Durable Object, more than bug reports need)
async function counted(env, key, most, ttl) {
  let n = 0;
  try { n = Number(await env.BUGS.get(key)) || 0; } catch { return false; }   // a count that cannot be read fails closed
  if (n >= most) return false;
  try { await env.BUGS.put(key, String(n + 1), { expirationTtl: ttl }); } catch { /* counted next time */ }
  return true;
}

async function addressKey(req) {
  const ip = req.headers.get('CF-Connecting-IP') || 'unknown';
  const hour = new Date().toISOString().slice(0, 13);
  const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(`${ip}|${hour}|ballxpit-bug-report`));
  return `limit/ip/${[...new Uint8Array(d)].slice(0, 12).map((b) => b.toString(16).padStart(2, '0')).join('')}`;
}
const NO_STORE = { 'Cache-Control': 'no-store', 'Content-Type': 'application/json' };

async function bugReport(req, env) {
  if (req.method !== 'POST') return new Response(null, { status: 405, headers: { Allow: 'POST', 'Cache-Control': 'no-store' } });
  if (!env.BUGS) return new Response(JSON.stringify({ error: 'reports are not kept here' }), { status: 503, headers: NO_STORE });
  const type = (req.headers.get('Content-Type') || '').split(';')[0].trim();
  if (type !== 'application/zip' && type !== 'application/json') {
    return new Response(JSON.stringify({ error: 'a zip or JSON only' }), { status: 415, headers: NO_STORE });
  }
  const len = Number(req.headers.get('Content-Length') || 0);
  if (len > MAX_REPORT) return new Response(JSON.stringify({ error: 'too big' }), { status: 413, headers: NO_STORE });
  // the address's limit first, so one address over it never uses up everyone's day; both before the body is read.
  // KV counts are not atomic, so a burst can pass a few over: fine for bug reports (the byte cap holds regardless)
  if (!(await counted(env, await addressKey(req), PER_HOUR, 3600))
      || !(await counted(env, `limit/day/${new Date().toISOString().slice(0, 10)}`, PER_DAY, 2 * 86400))) {
    return new Response(JSON.stringify({ error: 'too many reports: try again later' }), { status: 429, headers: NO_STORE });
  }
  const body = await req.arrayBuffer();
  if (!body.byteLength || body.byteLength > MAX_REPORT) {
    return new Response(JSON.stringify({ error: body.byteLength ? 'too big' : 'empty' }), { status: body.byteLength ? 413 : 400, headers: NO_STORE });
  }
  const head = new Uint8Array(body, 0, Math.min(2, body.byteLength));
  if (type === 'application/zip' && !(head[0] === 0x50 && head[1] === 0x4b)) {
    return new Response(JSON.stringify({ error: 'not a zip' }), { status: 400, headers: NO_STORE });
  }
  const clean = (v, n) => (v || '').replace(/[^0-9A-Za-z._-]/g, '').slice(0, n);
  const now = new Date().toISOString().replace(/[-:]/g, '').replace(/\..*/, '');
  const id = `${now}-${crypto.randomUUID().slice(0, 8)}`;
  const job = clean(req.headers.get('X-Report-Job'), 64);
  const key = `reports/${id}${job ? '-' + job : ''}.${type === 'application/zip' ? 'zip' : 'json'}`;
  await env.BUGS.put(key, body, { metadata: { type, job, helper: clean(req.headers.get('X-Report-Helper'), 32), bytes: body.byteLength } });
  return new Response(JSON.stringify({ id }), { status: 201, headers: NO_STORE });
}

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
    if (url.pathname === '/api/bug-report') return bugReport(req, env);
    if (url.pathname !== '/download/ballxpit-helper.exe') return asset(req, env);
    if (req.method !== 'GET' && req.method !== 'HEAD') return new Response(null, { status: 405, headers: { Allow: 'GET, HEAD', 'Cache-Control': 'no-store' } });
    const tags = (req.headers.get('If-None-Match') || '').split(',').map((t) => t.trim().replace(/^W\//, ''));
    if (tags.includes(HEADERS.ETag)) return new Response(null, { status: 304, headers: HEADERS });
    const length = { ...HEADERS, 'Content-Length': String(FILE.size) };
    if (req.method === 'HEAD') return new Response(null, { headers: length });
    let first;
    try {
      first = await part(env, url, FILE.parts[0]); // a missing first part is an error answer, not half a file
    } catch (e) {
      return new Response(`the helper download is not available (${e.message})`, { status: 502, headers: { 'Cache-Control': 'no-store' } });
    }
    const { readable, writable } = new FixedLengthStream(FILE.size);
    ctx.waitUntil((async () => {
      try {
        for (let i = 0; i < FILE.parts.length; i++) {
          await (i ? await part(env, url, FILE.parts[i]) : first).pipeTo(writable, { preventClose: true });
        }
        await writable.close();
      } catch (e) {
        await writable.abort(e).catch(() => {}); // the download ends short of its Content-Length, so it fails visibly
      }
    })());
    return new Response(readable, { headers: length });
  },
};
