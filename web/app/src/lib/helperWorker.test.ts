// The site's Worker (scripts/helper-worker.mjs): an answer that is not the file is never kept by a browser.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';

const YEAR = 'public, max-age=31536000, immutable';
// helper-file.mjs is written at deploy time, so the test puts its own FILE in place of the import.
const src = readFileSync(new URL('../../scripts/helper-worker.mjs', import.meta.url), 'utf8')
  .replace(/^import \{ FILE \}.*$/m, "const FILE = { sha256: 'abc', size: 3, parts: [{ path: '/download/parts/a-0.bin', size: 3 }] };");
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
