// Anonymous usage counts: how many helpers are installed and how much they are used (searches, harvests, layouts
// applied), how often the site is visited and the helper downloaded. Kept in the D1 database ballxpit-stats (binding
// STATS) and shown only to the owner, on the private /reports page (scripts/reports-worker.mjs, behind Cloudflare
// Access).
//
//   POST /api/usage  {src, id, kind, v?, d?}   one event; 204 when kept, 400 bad, 413 too big, 429 a limit, 503 no store
//   (and from scripts/helper-worker.mjs: one 'download' event per GET of the helper .exe)
//
// What is kept, and nothing else: the time, the source ('helper' or 'site'), the install's random id (a helper makes one
// on its first run and keeps it in its config: helper/usage.py; the site one in the browser's localStorage), the event's
// kind, the helper's version, and a few small values (a search's seconds, aim and frame rate; whether a harvest was the
// auto-harvest's). No name, no e-mail, no IP address, no request headers, no save or town. A player turns the helper's
// counts off with "usage_stats": false in its config.json.
//
// The write budget. D1's free plan allows 100,000 rows written a day across the whole Cloudflare account, which other
// projects share; past it every query on every database fails until 00:00 UTC. An event writes 2 rows (the row and its
// one index), so the caps below hold this store under DAY_MOST x 2 = 4,000 rows a day whatever anyone sends. The limits
// and the insert are ONE statement (INSERT ... SELECT ... WHERE counts < caps): D1 runs a statement atomically, so two
// requests at once cannot both pass a count with room for one. A stranger making up ids can use up a day's count (the
// stats then stop for that day); they cannot spend the account's budget.

export const DAY_MOST = 2000;                              // events from everyone in a UTC day
export const ID_MOST = { helper: 300, site: 40 };          // events from one id in a UTC day (a harvest every 10 min is 144)
export const DOWNLOADS_MOST = 300;                         // helper downloads counted a UTC day (counted with id NULL)
const MAX_BODY = 2048;
const KINDS = {
  helper: new Set(['install', 'start', 'search', 'harvest', 'apply']),
  site: new Set(['visit', 'search']),
};
const ID_RE = /^[0-9a-f]{32}$/;
const VERSION_RE = /^[0-9A-Za-z.+-]{1,24}$/;
const KEY_RE = /^[a-z]{1,12}$/;
const WORD_RE = /^[0-9A-Za-z._-]{1,24}$/;
const NO_STORE = { 'Cache-Control': 'no-store' };

