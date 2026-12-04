// Harvest now (Apply, Fully automated) against a fake helper on a local port: the page posts the plan and the one-button
// options to /api/harvest with its token, follows the job every second with each step's time, reads the save the game
// wrote once it is done, and on a failure shows the helper's message and asks for nothing more (never a retry).
// The demo's simulated helper plays a harvest through with a forecast and an actual.
import { createServer, type Server } from 'node:http';
import type { AddressInfo } from 'node:net';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Plan } from '../engine/types';
import { HARVEST_NOW, mockHelper, realHelper, type Job } from './client';

const { checkPlan } = vi.hoisted(() => ({ checkPlan: vi.fn(async () => ({ ok: true, changes: [] as unknown[] })) }));
vi.mock('../engine', () => ({
  engine: {
    load: vi.fn(async () => ({ town: { cur_day: 28, buildings: [] }, map: { buildings: [{ id: 1, type: 'kBoneyard', x: 1, y: 1, rot: 0 }] }, econ: null })),
    evaluate: vi.fn(async () => ({ score: { total: 1, metrics: [] } })), econ: vi.fn(async () => null), search: vi.fn(),
    checkPlan,
  },
}));

const LAUNCH = { x_world: 10.125, aim: [0.2, 0.98] as [number, number], angle_deg: 78.5, player_y_world: -1, order: ['kWarrior'] };
const PLAN: Plan = { launch_exact: LAUNCH, final: [{ id: 1, type: 'kBoneyard', pos: [2, 3, 0] }] };

/** Every request the fake helper received: method, path, token and body. */
const hits: { method: string; url: string; token: string | undefined; body: string }[] = [];
/** What the fake helper answers: the job's answers in turn (the last one repeats), and the POST's status. */
let answers: Partial<Job>[] = [];
let postStatus = 202;
/** with postStatus 400: answer as harvest.validate does for a NOT ACCEPTABLE plan sent without force */
let refuse: boolean | 'hard' = false;
let server: Server;
let base = '';

const step = (name: string, ok: boolean | null, at: number, secs: number, detail = '') => ({ name, ok, detail, at, secs });

beforeAll(async () => {
  server = createServer((req, res) => {
    let body = '';
    req.on('data', (c) => { body += c; });
    req.on('end', () => {
      hits.push({ method: req.method ?? '', url: req.url ?? '', token: req.headers['x-helper-token'] as string | undefined, body });
      res.setHeader('Content-Type', 'application/json');
      const u = req.url ?? '';
      if (u === '/api/harvest') {
        const forced = JSON.parse(body || '{}').options?.force === true;
        if (postStatus === 400 && refuse === 'hard') {
          res.statusCode = 400;
          res.end(JSON.stringify({ error: 'REFUSED: BUILD-FIRST FAILED (Farm #95 gets 0.0 build points a harvest (15 left)). --force build-first', refused: 'hard_rule' }));
          return;
        }
        if (postStatus === 400 && refuse && !forced) {
          res.statusCode = 400;
          res.end(JSON.stringify({ error: 'the plan is NOT ACCEPTABLE (2 resource tiles breaking the rule (this search found no spot for them)); nothing written. --force writes it anyway', refused: 'not_acceptable' }));
          return;
        }
        res.statusCode = forced ? 202 : postStatus;
        res.end(JSON.stringify(res.statusCode === 202 ? { job: 'h1' } : postStatus === 409 ? { error: 'another job is running', job: 'other' } : { error: "plan has no 'launch_exact' to write" }));
      } else if (u === '/api/job/h1') {
        const n = hits.filter((x) => x.url === '/api/job/h1').length;
        res.end(JSON.stringify({ id: 'h1', kind: 'harvest', steps: [], log: [], created: 1000, ...answers[Math.min(n, answers.length) - 1] }));
      } else if (u === '/api/status') {
        res.end(JSON.stringify({ version: 'player', mode: 'local', game_running: true, save_path: 'C:\\meta1.yankai', save_mtime: 1, save_sha1: 'abc', cloud_synced: true, backups: 1, job: null }));
      } else if (u === '/api/save') {
        res.setHeader('Content-Type', 'application/octet-stream'); res.end(Buffer.from([1, 2, 3]));
      } else { res.statusCode = 404; res.end('{"error":"not found"}'); }
    });
  });
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', r));
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
});
afterAll(() => { server.close(); });
beforeEach(() => { hits.length = 0; answers = []; postStatus = 202; refuse = false; });

