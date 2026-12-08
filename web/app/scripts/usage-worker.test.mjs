// The anonymous usage counts (usage-worker.mjs): what a request may carry, the caps, the download count and the owner's
// summary, on the Worker's own SQL (node:sqlite stands in for D1, which is SQLite).
import { DatabaseSync } from 'node:sqlite';
import { describe, expect, it, vi } from 'vitest';

// the Workers runtime's FixedLengthStream, as far as the download route uses it
globalThis.FixedLengthStream ??= class { constructor() { const t = new TransformStream(); this.readable = t.readable; this.writable = t.writable; } };
vi.mock('./helper-file.mjs', () => ({ FILE: { sha256: '0'.repeat(64), size: 1, parts: [{ path: '/download/parts/x-0.bin', size: 1 }] } }));
const { DAY_MOST, DOWNLOADS_MOST, ID_MOST, SCHEMA, cleanData, countDownload, keep, parseEvent, summary, usage } = await import('./usage-worker.mjs');
const { default: site } = await import('./helper-worker.mjs');

/** env.STATS over node:sqlite: as much of D1's API as the Worker uses. */
function d1() {
  const db = new DatabaseSync(':memory:');
  for (const s of SCHEMA) db.exec(s);
  const prep = (sql) => {
    const st = {
      args: [], bind(...a) { st.args = a; return st; },
      async run() { const r = db.prepare(sql).run(...st.args); return { meta: { changes: Number(r.changes) } }; },
      async all() { return { results: db.prepare(sql).all(...st.args) }; },
    };
    return st;
  };
  return { db, prepare: prep, async batch(sts) { return Promise.all(sts.map((s) => s.all())); } };
}
const ID = 'ab'.repeat(16);
const post = (body, headers = {}) => new Request('https://x/api/usage', {
  method: 'POST', body: typeof body === 'string' ? body : JSON.stringify(body), headers: { 'Content-Type': 'application/json', ...headers },
});
const rows = (env) => env.STATS.db.prepare('SELECT * FROM events ORDER BY seq').all();

describe('what an event may carry', () => {
  it('takes a helper search with its small values', () => {
    expect(parseEvent({ src: 'helper', id: ID, kind: 'search', v: '0.2.60', d: { secs: 61.234, aim: 'auto', hz: 25, stopped: false } }))
      .toEqual({ src: 'helper', id: ID, kind: 'search', version: '0.2.60', data: { secs: 61.23, aim: 'auto', hz: 25, stopped: false } });
  });
  it('refuses anything else', () => {
    expect(parseEvent({ src: 'helper', id: ID, kind: 'visit' })).toBe('kind');          // a site kind from a helper
    expect(parseEvent({ src: 'site', id: ID, kind: 'harvest' })).toBe('kind');
    expect(parseEvent({ src: 'x', id: ID, kind: 'visit' })).toBe('src');
    expect(parseEvent({ src: 'site', id: 'ABC', kind: 'visit' })).toBe('id');
    expect(parseEvent({ src: 'site', id: ID, kind: 'visit', v: 'a b' })).toBe('v');
    expect(parseEvent({ src: 'helper', id: ID, kind: 'start', d: { path: 'C:\\Users\\bob' } })).toBe('d');   // a path is not a word
    expect(parseEvent({ src: 'helper', id: ID, kind: 'start', d: { name: 'someone@example.com' } })).toBe('d');
    expect(parseEvent([])).toBe('not an object');
  });
  it('keeps values small and plain', () => {
    expect(cleanData({ a: 1, b: 2, c: 3, d: 4, e: 5, f: 6, g: 7, h: 8, i: 9 })).toBeNull();   // at most 8
    expect(cleanData({ Bad: 1 })).toBeNull();
    expect(cleanData({ x: { y: 1 } })).toBeNull();
    expect(cleanData({ x: Infinity })).toBeNull();
    expect(cleanData({ x: 'a'.repeat(25) })).toBeNull();
    expect(cleanData({ x: null })).toEqual({});
  });
});

