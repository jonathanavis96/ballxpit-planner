// The site's Worker (scripts/helper-worker.mjs): an answer that is not the file is never kept by a browser.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const YEAR = 'public, max-age=31536000, immutable';
// helper-file.mjs is written at deploy time, so the test puts its own FILE in place of the import.
const src = readFileSync(new URL('../../scripts/helper-worker.mjs', import.meta.url), 'utf8')
  .replace(/^import \{ FILE \}.*$/m, "const FILE = { sha256: 'abc', size: 3, parts: [{ path: '/download/parts/a-0.bin', size: 3 }] };")
  // a data: module resolves only absolute specifiers: the reports module by its file URL
  .replace("from './reports-worker.mjs'", `from '${new URL('../../scripts/reports-worker.mjs', import.meta.url).href}'`)
  .replace("from './library-worker.mjs'", `from '${new URL('../../scripts/library-worker.mjs', import.meta.url).href}'`)
  .replace("from './usage-worker.mjs'", `from '${new URL('../../scripts/usage-worker.mjs', import.meta.url).href}'`);
const { default: worker } = await import(/* @vite-ignore */ `data:text/javascript,${encodeURIComponent(src)}`);

/** The Worker's answer when the assets answer `status` with the year-long header public/_headers puts on the path. */
const ask = (status: number, path = '/assets/gone-abc.js', method = 'GET'): Promise<Response> => worker.fetch(
  new Request(`https://site.example${path}`, { method }),
  { ASSETS: { fetch: async () => new Response(status === 304 ? null : 'x', { status, headers: { 'Cache-Control': YEAR, 'X-Content-Type-Options': 'nosniff' } }) } },
  { waitUntil() {} },
);

describe('site Worker cache headers', () => {
  it.each([404, 405, 307, 500])('a %i is not kept, its other headers stay', async (status) => {
    const r = await ask(status);
    expect(r.status).toBe(status);
    expect(r.headers.get('Cache-Control')).toBe('no-store');
    expect(r.headers.get('X-Content-Type-Options')).toBe('nosniff');
  });

  it.each([200, 206, 304])('a %i keeps the year', async (status) => {
    const r = await ask(status);
    expect(r.status).toBe(status);
    expect(r.headers.get('Cache-Control')).toBe(YEAR);
  });

  it('the helper download: an error answer is not kept', async () => {
    const missing = await ask(404, '/download/ballxpit-helper.exe');
    expect([missing.status, missing.headers.get('Cache-Control')]).toEqual([502, 'no-store']);
    const post = await ask(200, '/download/ballxpit-helper.exe', 'POST');
    expect([post.status, post.headers.get('Cache-Control')]).toEqual([405, 'no-store']);
  });
});

describe('site Worker bug reports', () => {
  /** a KV namespace in memory; `refuse` makes every put of a limit/ key throw, as KV does for two writes in a second */
  const kv = (refuse = false) => {
    const m = new Map<string, unknown>();
    return {
      m,
      get: async (k: string) => (m.get(k) as string | undefined) ?? null,
      put: async (k: string, v: unknown) => { if (refuse && k.startsWith('limit/')) throw new Error('429 too many writes'); m.set(k, v); },
    };
  };
  const zip = new Uint8Array([0x50, 0x4b, 3, 4, 1, 2, 3]);
  const send = (BUGS: unknown, body: BodyInit = zip, type = 'application/zip', ip = '1.2.3.4') => worker.fetch(
    new Request('https://site.example/api/bug-report', { method: 'POST', body, headers: { 'Content-Type': type, 'X-Report-Job': 'job/../1', 'CF-Connecting-IP': ip } }),
    { BUGS, ASSETS: { fetch: async () => new Response('x') } }, { waitUntil() {} });

  it('keeps a zip under its own key and answers its id', async () => {
    const BUGS = kv();
    const r = await send(BUGS);
    expect(r.status).toBe(201);
    const { id } = await r.json() as { id: string };
    const keys = [...BUGS.m.keys()].filter((k) => k.startsWith('reports/'));
    expect(keys).toHaveLength(1);
    expect(keys[0]).toBe(`reports/${id}-job..1.zip`);   // the job header cleaned to safe characters
  });

  it('refuses what is not a zip or JSON, and a "zip" that is not one', async () => {
    expect((await send(kv(), 'hi', 'text/plain')).status).toBe(415);
    expect((await send(kv(), 'not a zip')).status).toBe(400);
    expect((await worker.fetch(new Request('https://site.example/api/bug-report'), { BUGS: kv() }, { waitUntil() {} })).status).toBe(405);
  });

  it('10 an hour from one address, then 429; another address still reports', async () => {
    const BUGS = kv();
    for (let i = 0; i < 10; i++) expect((await send(BUGS)).status).toBe(201);
    expect((await send(BUGS)).status).toBe(429);
    expect((await send(BUGS, zip, 'application/zip', '5.6.7.8')).status).toBe(201);
  });

  it('a counter write KV refuses never loses the report', async () => {
    const BUGS = kv(true);
    expect((await send(BUGS)).status).toBe(201);
    expect([...BUGS.m.keys()].some((k) => k.startsWith('reports/'))).toBe(true);
  });
});