describe('the real helper client', () => {
  it('posts the plan and the one-button options to /api/harvest with the token', async () => {
    const h = realHelper('tok', base);
    await expect(h.harvest(PLAN, HARVEST_NOW)).resolves.toBe('h1');
    expect(hits).toHaveLength(1);
    expect(hits[0]).toMatchObject({ method: 'POST', url: '/api/harvest', token: 'tok' });
    const sent = JSON.parse(hits[0].body);
    expect(sent.plan.launch_exact).toEqual(LAUNCH);
    expect(sent.options).toEqual({ apply_layout: true, launch_if_closed: true });
  });

  it('never sends model_aim, any_order or mem_trace, whatever the caller passes', async () => {
    const h = realHelper('tok', base);
    const sneaky = { ...HARVEST_NOW, model_aim: true, any_order: true, mem_trace: true, mode: 'keys' } as unknown as typeof HARVEST_NOW;
    await h.harvest(PLAN, sneaky);
    expect(JSON.parse(hits[0].body).options).toEqual({ apply_layout: true, launch_if_closed: true });
  });

  it('sends the rate the page simulates at and the fixed frame time, never an exact time', async () => {
    const h = realHelper('tok', base);
    await h.harvest(PLAN, { ...HARVEST_NOW, fixed_frame: true, fps: 144, fixed_dt: 0.004 } as unknown as typeof HARVEST_NOW);
    expect(JSON.parse(hits[0].body).options).toEqual({ apply_layout: true, launch_if_closed: true, fixed_frame: true, fps: 144 });
  });

  it('a busy helper answers with the running job, a refused plan with the helper\'s own words', async () => {
    postStatus = 409;
    await expect(realHelper('tok', base).harvest(PLAN, HARVEST_NOW)).rejects.toMatchObject({ code: 'busy', job: 'other' });
    postStatus = 400;
    await expect(realHelper('tok', base).harvest(PLAN, HARVEST_NOW)).rejects.toThrow(/launch_exact/);
    // each refusal was asked once: nothing is tried again
    expect(hits.filter((x) => x.url === '/api/harvest')).toHaveLength(2);
  });
});

describe('a plan its search marked not acceptable', () => {
  it('is refused with the helper\'s reason (code refused), and runs with force (run anyway)', async () => {
    postStatus = 400; refuse = true;
    const h = realHelper('tok', base);
    await expect(h.harvest(PLAN, HARVEST_NOW)).rejects.toMatchObject({ code: 'refused', message: expect.stringMatching(/NOT ACCEPTABLE/) });
    expect(JSON.parse(hits[0].body).options).toEqual({ apply_layout: true, launch_if_closed: true });
    await expect(h.harvest(PLAN, { ...HARVEST_NOW, force: true })).resolves.toBe('h1');
    expect(JSON.parse(hits[1].body).options).toEqual({ apply_layout: true, launch_if_closed: true, force: true });
  });
  it('a build-first failure (refused hard_rule) is not offered run anyway: force cannot override it', async () => {
    postStatus = 400; refuse = 'hard';
    const h = realHelper('tok', base);
    await expect(h.harvest(PLAN, { ...HARVEST_NOW, force: true })).rejects.toMatchObject({ code: 'other', message: expect.stringMatching(/BUILD-FIRST FAILED/) });
  });
});

