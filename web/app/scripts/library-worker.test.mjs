// The shared layout library's Worker routes (library-worker.mjs) on a real SQLite (node:sqlite) behind D1's interface.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DatabaseSync } from 'node:sqlite';

vi.mock('./helper-file.mjs', () => ({ FILE: { sha256: '0'.repeat(64), size: 1, parts: [{ path: '/download/parts/x-0.bin', size: 1 }] } }));
const { SCHEMA, cleanSig, cleanUpload, distance, library, nearestTowns } = await import('./library-worker.mjs');
const { default: site } = await import('./helper-worker.mjs');

/** D1's interface (prepare/bind/first/all/run, batch) over an in-memory SQLite. */
function d1() {
  const db = new DatabaseSync(':memory:');
  for (const s of SCHEMA) db.exec(s);
  const stmt = (sql, args = []) => ({
    bind: (...a) => stmt(sql, a),
    first: async () => db.prepare(sql).get(...args) ?? null,
    all: async () => ({ results: db.prepare(sql).all(...args) }),
    run: async () => { db.prepare(sql).run(...args); return { success: true }; },
  });
  return {
    raw: db,
    prepare: (sql) => stmt(sql),
    batch: async (list) => {
      db.exec('BEGIN');
      try { for (const s of list) await s.run(); db.exec('COMMIT'); } catch (e) { db.exec('ROLLBACK'); throw e; }
      return [];
    },
  };
}

const SIG = { 'c:kGoldMine': 4, 'c:kGrandTree': 166, 'l:kGoldMine': 3, 'p:0,0': 4, 'p:0,1': 4 };
const LAYOUT = [{ id: 1, type: 'kGoldMine', lvl: 2, x: 3, y: 4, rot: 1 }, { id: 2, type: 'kGrandTree', lvl: 0, x: 5, y: 6, rot: 0 }];
const up = (o = {}) => ({ v: 1, sig: SIG, frame_dt: 0.04, aim: 'scripted', goal: 'gold', value: 100, layout: LAYOUT,
  launch: { x: 1.5, aim: [0, 1] }, helper: '0.2.60', client: 'a'.repeat(20), ...o });
const post = (path, body, ip = '1.2.3.4', headers = {}) => new Request(`https://x.test${path}`, {
  method: 'POST', body: typeof body === 'string' ? body : JSON.stringify(body),
  headers: { 'Content-Type': 'application/json', 'CF-Connecting-IP': ip, ...headers },
});

let env;
beforeEach(() => { env = { LIB: d1() }; });