export const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS events (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, day TEXT NOT NULL, src TEXT NOT NULL,
     install TEXT, kind TEXT NOT NULL, version TEXT, data TEXT)`,
  'CREATE INDEX IF NOT EXISTS events_day_install ON events (day, install)',
  // the owner's names for installs (scripts/usage-db.sh label ID NAME): set by hand, never by a request
  'CREATE TABLE IF NOT EXISTS labels (install TEXT PRIMARY KEY, label TEXT NOT NULL)',
];

/** The event's small values, checked: at most 8 keys of a-z, each a boolean, a finite number (2 decimals) or a short
 *  plain word. null when anything else is there (the event is refused, never half kept). */
export function cleanData(d) {
  if (d == null) return {};
  if (typeof d !== 'object' || Array.isArray(d)) return null;
  const keys = Object.keys(d);
  if (keys.length > 8) return null;
  const out = {};
  for (const k of keys) {
    const v = d[k];
    if (!KEY_RE.test(k)) return null;
    if (typeof v === 'boolean') out[k] = v;
    else if (typeof v === 'number' && Number.isFinite(v) && Math.abs(v) < 1e9) out[k] = Math.round(v * 100) / 100;
    else if (typeof v === 'string' && WORD_RE.test(v)) out[k] = v;
    else if (v !== null) return null;
  }
  return out;
}

/** {src, id, kind, version, data} of a request body, or a string saying why not. */
export function parseEvent(body) {
  if (!body || typeof body !== 'object' || Array.isArray(body)) return 'not an object';
  const { src, id, kind, v, d } = body;
  if (!Object.hasOwn(KINDS, src)) return 'src';
  if (typeof id !== 'string' || !ID_RE.test(id)) return 'id';
  if (!KINDS[src].has(kind)) return 'kind';
  if (v != null && (typeof v !== 'string' || !VERSION_RE.test(v))) return 'v';
  const data = cleanData(d);
  if (!data) return 'd';
  return { src, id, kind, version: v ?? null, data };
}

const INSERT = `INSERT INTO events (at, day, src, install, kind, version, data)
  SELECT ?1, ?2, ?3, ?4, ?5, ?6, ?7
  WHERE (SELECT COUNT(*) FROM events WHERE day = ?2 AND install IS ?4) < ?8
    AND (SELECT COUNT(*) FROM events WHERE day = ?2) < ?9`;

/** Keeps one event under the caps; true when it was written. */
export async function keep(db, e, now = new Date()) {
  const at = now.toISOString().replace(/\.\d+Z$/, 'Z');
  const most = e.id == null ? DOWNLOADS_MOST : ID_MOST[e.src];
  const r = await db.prepare(INSERT).bind(at, at.slice(0, 10), e.src, e.id ?? null, e.kind, e.version ?? null,
    Object.keys(e.data || {}).length ? JSON.stringify(e.data) : null, most, DAY_MOST).run();
  return (r?.meta?.changes ?? 0) > 0;
}

/** POST /api/usage */
export async function usage(req, env) {
  if (req.method !== 'POST') return new Response(null, { status: 405, headers: { Allow: 'POST', ...NO_STORE } });
  if (!env.STATS) return new Response(null, { status: 503, headers: NO_STORE });
  const len = Number(req.headers.get('Content-Length') || 0);
  if (len > MAX_BODY) return new Response(null, { status: 413, headers: NO_STORE });
  const text = await req.text();
  if (text.length > MAX_BODY) return new Response(null, { status: 413, headers: NO_STORE });
  let body;
  try { body = JSON.parse(text); } catch { return new Response(null, { status: 400, headers: NO_STORE }); }
  const e = parseEvent(body);
  if (typeof e === 'string') return new Response(null, { status: 400, headers: NO_STORE });
  let ok;
  try { ok = await keep(env.STATS, e); } catch (err) {
    console.log(`usage: ${err.message}`);
    return new Response(null, { status: 503, headers: NO_STORE });
  }
  return new Response(null, { status: ok ? 204 : 429, headers: NO_STORE });
}

// the deploy's own live check (scripts/deploy-site-live-check.sh) fetches the .exe twice a deploy: not a download
export const CHECK_AGENT = 'ballxpit-live-check';

/** One download of the helper .exe: the helper's own self-update (its User-Agent says ballxpit-helper/) or anyone else
 *  but the deploy's live check. */
export async function countDownload(req, env) {
  if (!env.STATS) return;
  const ua = req.headers.get('User-Agent') || '';
  if (ua.startsWith(CHECK_AGENT)) return;
  const m = /^ballxpit-helper\/([0-9A-Za-z.+-]{1,24})/.exec(ua);
  try {
    await keep(env.STATS, { src: 'site', id: null, kind: 'download', version: m ? m[1] : null, data: { update: !!m } });
  } catch (err) { console.log(`usage: download not counted (${err.message})`); }
}

/** The owner's numbers for /reports: every helper install, the last 60 days by kind, and all-time totals. */
export async function summary(db, now = new Date()) {
  const since = new Date(now.getTime() - 60 * 86400e3).toISOString().slice(0, 10);
  const [installs, versions, days, totals] = await db.batch([
    db.prepare(`SELECT e.install AS id, MIN(e.at) AS first, MAX(e.at) AS last, COUNT(*) AS events,
        SUM(e.kind = 'start') AS starts, SUM(e.kind = 'search') AS searches,
        ROUND(SUM(CASE WHEN e.kind = 'search' THEN json_extract(e.data, '$.secs') END)) AS searchSecs,
        SUM(e.kind = 'harvest') AS harvests, SUM(e.kind = 'harvest' AND json_extract(e.data, '$.auto') = 1) AS autoHarvests,
        SUM(e.kind = 'apply') AS applies, l.label AS label
      FROM events e LEFT JOIN labels l ON l.install = e.install
      WHERE e.src = 'helper' AND e.install IS NOT NULL GROUP BY e.install ORDER BY last DESC LIMIT 500`),
    // SQLite: a bare column beside MAX() comes from the row holding the maximum, so this is each install's last version
    db.prepare(`SELECT install AS id, MAX(seq) AS seq, version, json_extract(data, '$.mode') AS mode FROM events
      WHERE src = 'helper' AND kind = 'start' AND install IS NOT NULL GROUP BY install`),
    db.prepare(`SELECT day, src, kind, COUNT(*) AS n, COUNT(DISTINCT install) AS ids,
        SUM(json_extract(data, '$.auto') = 1) AS auto, SUM(json_extract(data, '$.update') = 1) AS updates
      FROM events WHERE day >= ?1 GROUP BY day, src, kind ORDER BY day DESC`).bind(since),
    db.prepare(`SELECT src, kind, COUNT(*) AS n, COUNT(DISTINCT install) AS ids,
        SUM(json_extract(data, '$.auto') = 1) AS auto, SUM(json_extract(data, '$.update') = 1) AS updates
      FROM events GROUP BY src, kind`),
  ]);
  const ver = new Map((versions.results || []).map((r) => [r.id, r]));
  return {
    installs: (installs.results || []).map((r) => ({ ...r, version: ver.get(r.id)?.version ?? null, mode: ver.get(r.id)?.mode ?? null })),
    days: days.results || [],
    totals: totals.results || [],
    dayMost: DAY_MOST,
  };
}