describe('following a harvest from the page', () => {
  let S: typeof import('../state');
  beforeAll(async () => {
    localStorage.setItem('helperToken', 'tok');
    vi.doMock('./client', async (orig) => {
      const m = await orig<typeof import('./client')>();
      return { ...m, realHelper: (token: string) => m.realHelper(token, base) };
    });
    S = await import('../state');
    await vi.waitFor(() => expect(S.readyHelper.value?.mock).toBe(false));
  });

  it('shows each step with its time as it comes, and reads the save once the harvest is done', async () => {
    answers = [
      { status: 'running', steps: [step('read the save', true, 0.4, 0.4)] },
      { status: 'running', steps: [step('read the save', true, 0.4, 0.4), step('aim', true, 9.1, 8.7)] },
      { status: 'done', finished: 1040, steps: [step('read the save', true, 0.4, 0.4), step('aim', true, 9.1, 8.7), step('launch', true, 9.5, 0.4), step('save after the harvest', true, 40, 30.5)],
        result: { forecast: { gold: { median: 400, p10: 380, p90: 420 } }, gathered: { kGold: 410 }, recording_trimmed: 'recordings/harvest-h1-trimmed.mp4' } },
    ];
    const h = S.readyHelper.value!;
    const id = await h.harvest(PLAN, HARVEST_NOW);
    const seen: number[] = [];
    const stop = S.helperJob.subscribe((t) => { if (t?.job) seen.push(t.job.steps.length); });
    const r = await S.trackJob(h, id);
    stop();
    expect(r?.job?.status).toBe('done');
    expect(new Set(seen)).toEqual(new Set([1, 2, 4]));
    expect(r?.job?.steps[1].secs).toBe(8.7);
    // the game wrote a new save after the harvest: the page read it, though this job wrote nothing itself
    expect(r?.loaded).toBe(true);
    expect(hits.some((x) => x.url === '/api/save')).toBe(true);
    const { forecastVsActual, recordingOf } = await import('../lib/harvestJob');
    expect(forecastVsActual(r!.job)).toEqual([{ key: 'gold', label: 'Gold', forecast: { median: 400, p10: 380, p90: 420 }, actual: 410, diff: 10, inRange: true }]);
    expect(recordingOf(r!.job)).toEqual({ href: null, path: 'recordings/harvest-h1-trimmed.mp4' });
  });

  it('a failed harvest keeps the helper\'s message, reads nothing and starts nothing again', async () => {
    answers = [
      { status: 'running', steps: [step('read the save', true, 0.4, 0.4)] },
      { status: 'failed', finished: 1012, steps: [step('read the save', true, 0.4, 0.4), step('worker order', false, 12, 11.6, 'the game\'s worker order is not the plan\'s: set it by hand')], result: { written: true, save_changed: true } },
    ];
    const h = S.readyHelper.value!;
    const id = await h.harvest(PLAN, HARVEST_NOW);
    const r = await S.trackJob(h, id);
    expect(r?.job?.status).toBe('failed');
    expect(r?.loaded).toBe(false);
    await new Promise((res) => setTimeout(res, 1300)); // well past the next poll
    expect(hits.filter((x) => x.url === '/api/harvest')).toHaveLength(1);
    expect(hits.filter((x) => x.url === '/api/job/h1')).toHaveLength(2);
    expect(hits.some((x) => x.url === '/api/save')).toBe(false);
    const { failureNote } = await import('../lib/jobOutcome');
    expect(r?.job?.steps.find((s) => s.ok === false)?.detail).toMatch(/set it by hand/);
    expect(failureNote(r!.job!)).toMatch(/already written.*nothing was launched/);
  });
});

describe('the demo\'s simulated helper', () => {
  it('plays a harvest through, with step times, a forecast and an actual', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    try {
      vi.setSystemTime(new Date('2026-12-03T10:00:00'));
      const h = mockHelper(() => new Uint8Array([1]));
      const id = await h.harvest(PLAN, HARVEST_NOW);
      let j = await h.job(id);
      expect(j).toMatchObject({ kind: 'harvest', status: 'running' });
      expect(j.steps.every((s) => s.ok === null)).toBe(true);
      vi.setSystemTime(new Date('2026-12-03T10:00:02'));
      j = await h.job(id);
      const done = j.steps.filter((s) => s.ok);
      expect(done.length).toBeGreaterThan(1);
      expect(done.every((s) => typeof s.secs === 'number' && typeof s.at === 'number')).toBe(true);
      vi.setSystemTime(new Date('2026-12-03T10:01:00'));
      j = await h.job(id);
      expect(j.status).toBe('done');
      expect(j.steps.map((s) => s.name)).toContain('launch');
      const { forecastVsActual } = await import('../lib/harvestJob');
      expect(forecastVsActual(j).map((r) => r.key)).toEqual(['gold', 'wheat', 'wood', 'stone']);
    } finally { vi.useRealTimers(); }
  });

  it('refuses a plan without an exact launch, as the helper does', async () => {
    const h = mockHelper(() => new Uint8Array([1]));
    await expect(h.harvest({ final: PLAN.final }, HARVEST_NOW)).rejects.toThrow(/launch_exact/);
    checkPlan.mockResolvedValueOnce({ ok: false, refused: 'building 1 overlaps building 2', changes: [] } as never);
    await expect(h.harvest(PLAN, HARVEST_NOW)).rejects.toThrow(/overlaps/);
  });
});
