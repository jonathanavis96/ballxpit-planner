// The shared layout library (helper/library.py): every helper's best searched layouts, kept in the D1 database
// ballxpit-layouts (binding LIB), so a search can start some of its seeds from the layouts other players found for towns
// like theirs. 7 Dec 21:1x: no opt-in, on by default; the site's privacy note says so.
//
//   POST /api/library        one searched layout: {v: 1, sig, frame_dt, aim, goal, value, layout, launch, helper, client}
//                            -> {ok, best} (201), or {error} (4xx)
//   POST /api/library/near   {v: 1, sig, frame_dt, aim, k} -> {layouts: [{dist, value, frame_dt, aim, layout, launch}]}
//
// A town is its signature (helper/library.py signature: building types with counts and levels, the plots bought) and
// nothing else; a layout is building types, levels and positions, a launch and a score. No names, no paths, no save; the
// only id is the helper's anonymous random one (`client`), kept so one helper cannot fill a town's list alone. The
// address is hashed (with the hour) for the rate limit and never stored.
//
// Kept: the best KEEP layouts of each town signature, frame time and aim (scores are only comparable there), at most
// PER_CLIENT of them from one helper; an identical layout is kept once. A stored score is the uploader's word: a search
// that starts from a layout scores it on its own town again before it can be picked, so a false score costs a seed at
// most, never a worse plan (and the launch is checked to the game's own limits here and again by the helper and the
// engine). What a false score can do is push honest layouts of one signature off its list; the hourly limit per address
// bounds how fast, and every honest search of that town puts its own best back.
//
// Nearest: towns are ranked by the L1 distance of their signatures. The candidates are the CANDIDATES towns whose total
// (the sum of the signature) is closest to this one's, from an index (|total difference| is a lower bound of the
// distance, so a town far in total is never near); their distances are computed here.

const MAX_BODY = 512 * 1024;   // bytes of one upload (a town of 4000 buildings is ~250 KB)
const MAX_BUILDINGS = 4000;
const MAX_FEATURES = 600;
const KEEP = 8;                // layouts kept per town signature, frame time and aim
const PER_CLIENT = 3;          // of those, from one helper
const CANDIDATES = 100;        // towns each side of this one's total that are measured
const K_MOST = 8;              // layouts one near query returns at most
const ROWS_MOST = 2000;        // stored rows a near query weighs at most (scores and keys only; bodies only of its picks)
const UP_PER_HOUR = 30;        // uploads from one address an hour
const NEAR_PER_HOUR = 120;     // near queries from one address an hour
const UP_PER_DAY = 20000;      // uploads from everyone a day (D1's free plan writes 100,000 rows a day; one upload ~5)
const TYPE_RE = /^[A-Za-z0-9_]{1,48}$/;
const FEATURE_RE = /^(?:[cl]:[A-Za-z0-9_]{1,48}|p:-?\d{1,3},-?\d{1,3})$/;
const HEADERS = { 'Content-Type': 'application/json', 'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff' };

const answer = (v, status = 200) => new Response(JSON.stringify(v), { status, headers: HEADERS });
const fin = (v) => typeof v === 'number' && Number.isFinite(v);
const int = (v, lo, hi) => Number.isInteger(v) && v >= lo && v <= hi;

export const SCHEMA = [
  `CREATE TABLE IF NOT EXISTS towns (sig TEXT PRIMARY KEY, total REAL NOT NULL, features TEXT NOT NULL, updated INTEGER NOT NULL)`,
  `CREATE INDEX IF NOT EXISTS towns_total ON towns(total)`,
  `CREATE TABLE IF NOT EXISTS layouts (id INTEGER PRIMARY KEY, sig TEXT NOT NULL, fdt REAL NOT NULL, aim TEXT NOT NULL,
     goal TEXT NOT NULL, value REAL NOT NULL, lhash TEXT NOT NULL, client TEXT NOT NULL, helper TEXT NOT NULL,
     created INTEGER NOT NULL, body TEXT NOT NULL)`,
  `CREATE UNIQUE INDEX IF NOT EXISTS layouts_once ON layouts(sig, fdt, aim, lhash)`,
  `CREATE INDEX IF NOT EXISTS layouts_best ON layouts(sig, fdt, aim, value DESC)`,
  `CREATE TABLE IF NOT EXISTS limits (k TEXT PRIMARY KEY, n INTEGER NOT NULL, exp INTEGER NOT NULL)`,
];

