// The demo never reaches the player's own helper. With a real helper token saved (a fake helper answers on a port
// here), the demo's simulated Send to game, a switch to Manual part way and the end of that job send nothing to it,
// and the Apply sheet offers no live Send to game or Restore; leaving the demo stops following the simulated job.
import { readFileSync } from 'node:fs';
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { fileURLToPath } from 'node:url';
import { afterAll, afterEach, beforeAll, describe, expect, it, vi } from 'vitest';

const FIXTURE = fileURLToPath(new URL('../data/demo-town.yankai', import.meta.url));
const bytes = new Uint8Array(readFileSync(FIXTURE));

const { fake } = vi.hoisted(() => ({ fake: { base: '' } }));
// the real helper client, pointed at the fake helper's port instead of 127.0.0.1:8766
vi.mock('../helper/client', async (orig) => {
  const m = await orig<typeof import('../helper/client')>();
  return { ...m, realHelper: (token: string) => m.realHelper(token, fake.base) };
});
vi.mock('../engine', () => ({
  engine: {
    load: vi.fn(async () => ({ town: { cur_day: 28, buildings: [] }, map: { buildings: [{ id: 1, type: 'kBoneyard', x: 1, y: 1, rot: 0 }] }, econ: null })),
    evaluate: vi.fn(async () => ({ score: { total: 1, metrics: [] } })), econ: vi.fn(async () => null), search: vi.fn(),
    checkPlan: vi.fn(async () => ({ ok: true, changes: [] })),
  },
}));

/** Every request the player's helper received: method and path. */
const hits: string[] = [];
/** While set, the fake helper holds its status answer until this settles. */
let hold: Promise<void> | null = null;
/** While set, the fake helper holds its pairing answer until this settles. */
let pairHold: Promise<void> | null = null;
/** How many times each job was asked for: job `away` runs for its first two answers. */
const polls = new Map<string, number>();
let server: Server;
let S: typeof import('../state');
let D: typeof import('./demo');
const realNow = Date.now.bind(Date);
let skew = 0;

beforeAll(async () => {
  server = createServer(async (req, res) => {
    hits.push(`${req.method} ${req.url}`);
    if (hold && req.url === '/api/status') await hold;
    res.setHeader('Content-Type', 'application/json');
    const u = req.url ?? '';
    if (u === '/api/status') res.end(JSON.stringify({ version: 'player', mode: 'local', game_running: false, save_path: 'C:\\the player\\meta1.yankai', save_mtime: 1, save_sha1: 'abc', cloud_synced: true, backups: 3, job: null }));
    else if (u === '/api/backups') res.end(JSON.stringify([{ id: 'b1', time: '2026-12-01T10:00:00', files: ['meta1.yankai'], note: 'before layout write', verified: true }]));
    else if (u === '/api/pair') { if (pairHold) await pairHold; res.end(JSON.stringify({ token: 'paired-tok' })); }
    else if (u === '/api/restore') res.end(JSON.stringify({ job: 'away' }));
    else if (u === '/api/job/away') {
      const n = (polls.get('away') ?? 0) + 1;
      polls.set('away', n);
      res.end(JSON.stringify({ id: 'away', kind: 'restore', status: n > 2 ? 'done' : 'running', steps: [], log: [], result: n > 2 ? { restored: 'b1' } : undefined }));
    }
    else if (u.startsWith('/api/job/')) res.end(JSON.stringify({ id: 'x', kind: 'apply', status: 'done', steps: [], log: [], result: { written: true } }));
    else if (u === '/api/save') { res.setHeader('Content-Type', 'application/octet-stream'); res.end(Buffer.from(bytes)); }
    else { res.statusCode = 404; res.end('{}'); }
  });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  fake.base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  const net = globalThis.fetch;
  // the fake helper over the network; anything else (the bundled sample town) answered here
  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input instanceof Request ? input.url : input);
    return url.startsWith(fake.base) ? net(input, init) : new Response(bytes as BlobPart);
  }) as typeof fetch;
  vi.spyOn(Date, 'now').mockImplementation(() => realNow() + skew);
  localStorage.setItem('helperToken', 'the-players-token');
  S = await import('../state');
  D = await import('./demo');
  // before the demo the player's own helper is the one in use
  await vi.waitFor(() => expect(S.helperStatus.value?.version).toBe('player'));
  expect(S.readyHelper.value?.mock).toBe(false);
});
afterAll(() => { server.close(); vi.restoreAllMocks(); });
afterEach(() => { skew = 0; });

