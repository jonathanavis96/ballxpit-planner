// The only Worker code on the site: /download/ballxpit-helper.exe, joined from its parts (scripts/cf-output.mjs says
// why). The parts are piped through untouched, so it costs next to no CPU time.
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

export default {
  async fetch(req, env, ctx) {
    const url = new URL(req.url);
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