describe('POST /api/usage', () => {
  it('keeps an event: time, source, id, kind, version and values, nothing from the request headers', async () => {
    const env = { STATS: d1() };
    const r = await site.fetch(post({ src: 'helper', id: ID, kind: 'start', v: '0.2.60', d: { mode: 'local' } },
      { 'CF-Connecting-IP': '203.0.113.9', 'User-Agent': 'secret-agent' }), env, { waitUntil() {} });
    expect(r.status).toBe(204);
    const [row] = rows(env);
    expect(row).toMatchObject({ src: 'helper', install: ID, kind: 'start', version: '0.2.60', data: '{"mode":"local"}' });
    expect(Object.keys(row).sort()).toEqual(['at', 'data', 'day', 'install', 'kind', 'seq', 'src', 'version']);
    expect(JSON.stringify(row)).not.toMatch(/203\.0\.113|secret-agent/);
  });
  it('answers 400 to a bad body, 405 to a GET, 413 to a big one, 503 without a store', async () => {
    const env = { STATS: d1() };
    expect((await usage(post('{nope'), env)).status).toBe(400);
    expect((await usage(post({ src: 'site', id: ID, kind: 'nope' }), env)).status).toBe(400);
    expect((await usage(new Request('https://x/api/usage'), env)).status).toBe(405);
    expect((await usage(post({ src: 'site', id: ID, kind: 'visit', pad: 'x'.repeat(3000) }), env)).status).toBe(413);
    expect((await usage(post({ src: 'site', id: ID, kind: 'visit' }), {})).status).toBe(503);
    expect(rows(env)).toHaveLength(0);
  });
  it('a store that fails answers 503 and never throws', async () => {
    const env = { STATS: { prepare() { throw new Error('D1 down'); } } };
    const log = vi.spyOn(console, 'log').mockImplementation(() => {});
    expect((await usage(post({ src: 'site', id: ID, kind: 'visit' }), env)).status).toBe(503);
    log.mockRestore();
  });
});

describe('the caps (one statement with the insert)', () => {
  it('one id stops at its day cap; another id still counts', async () => {
    const db = d1();
    const now = new Date('2026-12-08T10:00:00Z');
    for (let i = 0; i < ID_MOST.site; i++) expect(await keep(db, { src: 'site', id: ID, kind: 'visit', data: {} }, now)).toBe(true);
    expect(await keep(db, { src: 'site', id: ID, kind: 'visit', data: {} }, now)).toBe(false);
    expect(await keep(db, { src: 'site', id: 'cd'.repeat(16), kind: 'visit', data: {} }, now)).toBe(true);
    // the next UTC day starts again
    expect(await keep(db, { src: 'site', id: ID, kind: 'visit', data: {} }, new Date('2026-12-09T00:00:01Z'))).toBe(true);
  });
  it('everyone together stops at DAY_MOST a day', async () => {
    const db = d1();
    const now = new Date('2026-12-08T10:00:00Z');
    const ins = db.db.prepare("INSERT INTO events (at, day, src, install, kind) VALUES ('2026-12-08T09:00:00Z', '2026-12-08', 'helper', ?, 'start')");
    for (let i = 0; i < DAY_MOST; i++) ins.run(String(i).padStart(32, '0'));
    expect(await keep(db, { src: 'helper', id: ID, kind: 'start', data: {} }, now)).toBe(false);
  });
  it('the table has one index only: an event writes 2 rows of the daily budget', () => {
    const db = d1();
    expect(db.db.prepare("SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'events'").all().map((r) => r.name))
      .toEqual(['events_day_install']);
  });
});