describe('library: checks', () => {
  it('a signature is canonical, and refused when it is not one', () => {
    expect(Object.keys(cleanSig({ 'p:0,0': 4, 'c:b': 1.00049 }))).toEqual(['c:b', 'p:0,0']);
    expect(cleanSig({ 'c:b': 1.00049 })['c:b']).toBe(1);
    expect(cleanSig({ 'p:0,0': 4 })).toBeNull();               // no buildings
    expect(cleanSig({ 'c:b; DROP': 1 })).toBeNull();
    expect(cleanSig({ 'c:b': -1 })).toBeNull();
    expect(cleanSig({ 'c:b': Infinity })).toBeNull();
    expect(cleanSig([1])).toBeNull();
  });
  it('distance is L1 over both sides', () => {
    expect(distance({ a: 1, b: 2 }, { a: 1, b: 2 })).toBe(0);
    expect(distance({ a: 1 }, { b: 2 })).toBe(3);
    expect(distance({ a: 3, b: 1 }, { a: 1 })).toBe(3);
  });
  it('an upload keeps only what it may: no unknown fields, ids checked', () => {
    const u = cleanUpload(up({ name: 'the maintainer', path: 'C:\\Users\\x' }));
    expect(u.error).toBeUndefined();
    expect(Object.keys(u).sort()).toEqual(['aim', 'client', 'fdt', 'goal', 'helper', 'launch', 'layout', 'sig', 'value']);
    expect(cleanUpload(up({ layout: [{ ...LAYOUT[0], extra: 'x' }] })).layout[0]).toEqual(LAYOUT[0]);
    expect(cleanUpload(up({ client: 'not-hex' })).error).toBe('bad client id');
    expect(cleanUpload(up({ layout: [LAYOUT[0], LAYOUT[0]] })).error).toBe('a building twice');
    expect(cleanUpload(up({ layout: [{ ...LAYOUT[0], rot: 4 }] })).error).toBe('bad building');
    expect(cleanUpload(up({ layout: [{ ...LAYOUT[0], type: '<script>' }] })).error).toBe('bad building');
    expect(cleanUpload(up({ layout: [{ ...LAYOUT[0], type: ['kGoldMine'] }] })).error).toBe('bad building');
    expect(cleanUpload(up({ value: NaN })).error).toBe('bad value');
    expect(cleanUpload(up({ v: 2 })).error).toBe('version 1 only');
    expect(cleanUpload(up({ launch: { big: 'x'.repeat(5000) } })).error).toBe('bad launch');
    // the launch: x, aim and order only, within the game's limits
    expect(cleanUpload(up({ launch: { x: 2, aim: [0, 1], staff: { 1: 'x' }, order: ['kRepentant'] } })).launch)
      .toEqual({ x: 2, aim: [0, 1], order: ['kRepentant'] });
    expect(cleanUpload(up({ launch: { x: 2, aim: [1, 0] } })).error).toBe('bad launch');          // 0 degrees
    expect(cleanUpload(up({ launch: { x: 2, aim: [0, 5] } })).error).toBe('bad launch');          // not a unit vector
    expect(cleanUpload(up({ launch: { x: 1e9, aim: [0, 1] } })).error).toBe('bad launch');
    expect(cleanUpload(up({ launch: { x: 2, aim: [0, 1], order: ['<b>'] } })).error).toBe('bad launch');
  });
});