/** The demo in Fully automated, at Apply, with the simulated helper's Send to game running. */
async function simulatedSend() {
  await D.startDemo('auto');
  await vi.waitFor(() => expect(S.helperStatus.value?.version).toBe('demo'));
  const h = S.readyHelper.value!;
  expect(h.mock).toBe(true);
  const id = await h.apply(S.currentPlan(), true);
  const seen: string[] = [];
  const following = S.followJob(h, id, (j) => seen.push(j.status));
  await vi.waitFor(() => expect(seen).toEqual(['running']));
  return { h, following };
}

describe('the demo and the player\'s own helper', () => {
  it('switching to Manual during a simulated send reaches nothing, and the end of that job neither', async () => {
    hits.length = 0;
    const { following } = await simulatedSend();
    D.setDemoMode('manual');
    // the simulated job runs to its end
    skew = 60_000;
    expect(await following).toBeNull();
    // whatever refreshes the helper now (the end of a job, Refresh from game) asks no helper
    await S.refreshHelper();
    await new Promise((r) => setTimeout(r, 50));
    expect(hits).toEqual([]);
    expect(S.helper.value).toBeNull();
    expect(S.helperStatus.value).toBeNull();
    // the Apply sheet offers Send to game and Restore only for readyHelper: none, so the download path shows
    expect(S.readyHelper.value).toBeNull();
    D.leaveDemo();
  });

  it('an answer from the player\'s helper that lands once the demo has started is dropped', async () => {
    await vi.waitFor(() => expect(S.readyHelper.value?.mock).toBe(false));
    let answer!: () => void;
    hold = new Promise((r) => { answer = r; });
    hits.length = 0;
    const asking = S.refreshHelper(); // on its way to the player's helper, which answers only once the demo is up
    await vi.waitFor(() => expect(hits).toEqual(['GET /api/status']));
    await D.startDemo('manual');
    hold = null;
    answer();
    await asking;
    expect(S.helperStatus.value).toBeNull();
    expect(S.readyHelper.value).toBeNull();
    D.leaveDemo();
  });

  it('leaving the demo stops following the simulated job, and the player\'s helper comes back', async () => {
    const { following } = await simulatedSend();
    hits.length = 0;
    D.leaveDemo();
    skew = 60_000;
    expect(await following).toBeNull();
    await vi.waitFor(() => expect(S.helperStatus.value?.version).toBe('player'));
    expect(S.readyHelper.value?.mock).toBe(false);
    // only the status of the player's helper was asked for: no job of the demo's was followed there
    expect(hits).toEqual(['GET /api/status']);
  });

  it('outside the demo a finished send on the player\'s helper reads the save it wrote', async () => {
    await vi.waitFor(() => expect(S.readyHelper.value?.mock).toBe(false));
    const h = S.readyHelper.value!;
    hits.length = 0;
    const r = await S.followJob(h, 'job-1', () => undefined);
    expect(r?.loaded).toBe(true);
    expect(hits.slice(0, 2)).toEqual(['GET /api/job/job-1', 'GET /api/save']);
  });

  it('a real Restore goes on while the player is on another sheet: the save is read and Apply shows how it ended', async () => {
    // (on 9355121 the job was followed by the Apply sheet and dropped when the player left it)
    await vi.waitFor(() => expect(S.readyHelper.value?.mock).toBe(false));
    const h = S.readyHelper.value!;
    const { engine } = await import('../engine');
    const loads = vi.mocked(engine.load).mock.calls.length;
    hits.length = 0;
    polls.clear();
    // Restore on the Apply sheet, which the player leaves at once: nothing on a sheet follows the job any more
    const id = await h.restore('b1', true);
    void S.trackJob(h, id);
    expect(S.helperJob.value?.over).toBe(false);
    // Apply opened again while it runs joins the app's run (the status from before the job names none)
    expect(S.jobToFollow(h, null)).toBe('away');
    // the job ends while they are away, and the save it put back is read
    await vi.waitFor(() => expect(S.helperJob.value?.over).toBe(true), { timeout: 6000 });
    expect(hits.filter((x) => x.startsWith('GET /api/job/'))).toEqual(['GET /api/job/away', 'GET /api/job/away', 'GET /api/job/away']);
    expect(hits).toContain('GET /api/save');
    expect(vi.mocked(engine.load).mock.calls.length).toBe(loads + 1);
    // back on Apply: the helper in use has that job, done, with the save read
    const t = S.helperJob.value!;
    expect(t.h).toBe(S.readyHelper.value);
    expect([t.job?.kind, t.job?.status, t.loaded]).toEqual(['restore', 'done', true]);
    // the sheet opening again shows it as it is: not asked for or read again, even with the status from before the job
    expect(S.jobToFollow(h, null)).toBeNull();
    expect(S.jobToFollow(h, 'away')).toBeNull();
    // a job the helper reports that the app is not following is taken up
    expect(S.jobToFollow(h, 'another')).toBe('another');
  }, 10000);

  it('the demo never shows or follows a job of the player\'s helper, and leaving it drops the simulated one', async () => {
    expect(S.helperJob.value?.h.mock).toBe(false);
    const { h } = await simulatedSend();
    // starting the demo put the player's finished job away
    expect(S.helperJob.value).toBeNull();
    const id = await h.apply(S.currentPlan(), true);
    const run = S.trackJob(h, id);
    await vi.waitFor(() => expect(S.helperJob.value?.job?.status).toBe('running'));
    hits.length = 0;
    D.leaveDemo();
    expect(S.helperJob.value).toBeNull();
    skew = 60_000;
    expect(await run).toBeNull();
    expect(S.helperJob.value).toBeNull();
    await vi.waitFor(() => expect(S.readyHelper.value?.mock).toBe(false));
    expect(hits).toEqual(['GET /api/status']);
  });

  it('a pairing link is not swapped during the demo', async () => {
    await D.startDemo('manual');
    hits.length = 0;
    const port = Number(new URL(fake.base).port);
    await S.pairWithHelper('a-one-time-code', port);
    expect(hits).toEqual([]);
    expect(S.helperError.value).toMatch(/during the demo/);
    expect(S.helper.value).toBeNull();
    D.leaveDemo();
  });

  it('a pairing answer that lands once the demo has started waits for the demo to end', async () => {
    await vi.waitFor(() => expect(S.readyHelper.value?.mock).toBe(false));
    let answer!: () => void;
    pairHold = new Promise((r) => { answer = r; });
    hits.length = 0;
    const port = Number(new URL(fake.base).port);
    const pairing = S.pairWithHelper('a-one-time-code', port);
    await vi.waitFor(() => expect(hits).toEqual(['POST /api/pair']));
    await D.startDemo('auto');
    await vi.waitFor(() => expect(S.helperStatus.value?.version).toBe('demo'));
    pairHold = null;
    answer();
    await pairing;
    // the demo keeps its simulated helper and its mode; nothing more reached the player's helper
    expect(S.helper.value?.mock).toBe(true);
    expect(S.simHelper.value).toBe(true);
    expect(S.playMode.value).toBe('auto');
    expect(hits).toEqual(['POST /api/pair']);
    // the new token is kept, and is the one in use once the demo ends
    expect(S.helperToken.value).toBe('paired-tok');
    D.leaveDemo();
    await vi.waitFor(() => expect(S.helperStatus.value?.version).toBe('player'));
    expect(S.helper.value?.mock).toBe(false);
    expect(hits).toEqual(['POST /api/pair', 'GET /api/status']);
  });
});