async function sha(s) {
  const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

/** A signature as sent, checked and made canonical ({feature: value} sorted, values to 3 places), or null. */
export function cleanSig(sig) {
  if (!sig || typeof sig !== 'object' || Array.isArray(sig)) return null;
  const keys = Object.keys(sig);
  if (!keys.length || keys.length > MAX_FEATURES) return null;
  const out = {};
  for (const k of keys.sort()) {
    const v = sig[k];
    if (!FEATURE_RE.test(k) || !fin(v) || v < 0 || v > 1e6) return null;
    out[k] = Math.round(v * 1000) / 1000;
  }
  return keys.some((k) => k.startsWith('c:')) ? out : null;
}

export const total = (sig) => Object.values(sig).reduce((a, b) => a + b, 0);

/** L1 distance of two signatures (0: the same buildings, levels and plots). */
export function distance(a, b) {
  let d = 0;
  for (const k in a) d += Math.abs(a[k] - (b[k] || 0));
  for (const k in b) if (!(k in a)) d += b[k];
  return Math.round(d * 1000) / 1000;
}

// the frame time as stored and matched: seconds rounded to 6 places, 0 when unknown
const fdtOf = (v) => (fin(v) && v > 0 && v <= 1 ? Math.round(v * 1e6) / 1e6 : 0);
const word = (v) => (typeof v === 'string' && /^[A-Za-z0-9_-]{1,24}$/.test(v) ? v : '');

/** A launch as the engine reads it (engine-rs town.rs Launch), only its x, aim and worker order: x a finite world x on
 * the bottom row, aim a unit vector at 20-160 degrees (the game's clamp), order up to 40 character types. Else null. */
export function cleanLaunch(l) {
  if (!l || typeof l !== 'object' || Array.isArray(l)) return null;
  const { x, aim, order } = l;
  if (!fin(x) || x < -10 || x > 100 || !Array.isArray(aim) || aim.length !== 2 || !aim.every(fin)) return null;
  const len = Math.hypot(aim[0], aim[1]);
  const deg = (Math.atan2(aim[1], aim[0]) * 180) / Math.PI;
  if (Math.abs(len - 1) > 0.01 || deg < 19.99 || deg > 160.01) return null;
  if (order != null && (!Array.isArray(order) || order.length > 40 || !order.every((c) => typeof c === 'string' && TYPE_RE.test(c)))) return null;
  return { x, aim: [aim[0], aim[1]], ...(order ? { order: [...order] } : {}) };
}

/** An upload checked: {sig, fdt, aim, goal, value, layout, launch, helper, client} or {error}. */
export function cleanUpload(b) {
  if (!b || typeof b !== 'object' || b.v !== 1) return { error: 'version 1 only' };
  const sig = cleanSig(b.sig);
  if (!sig) return { error: 'bad signature' };
  if (!fin(b.value) || Math.abs(b.value) > 1e12) return { error: 'bad value' };
  if (!Array.isArray(b.layout) || !b.layout.length || b.layout.length > MAX_BUILDINGS) return { error: 'bad layout' };
  const layout = [];
  const ids = new Set();
  for (const e of b.layout) {
    if (!e || typeof e !== 'object' || typeof e.type !== 'string' || !TYPE_RE.test(e.type) || !int(e.id, -1, 1e7) || !int(e.lvl ?? 0, 0, 99)
        || !int(e.x, -2000, 2000) || !int(e.y, -2000, 2000) || !int(e.rot, 0, 3)) return { error: 'bad building' };
    if (ids.has(e.id)) return { error: 'a building twice' };
    ids.add(e.id);
    layout.push({ id: e.id, type: e.type, lvl: e.lvl ?? 0, x: e.x, y: e.y, rot: e.rot });
  }
  layout.sort((p, q) => p.id - q.id);
  let launch = null;
  if (b.launch != null) {
    launch = cleanLaunch(b.launch);
    if (!launch) return { error: 'bad launch' };
  }
  const client = typeof b.client === 'string' && /^[0-9a-f]{20}$/.test(b.client) ? b.client : '';
  if (!client) return { error: 'bad client id' };
  return { sig, fdt: fdtOf(b.frame_dt), aim: word(b.aim), goal: word(b.goal), value: b.value, layout, launch,
    helper: typeof b.helper === 'string' ? b.helper.replace(/[^0-9A-Za-z.+-]/g, '').slice(0, 24) : '', client };
}

async function addressKey(req, what) {
  const ip = req.headers.get('CF-Connecting-IP') || 'unknown';
  const hour = new Date().toISOString().slice(0, 13);
  return `${what}/${(await sha(`${ip}|${hour}|ballxpit-library`)).slice(0, 24)}`;
}

// one more against a limit (atomic in D1: one upsert), false when it is over
async function counted(db, key, most, ttl) {
  const now = Math.floor(Date.now() / 1000);
  const r = await db.prepare('INSERT INTO limits (k, n, exp) VALUES (?1, 1, ?2) ON CONFLICT(k) DO UPDATE SET n = n + 1 RETURNING n')
    .bind(key, now + ttl).first();
  return (r?.n ?? most + 1) <= most;
}

async function readJson(req) {
  const len = Number(req.headers.get('Content-Length') || 0);
  if (len > MAX_BODY) return { error: 'too big', status: 413 };
  if ((req.headers.get('Content-Type') || '').split(';')[0].trim() !== 'application/json') return { error: 'JSON only', status: 415 };
  const buf = await req.arrayBuffer();
  if (buf.byteLength > MAX_BODY) return { error: 'too big', status: 413 };
  try { return { body: JSON.parse(new TextDecoder().decode(buf)) }; } catch { return { error: 'not JSON', status: 400 }; }
}

async function upload(req, env, ctx) {
  const db = env.LIB;
  const r = await readJson(req);
  if (r.error) return answer({ error: r.error }, r.status);
  const u = cleanUpload(r.body);
  if (u.error) return answer({ error: u.error }, 400);
  if (!(await counted(db, await addressKey(req, 'up'), UP_PER_HOUR, 3600))
      || !(await counted(db, `day/${new Date().toISOString().slice(0, 10)}`, UP_PER_DAY, 2 * 86400))) {
    return answer({ error: 'too many: try again later' }, 429);
  }
  const sigText = JSON.stringify(u.sig);
  const sig = (await sha(sigText)).slice(0, 32);
  const lhash = (await sha(JSON.stringify(u.layout.map((e) => [e.id, e.type, e.x, e.y, e.rot])))).slice(0, 32);
  const now = Math.floor(Date.now() / 1000);
  const body = JSON.stringify({ layout: u.layout, launch: u.launch });
  const group = [sig, u.fdt, u.aim];
  await db.batch([
    db.prepare('INSERT INTO towns (sig, total, features, updated) VALUES (?1, ?2, ?3, ?4) ON CONFLICT(sig) DO UPDATE SET updated = ?4')
      .bind(sig, total(u.sig), sigText, now),
    // the same layout again: kept once; only the helper that sent it first may raise its score (another helper's
    // claim never moves a layout up the list)
    db.prepare(`INSERT INTO layouts (sig, fdt, aim, goal, value, lhash, client, helper, created, body)
                VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)
                ON CONFLICT(sig, fdt, aim, lhash) DO UPDATE SET value = CASE WHEN client = ?7 THEN MAX(value, ?5) ELSE value END,
                created = ?9`)
      .bind(...group, u.goal, u.value, lhash, u.client, u.helper, now, body),
    // one helper keeps PER_CLIENT of a town's list at most (its best)
    db.prepare(`DELETE FROM layouts WHERE id IN (SELECT id FROM layouts WHERE sig = ?1 AND fdt = ?2 AND aim = ?3 AND client = ?4
                ORDER BY value DESC, id LIMIT -1 OFFSET ${PER_CLIENT})`).bind(...group, u.client),
    db.prepare(`DELETE FROM layouts WHERE id IN (SELECT id FROM layouts WHERE sig = ?1 AND fdt = ?2 AND aim = ?3
                ORDER BY value DESC, id LIMIT -1 OFFSET ${KEEP})`).bind(...group),
  ]);
  const top = await db.prepare('SELECT lhash FROM layouts WHERE sig = ?1 AND fdt = ?2 AND aim = ?3 ORDER BY value DESC, id LIMIT 1')
    .bind(...group).first();
  if (Math.random() < 0.02 && ctx?.waitUntil) {   // now and then: old rate-limit counts out
    ctx.waitUntil(db.prepare('DELETE FROM limits WHERE exp < ?1').bind(now).run().catch(() => {}));
  }
  return answer({ ok: true, best: top?.lhash === lhash }, 201);
}

/** The towns nearest a signature: [{sig, dist}] nearest first, at most n. */
export async function nearestTowns(db, sig, n) {
  const t = total(sig);
  const [up, down] = await Promise.all([
    db.prepare(`SELECT sig, features FROM towns WHERE total >= ?1 ORDER BY total LIMIT ${CANDIDATES}`).bind(t).all(),
    db.prepare(`SELECT sig, features FROM towns WHERE total < ?1 ORDER BY total DESC LIMIT ${CANDIDATES}`).bind(t).all(),
  ]);
  const out = [];
  for (const row of [...(up.results || []), ...(down.results || [])]) {
    let f;
    try { f = JSON.parse(row.features); } catch { continue; }
    out.push({ sig: row.sig, dist: distance(sig, f) });
  }
  out.sort((a, b) => a.dist - b.dist || (a.sig < b.sig ? -1 : 1));
  return out.slice(0, n);
}

async function near(req, env) {
  const db = env.LIB;
  const r = await readJson(req);
  if (r.error) return answer({ error: r.error }, r.status);
  const q = r.body || {};
  const sig = q.v === 1 ? cleanSig(q.sig) : null;
  if (!sig) return answer({ error: 'bad signature' }, 400);
  if (!(await counted(db, await addressKey(req, 'near'), NEAR_PER_HOUR, 3600))) return answer({ error: 'too many: try again later' }, 429);
  const k = int(q.k, 1, K_MOST) ? q.k : 4;
  const fdt = fdtOf(q.frame_dt);
  const aim = word(q.aim);
  const towns = await nearestTowns(db, sig, k);
  if (!towns.length) return answer({ layouts: [] });
  const marks = towns.map((_, i) => `?${i + 1}`).join(',');
  // the rows without their bodies first (a town may hold many lists: frame times, aims), then only the chosen bodies
  const rows = (await db.prepare(`SELECT id, sig, fdt, aim, value FROM layouts WHERE sig IN (${marks}) ORDER BY value DESC, id LIMIT ${ROWS_MOST}`)
    .bind(...towns.map((t) => t.sig)).all()).results || [];
  // per town: its layouts scored at this frame time and aim first, then this aim, then any; the best first
  const fit = (row) => (row.aim === aim ? (Math.abs(row.fdt - fdt) < 1e-6 ? 0 : 1) : 2);
  const byTown = new Map(towns.map((t) => [t.sig, []]));
  for (const row of rows) byTown.get(row.sig)?.push(row);
  const chosen = [];
  // the same town gives as many as it has (its kinds of start); every other town its best one, nearest first
  for (const t of towns) {
    const list = byTown.get(t.sig).sort((a, b) => fit(a) - fit(b) || b.value - a.value);
    for (const row of t.dist === 0 ? list : list.slice(0, 1)) {
      if (chosen.length >= k) break;
      chosen.push({ t, row });
    }
  }
  if (!chosen.length) return answer({ layouts: [] });
  const bodies = new Map(((await db.prepare(`SELECT id, body FROM layouts WHERE id IN (${chosen.map((_, i) => `?${i + 1}`).join(',')})`)
    .bind(...chosen.map((c) => c.row.id)).all()).results || []).map((r) => [r.id, r.body]));
  const out = [];
  for (const { t, row } of chosen) {
    let b;
    try { b = JSON.parse(bodies.get(row.id)); } catch { continue; }
    out.push({ dist: t.dist, value: row.value, frame_dt: row.fdt || null, aim: row.aim || null, layout: b.layout, launch: b.launch });
  }
  return answer({ layouts: out });
}

export function isLibraryPath(path) {
  return path === '/api/library' || path === '/api/library/near';
}

export async function library(req, env, ctx) {
  if (req.method !== 'POST') return new Response(null, { status: 405, headers: { Allow: 'POST', 'Cache-Control': 'no-store' } });
  if (!env.LIB) return answer({ error: 'the library is not kept here' }, 503);
  const path = new URL(req.url).pathname;
  try {
    return path === '/api/library/near' ? await near(req, env) : await upload(req, env, ctx);
  } catch (e) {
    console.log(`library: ${e?.message || e}`);
    return answer({ error: 'the library is unavailable' }, 503);
  }
}