describe('library: upload and near', () => {
  it('stores a layout and gives it back to the same town, mapped by nothing but the town', async () => {
    const r = await site.fetch(post('/api/library', up()), env, {});
    expect(r.status).toBe(201);
    expect(await r.json()).toEqual({ ok: true, best: true });
    const n = await site.fetch(post('/api/library/near', { v: 1, sig: SIG, frame_dt: 0.04, aim: 'scripted', k: 4 }), env, {});
    expect(n.status).toBe(200);
    const { layouts } = await n.json();
    expect(layouts).toHaveLength(1);
    expect(layouts[0]).toMatchObject({ dist: 0, value: 100, frame_dt: 0.04, aim: 'scripted', layout: LAYOUT });
    // nothing personal is kept: the stored row holds the town's signature, the layout, the launch and the anonymous id
    const row = env.LIB.raw.prepare('SELECT * FROM layouts').get();
    expect(JSON.parse(row.body)).toEqual({ layout: LAYOUT, launch: { x: 1.5, aim: [0, 1] } });
    expect(env.LIB.raw.prepare('SELECT k FROM limits').all().every((x) => !x.k.includes('1.2.3.4'))).toBe(true);
  });

  it('keeps the best KEEP per town, frame time and aim, PER_CLIENT from one helper, an identical layout once', async () => {
    for (let i = 0; i < 12; i++) {
      const client = i.toString(16).padStart(20, '0');
      const layout = [{ ...LAYOUT[0], x: i }, LAYOUT[1]];
      await site.fetch(post('/api/library', up({ value: 100 + i, layout, client }), `10.0.0.${i}`), env, {});
    }
    let vals = env.LIB.raw.prepare('SELECT value FROM layouts ORDER BY value DESC').all().map((r) => r.value);
    expect(vals).toEqual([111, 110, 109, 108, 107, 106, 105, 104]);
    // one helper: its best 3 at most
    for (let i = 0; i < 5; i++) {
      await site.fetch(post('/api/library', up({ value: 200 + i, layout: [{ ...LAYOUT[0], y: 50 + i }, LAYOUT[1]] }), '9.9.9.9'), env, {});
    }
    vals = env.LIB.raw.prepare("SELECT value FROM layouts WHERE client = ?").all('a'.repeat(20)).map((r) => r.value);
    expect(vals.sort()).toEqual([202, 203, 204]);
    // the same layout again: kept once, at its best score; another helper's claim never raises it
    const before = env.LIB.raw.prepare('SELECT COUNT(*) AS n FROM layouts').get().n;
    await site.fetch(post('/api/library', up({ value: 999, layout: [{ ...LAYOUT[0], y: 54 }, LAYOUT[1]], client: 'c'.repeat(20) }), '9.9.9.8'), env, {});
    expect(env.LIB.raw.prepare('SELECT MAX(value) AS v FROM layouts').get().v).toBe(204);
    await site.fetch(post('/api/library', up({ value: 999, layout: [{ ...LAYOUT[0], y: 54 }, LAYOUT[1]] }), '9.9.9.8'), env, {});
    expect(env.LIB.raw.prepare('SELECT COUNT(*) AS n FROM layouts').get().n).toBe(before);
    expect(env.LIB.raw.prepare('SELECT MAX(value) AS v FROM layouts').get().v).toBe(999);
    // another frame time is another list
    await site.fetch(post('/api/library', up({ frame_dt: 1 / 172, value: 1 }), '9.9.9.7'), env, {});
    expect(env.LIB.raw.prepare('SELECT COUNT(*) AS n FROM layouts WHERE fdt < 0.01').get().n).toBe(1);
  });

  it('near: the identical town first (all its layouts), then the nearest towns one each; this frame time first', async () => {
    const other = { ...SIG, 'c:kGrandTree': 160 };          // 6 trees fewer
    const far = { ...SIG, 'c:kGrandTree': 10 };
    await site.fetch(post('/api/library', up({ sig: other, value: 50, client: '1'.repeat(20) }), '1.1.1.1'), env, {});
    await site.fetch(post('/api/library', up({ sig: far, value: 5000, client: '2'.repeat(20) }), '1.1.1.2'), env, {});
    await site.fetch(post('/api/library', up({ value: 70, client: '3'.repeat(20) }), '1.1.1.3'), env, {});
    await site.fetch(post('/api/library', up({ value: 90, frame_dt: 1 / 172, client: '4'.repeat(20),
      layout: [{ ...LAYOUT[0], x: 9 }, LAYOUT[1]] }), '1.1.1.4'), env, {});
    const n = await (await site.fetch(post('/api/library/near', { v: 1, sig: SIG, frame_dt: 0.04, aim: 'scripted', k: 3 }), env, {})).json();
    expect(n.layouts.map((l) => [l.dist, l.value])).toEqual([[0, 70], [0, 90], [6, 50]]);
    expect((await nearestTowns(env.LIB, SIG, 5)).map((t) => t.dist)).toEqual([0, 6, 156]);
  });

  it('refuses what is not an upload, and rate-limits by address', async () => {
    expect((await site.fetch(new Request('https://x.test/api/library'), env, {})).status).toBe(405);
    expect((await site.fetch(post('/api/library', 'not json'), env, {})).status).toBe(400);
    expect((await site.fetch(post('/api/library', up(), '1.2.3.4', { 'Content-Type': 'text/plain' }), env, {})).status).toBe(415);
    expect((await site.fetch(post('/api/library', up({ layout: [] })), env, {})).status).toBe(400);
    expect((await site.fetch(post('/api/library', up(), '1.2.3.4', { 'Content-Length': String(10 << 20) }), env, {})).status).toBe(413);
    let last;
    for (let i = 0; i < 31; i++) last = await site.fetch(post('/api/library', up({ value: i }), '5.5.5.5'), env, {});
    expect(last.status).toBe(429);
    expect((await site.fetch(post('/api/library', up(), '5.5.5.6'), env, {})).status).toBe(201);
    expect((await site.fetch(post('/api/library', up()), {}, {})).status).toBe(503);
  });

  it('a database error is a 503, never a crash', async () => {
    const broken = { LIB: { prepare: () => { throw new Error('D1 down'); }, batch: async () => { throw new Error('x'); } } };
    const log = vi.spyOn(console, 'log').mockImplementation(() => {});
    expect((await library(post('/api/library/near', { v: 1, sig: SIG }), broken, {})).status).toBe(503);
    log.mockRestore();
  });
});