describe('downloads', () => {
  it('a GET of the .exe counts one download after the answer; a self-update says so; HEAD, 304 and the deploy check count nothing', async () => {
    const env = { STATS: d1(), ASSETS: { fetch: async () => new Response(new Uint8Array([1])) } };
    const waits = [];
    const ctx = { waitUntil: (p) => waits.push(p) };
    const get = (h = {}) => new Request('https://x/download/ballxpit-helper.exe', { headers: h });
    await (await site.fetch(get(), env, ctx)).arrayBuffer();   // read: the parts are piped only as fast as they are read
    await (await site.fetch(get({ 'User-Agent': 'ballxpit-helper/0.2.60' }), env, ctx)).arrayBuffer();
    await (await site.fetch(get({ 'User-Agent': 'ballxpit-live-check' }), env, ctx)).arrayBuffer();   // the deploy's check
    await site.fetch(new Request('https://x/download/ballxpit-helper.exe', { method: 'HEAD' }), env, ctx);
    await site.fetch(get({ 'If-None-Match': `"${'0'.repeat(64)}"` }), env, ctx);
    await Promise.all(waits);
    const got = rows(env).map((r) => [r.kind, r.install, r.version, r.data]);
    expect(got).toEqual([['download', null, null, '{"update":false}'], ['download', null, '0.2.60', '{"update":true}']]);
  });
  it('downloads stop at their own day cap', async () => {
    const db = d1();
    db.db.exec(`WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < ${DOWNLOADS_MOST})
      INSERT INTO events (at, day, src, install, kind) SELECT '${new Date().toISOString()}', '${new Date().toISOString().slice(0, 10)}', 'site', NULL, 'download' FROM n`);
    await countDownload(new Request('https://x/download/ballxpit-helper.exe'), { STATS: db });
    expect(db.db.prepare("SELECT COUNT(*) AS n FROM events").get().n).toBe(DOWNLOADS_MOST);
  });
});

describe('the owner\'s summary', () => {
  it('per install: first and last seen, last version and mode, searches with their time, harvests (auto), applies, label', async () => {
    const db = d1();
    const t = (h) => new Date(`2026-12-0${h}T10:00:00Z`);
    const other = 'cd'.repeat(16);
    await keep(db, { src: 'helper', id: ID, kind: 'install', version: '0.2.59', data: {} }, t(6));
    await keep(db, { src: 'helper', id: ID, kind: 'start', version: '0.2.59', data: { mode: 'local' } }, t(6));
    await keep(db, { src: 'helper', id: ID, kind: 'start', version: '0.2.60', data: { mode: 'remote' } }, t(7));
    await keep(db, { src: 'helper', id: ID, kind: 'search', version: '0.2.60', data: { secs: 60 } }, t(7));
    await keep(db, { src: 'helper', id: ID, kind: 'search', version: '0.2.60', data: { secs: 90.5 } }, t(7));
    await keep(db, { src: 'helper', id: ID, kind: 'harvest', version: '0.2.60', data: { auto: true } }, t(7));
    await keep(db, { src: 'helper', id: ID, kind: 'harvest', version: '0.2.60', data: { auto: false } }, t(8));
    await keep(db, { src: 'helper', id: ID, kind: 'apply', version: '0.2.60', data: {} }, t(8));
    await keep(db, { src: 'helper', id: other, kind: 'start', version: '0.2.58', data: {} }, t(7));
    await keep(db, { src: 'site', id: other, kind: 'visit', data: {} }, t(8));
    await keep(db, { src: 'site', id: null, kind: 'download', data: { update: false } }, t(8));
    db.db.prepare('INSERT INTO labels VALUES (?, ?)').run(ID, 'Owner');
    const s = await summary(db, t(8));
    const mine = s.installs.find((i) => i.id === ID);
    expect(mine).toMatchObject({ first: '2026-12-06T10:00:00Z', last: '2026-12-08T10:00:00Z', version: '0.2.60', mode: 'remote',
      starts: 2, searches: 2, searchSecs: 151, harvests: 2, autoHarvests: 1, applies: 1, label: 'Owner' });
    expect(s.installs.map((i) => i.id)).toEqual([ID, other]);   // site visitors are not installs
    expect(s.totals.find((r) => r.src === 'site' && r.kind === 'visit')).toMatchObject({ n: 1, ids: 1 });
    expect(s.totals.find((r) => r.kind === 'download')).toMatchObject({ n: 1, updates: 0 });
    expect(s.days.find((r) => r.day === '2026-12-07' && r.kind === 'harvest')).toMatchObject({ n: 1, auto: 1 });
  });
});
