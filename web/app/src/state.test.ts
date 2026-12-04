// Accepting a search proposal keeps the launch it was found and scored with (x, aim, worker order, Gold Mine staff):
// the editor scores at it, the plan carries it, and Undo / Reset to save go back to the save's own launch.
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Evaluation, SearchResult } from './engine';
import { KEEP_BEST } from './engine/types';

const { evaluate, search } = vi.hoisted(() => ({
  evaluate: vi.fn(async (..._a: unknown[]) => ({ score: { total: 1, metrics: [] } }) as unknown as Evaluation),
  // a search that runs until its signal aborts, or answers when the test calls finish()
  search: vi.fn((..._a: unknown[]) => new Promise<unknown>(() => undefined)),
}));
vi.mock('./engine', () => ({
  engine: { evaluate, econ: vi.fn(async () => null), load: vi.fn(async () => ({ town: {}, map: { buildings: [] }, econ: null })), search },
}));

let S: typeof import('./state');
beforeAll(async () => { S = await import('./state'); });

const launch = { x: 19.945, aim: [0.7047, 0.7095] as [number, number], order: ['kEmptyNester', 'kItchyFinger'] };
const launchExact = { x_world: 19.94493, aim: [0.70471, 0.70949] as [number, number], angle_deg: 45.19, player_y_world: -0.84, order: launch.order };
const proposal = {
  layout: { 7: { x: 17, y: 9, rot: 0 } },
  planned: [{ id: 900, type: 'kGoldMine', x: 3, y: 4, rot: 0 }],
  evaluation: { score: { total: 757 }, sim: { launch, launchExact, staff: { 900: 'kCogitator' } } },
  iters: 1, movesPerSec: 1, launch: { x: launch.x, aim: launch.aim }, launchExact,
} as unknown as SearchResult;

beforeEach(() => {
  S.map.value = { buildings: [{ id: 7, type: 'kBoneyard', x: 8, y: 8, rot: 0 }] } as never;
  S.resetToSave();
  evaluate.mockClear();
});

describe('accepting a proposal', () => {
  it('scores the editor at the proposal launch and staff', async () => {
    S.acceptProposal(proposal);
    expect(S.layout.value[7]).toEqual({ x: 17, y: 9, rot: 0 });
    expect(S.scoreOpts()).toMatchObject({ launch, staff: { 900: 'kCogitator' } });
    // the editor's layout at the proposal's launch (then the save at its own launch, for "the save": the test below)
    await vi.waitFor(() => expect(evaluate.mock.calls.some((c) => (c[2] as { launch?: unknown }).launch)).toBe(true));
    expect(evaluate.mock.calls.find((c) => (c[2] as { launch?: unknown }).launch)).toMatchObject([S.layout.value, proposal.planned, { launch, staff: { 900: 'kCogitator' } }]);
  });

  it('"the save" stays what the town makes now at its own launch (one number on every sheet)', async () => {
    // the engine scores the save at whatever launch it is asked for: 200 at the proposal's, 500 at its own
    evaluate.mockImplementation(async (...a: unknown[]) => {
      const at = (a[2] as { launch?: unknown }).launch ? 'proposal' : 'own';
      return { score: { total: at === 'proposal' ? 900 : 500, metrics: [] }, save: { total: at === 'proposal' ? 200 : 500, metrics: [] } } as unknown as Evaluation;
    });
    S.scaffold.value = [4242]; // options no earlier test scored with: evaluateOnce keeps its answers per layout and options
    try {
      S.acceptProposal(proposal);
      await vi.waitFor(() => expect(S.evaluation.value?.score.total).toBe(900));
      expect(S.evaluation.value?.save.total).toBe(500);
    } finally { S.scaffold.value = []; evaluate.mockReset(); evaluate.mockImplementation(async () => ({ score: { total: 1, metrics: [] } }) as unknown as Evaluation); }
  });

  it('keeps the launch through later hand edits, and puts it in the plan', () => {
    S.acceptProposal(proposal);
    S.commit({ ...S.layout.value, 7: { x: 18, y: 9, rot: 1 } });
    const plan = S.currentPlan();
    expect(plan.launch).toEqual({ x_world: launch.x, aim: launch.aim, order: launch.order });
    expect(plan.launch_exact).toEqual(launchExact);
    expect(plan.staff).toEqual({ 900: 'kCogitator' });
    expect(plan.final).toContainEqual({ id: 7, type: 'kBoneyard', pos: [18, 9, 1] });
  });

  it('a search still starts from the save launch', () => {
    S.acceptProposal(proposal);
    expect(S.searchScoreOpts()).not.toHaveProperty('launch');
  });

  it('Undo, Redo, Reset to save and the save-launch button move the launch with the layout', () => {
    expect(S.scoreOpts()).not.toHaveProperty('launch');
    S.acceptProposal(proposal);
    S.undo();
    expect(S.scoreOpts()).not.toHaveProperty('launch');
    expect(S.currentPlan()).not.toHaveProperty('launch');
    S.redo();
    expect(S.scoreOpts().launch).toEqual(launch);
    S.clearTunedLaunch();
    expect(S.scoreOpts()).not.toHaveProperty('launch');
    expect(S.layout.value[7]).toEqual({ x: 17, y: 9, rot: 0 });
    S.undo();
    expect(S.tuned.value?.launch).toEqual(launch);
    S.resetToSave();
    expect(S.tuned.value).toBeNull();
  });
});

/** engine.search as the page sees it: settles with `finish(result)`, or rejects with an AbortError on its signal. */
function pendingSearch() {
  let finish!: (r: SearchResult) => void;
  let signal!: AbortSignal;
  search.mockImplementationOnce((...a: unknown[]) => new Promise((res, rej) => {
    signal = a[4] as AbortSignal;
    finish = res;
    signal.addEventListener('abort', () => rej(new DOMException('Search stopped', 'AbortError')));
  }));
  return { finish: (r: SearchResult) => finish(r), signal: () => signal };
}
const opts = { seed: 1, seconds: 5 };

describe('the running search', () => {
  beforeEach(() => { S.proposal.value = null; });

  it('publishes its result as the proposal', async () => {
    const s = pendingSearch();
    const run = S.runSearch(opts, () => undefined);
    s.finish(proposal);
    await expect(run).resolves.toBe(proposal);
    expect(S.proposal.value).toBe(proposal);
  });

  it('stopSearch (Stop, or leaving Optimise) keeps the best found: it becomes the proposal', async () => {
    let signal!: AbortSignal;
    let finish!: (r: SearchResult) => void;
    search.mockImplementationOnce((...a: unknown[]) => new Promise((res) => { signal = a[4] as AbortSignal; finish = res; }));
    const run = S.runSearch(opts, () => undefined);
    expect(S.searching.value).toBe(true);
    S.stopSearch();
    expect(signal.aborted).toBe(true);
    expect(signal.reason).toBe(KEEP_BEST);
    expect(S.searching.value).toBe(true); // still scoring what it found
    const r = { ...proposal, stopped: true };
    finish(r);
    await expect(run).resolves.toBe(r);
    expect(S.proposal.value).toBe(r);
    expect(S.searching.value).toBe(false);
  });

  it('stopped before it found anything: nothing is published', async () => {
    pendingSearch();
    const run = S.runSearch(opts, () => undefined);
    S.stopSearch();
    await expect(run).rejects.toMatchObject({ name: 'AbortError' });
    expect(S.proposal.value).toBeNull();
    expect(S.searching.value).toBe(false);
  });

  it('dropSearch ends it and nothing is published', async () => {
    const s = pendingSearch();
    const run = S.runSearch(opts, () => undefined);
    S.dropSearch();
    expect(s.signal().aborted).toBe(true);
    expect(s.signal().reason).not.toBe(KEEP_BEST);
    await expect(run).rejects.toMatchObject({ name: 'AbortError' });
    expect(S.proposal.value).toBeNull();
  });

  it('loading another save stops it', async () => {
    const s = pendingSearch();
    const run = S.runSearch(opts, () => undefined);
    await S.loadSave(new Uint8Array([1]));
    expect(s.signal().aborted).toBe(true);
    await expect(run).rejects.toMatchObject({ name: 'AbortError' });
    expect(S.proposal.value).toBeNull();
  });

  it('a search that answers after it was dropped publishes nothing', async () => {
    let finish!: (r: SearchResult) => void;
    search.mockImplementationOnce(() => new Promise((res) => { finish = res; })); // an engine that ignores its signal
    const run = S.runSearch(opts, () => undefined);
    S.dropSearch();
    finish(proposal);
    await expect(run).resolves.toBeNull();
    expect(S.proposal.value).toBeNull();
  });

  it('starting a search stops the one before', async () => {
    const first = pendingSearch();
    const run1 = S.runSearch(opts, () => undefined);
    const second = pendingSearch();
    const run2 = S.runSearch(opts, () => undefined);
    expect(first.signal().aborted).toBe(true);
    await expect(run1).rejects.toMatchObject({ name: 'AbortError' });
    second.finish(proposal);
    await expect(run2).resolves.toBe(proposal);
  });
});

describe('loading a save', () => {
  it('clears the scaffold marks: the new save says what is under construction', async () => {
    S.scaffold.value = [7];
    await S.loadSave(new Uint8Array([1]));
    expect(S.scaffold.value).toEqual([]);
    expect(S.searchScoreOpts().scaffold).toEqual([]);
  });

  it('after the helper writes the layout, the tuned launch and planned buildings stay (the writer writes positions only)', async () => {
    S.acceptProposal(proposal);
    await S.loadAppliedSave(new Uint8Array([2]));
    expect(S.tuned.value?.launch).toEqual(launch);
    expect(S.planned.value).toEqual(proposal.planned);
    expect(S.scoreOpts()).toMatchObject({ launch, staff: { 900: 'kCogitator' } });
  });

  it('any other load (a file, a restore, Refresh) drops it', async () => {
    S.acceptProposal(proposal);
    await S.loadSave(new Uint8Array([3]));
    expect(S.tuned.value).toBeNull();
    expect(S.planned.value).toEqual([]);
  });
});

describe('the goal', () => {
  it('rescoring the editor layout when it changes (weights and site penalties follow it)', async () => {
    S.goal.value = 'build';
    await vi.waitFor(() => expect(evaluate).toHaveBeenCalled());
    evaluate.mockClear();
    S.goal.value = 'resources';
    await vi.waitFor(() => expect(evaluate).toHaveBeenCalled());
    expect(evaluate.mock.lastCall?.[2]).toMatchObject({ goal: 'resources' });
  });
});

describe('setPlayMode', () => {
  it('Manual always resets the aim to hand aim, even after Fully automated (PR #16 review)', () => {
    S.setPlayMode('auto');
    expect(S.aimMode.value).toBe('scripted');
    S.setPlayMode('manual');
    expect(S.playMode.value).toBe('manual');
    expect(S.aimMode.value).toBe('human');
  });
});

describe('back to the result from Apply', () => {
  it('only while the editor holds exactly what accepting put there', () => {
    const before = S.layout.value;
    S.acceptProposal(proposal);
    expect(S.canGoBackToResult.value).toBe(true);
    const accepted = S.layout.value;
    S.commit({ ...accepted, 7: { x: 1, y: 1, rot: 0 } });
    expect(S.canGoBackToResult.value).toBe(false);
    S.commit({ ...accepted }); // moved back by hand: one undo would not give the save's town back
    expect(S.canGoBackToResult.value).toBe(false);
    S.undo(); S.undo();
    expect(S.canGoBackToResult.value).toBe(true);
    S.clearTunedLaunch(); // an edit that keeps the same layout object
    expect(S.canGoBackToResult.value).toBe(false);
    S.undo();
    S.commit(S.layout.value, [...S.planned.value]); // planned buildings only
    expect(S.canGoBackToResult.value).toBe(false);
    S.undo();
    S.commit(S.layout.value); // nothing changed, yet one undo would only undo this
    expect(S.canGoBackToResult.value).toBe(false);
    S.undo();
    expect(S.canGoBackToResult.value).toBe(true);
    S.backToResult();
    expect(S.layout.value).toBe(before);
    expect(S.proposal.value).toBe(proposal);
    expect(S.canGoBackToResult.value).toBe(false);
    S.proposal.value = null;
  });
});

describe('the last result (Optimise opened again, the way back from Apply)', () => {
  beforeEach(() => { S.proposal.value = null; S.lastResult.value = null; S.searchAgain.value = false; });

  it('stays after the result is used, held by the editor; a new search drops it', async () => {
    const s = pendingSearch();
    const run = S.runSearch(opts, () => undefined);
    s.finish(proposal);
    await run;
    expect(S.lastResult.value).toBe(proposal);
    S.acceptProposal(proposal);
    expect(S.proposal.value).toBeNull();
    expect(S.lastResult.value).toBe(proposal);
    expect(S.resultInUse(proposal)).toBe(true);
    S.commit({ ...S.layout.value, 7: { x: 1, y: 1, rot: 0 } });
    expect(S.resultInUse(proposal)).toBe(false); // edited since: using it puts it in again
    expect(S.lastResult.value).toBe(proposal);
    S.undo(); S.undo();
    S.searchAgain.value = true;
    const s2 = pendingSearch();
    const run2 = S.runSearch(opts, () => undefined);
    expect(S.lastResult.value).toBeNull();
    expect(S.searchAgain.value).toBe(false);
    s2.finish(proposal);
    await run2;
    S.proposal.value = null;
  });

  it('Discard forgets it; another save drops it', async () => {
    S.lastResult.value = proposal; S.proposal.value = proposal;
    S.discardResult();
    expect(S.lastResult.value).toBeNull();
    expect(S.proposal.value).toBeNull();
    S.lastResult.value = proposal;
    await S.loadSave(new Uint8Array([9, 9]));
    expect(S.lastResult.value).toBeNull();
  });
});

describe('the Done card', () => {
  const h = {} as never;
  const job = (id: string, status: string) => { S.helperJob.value = { h, id, job: { id, kind: 'harvest', status, steps: [], log: [] }, over: status !== 'running', loaded: false, shot: null } as never; };
  it('shows for a run seen running, until Apply is left; never for an old job', () => {
    job('old', 'done');
    expect(S.freshDone.value).toBeNull();
    job('a', 'running');
    expect(S.freshDone.value).toBeNull();
    S.route.value = 'apply';
    job('a', 'done');
    expect(S.freshDone.value).toBe('a');
    S.route.value = 'town';
    expect(S.freshDone.value).toBeNull();
    S.helperJob.value = null;
  });
});

describe('the fixed frame time', () => {
  const status = (over: object = {}, mode = 'local', fps: number | null = 240) => ({ version: '0.2.15', mode, game_running: true, save_path: '',
    save_mtime: 0, save_sha1: '', cloud_synced: true, backups: 0, job: null,
    frame_rate: fps ? { fps, jitter: 0.002, double: 0.08, triple: 0.001, source: 'settings' } : null,
    fixed_frame: { available: true, on: true, fps: null, ...over } }) as never;
  beforeEach(() => { S.fpsOverride.value = null; S.screenFps.value = 144; S.setPlayMode('auto'); });
  const dt = (hz: number) => Math.fround(Math.round(141120000 / hz) * (1 / 141120000));

  it('the site\'s rate is the one simulated and harvested at, with no jitter or missed frames', () => {
    S.helperStatus.value = status();
    expect(S.simFps.value).toEqual({ fps: 144, from: 'screen', jitter: 0, double: 0, triple: 0, dt: dt(144) });
    expect(S.searchScoreOpts()).toMatchObject({ aim: 'scripted', fps: 144, frameDt: dt(144), frameJitter: 0, frameDouble: 0, frameTriple: 0 });
    expect(S.harvestOptions()).toMatchObject({ fixed_frame: true, fps: 144 });
    S.fpsOverride.value = 165;
    expect(S.simFps.value).toMatchObject({ fps: 165, from: 'yours', dt: dt(165) });
    expect(S.harvestOptions()).toMatchObject({ fps: 165 });
  });

  it('the Fast harvest: 1/25 s simulated, scored and harvested, whatever the screen or the player\'s rate', () => {
    S.fpsOverride.value = 165;
    S.helperStatus.value = status({ fast: true, fast_hz: 25 });
    expect(S.fastHarvest.value).toBe(true);
    expect(S.simFps.value).toEqual({ fps: 25, from: 'fast', jitter: 0, double: 0, triple: 0, dt: dt(25) });
    expect(dt(25)).toBe(Math.fround(0.04));
    expect(S.searchScoreOpts()).toMatchObject({ aim: 'scripted', fps: 25, frameDt: dt(25), frameJitter: 0 });
    // the helper writes its own Fast setting's frame time: no site rate with it
    expect(S.harvestOptions()).toEqual({ apply_layout: true, launch_if_closed: true, fixed_frame: true, fast: true });
    // off (the default), or with the fixed frame time off: as before
    S.helperStatus.value = status({ fast: false });
    expect(S.simFps.value).toMatchObject({ fps: 165, from: 'yours' });
    S.helperStatus.value = status({ fast: true, on: false });
    expect(S.fastHarvest.value).toBe(false);
    expect(S.harvestOptions()).toEqual({ apply_layout: true, launch_if_closed: true });
    S.helperStatus.value = status(); // an older helper: no fast field
    expect(S.fastHarvest.value).toBe(false);
  });

  it('the rate the helper picks (exact at the monitor\'s 240 Hz: 172 fps) is the one simulated and harvested at; no picker', () => {
    S.fpsOverride.value = 165; // a rate typed in Manual mode never overrides the helper's pick
    S.helperStatus.value = status({ rate: { fps: 172, refresh_hz: 240, safe_secs: 32768 }, held_fps: 233.4 });
    expect(S.helperFixed.value).toMatchObject({ rate: { fps: 172, refresh: 240 }, held: 233.4 });
    expect(S.simFps.value).toEqual({ fps: 172, from: 'picked', jitter: 0, double: 0, triple: 0, dt: dt(172) });
    expect(S.searchScoreOpts()).toMatchObject({ aim: 'scripted', fps: 172, frameDt: dt(172), frameJitter: 0 });
    expect(S.harvestOptions()).toEqual({ apply_layout: true, launch_if_closed: true, fixed_frame: true, fps: 172 });
    // the Fast harvest still wins
    S.helperStatus.value = status({ rate: { fps: 172, refresh_hz: 240 }, fast: true, fast_hz: 25 });
    expect(S.simFps.value).toMatchObject({ fps: 25, from: 'fast' });
    // a malformed rate is no rate: as before
    S.helperStatus.value = status({ rate: { fps: 'x' } });
    expect(S.helperFixed.value?.rate).toBeNull();
    expect(S.simFps.value).toMatchObject({ fps: 165, from: 'yours' });
  });

  it('the helper\'s own rate only when the site has none, or the game runs on another PC', () => {
    S.screenFps.value = null;
    S.helperStatus.value = status({}, 'local', 239.6);
    expect(S.simFps.value).toMatchObject({ fps: 240, from: 'helper', dt: dt(240) });
    S.screenFps.value = 60;
    S.helperStatus.value = status({}, 'remote', 239.6);
    expect(S.simFps.value).toMatchObject({ fps: 240, from: 'helper' });
  });

  it('switched off, aimed by hand, or an older helper: simulated and harvested as before', () => {
    for (const off of [status({ on: false }), status({ available: false })]) {
      S.helperStatus.value = off;
      expect(S.simFps.value).toMatchObject({ fps: 240, from: 'helper', double: 0.08 });
      expect(S.searchScoreOpts().frameDt).toBeUndefined();
      expect(S.harvestOptions()).toEqual({ apply_layout: true, launch_if_closed: true });
    }
    S.helperStatus.value = status();
    S.setPlayMode('manual');
    expect(S.simFps.value).toEqual({ fps: 144, from: 'screen' });
    expect(S.harvestOptions()).toMatchObject({ fixed_frame: true, fps: 144 });
    S.playMode.value = 'auto'; // aimed by hand in Fully automated: the helper's own unsnapped rate is never sent as the site's
    S.helperStatus.value = status({}, 'local', 239.6);
    expect(S.simFps.value).toMatchObject({ fps: 239.6, from: 'helper' });
    expect(S.harvestOptions()).not.toHaveProperty('fps');
    S.helperStatus.value = null;
    S.setPlayMode('auto');
    expect(S.simFps.value).toEqual({ fps: 144, from: 'screen' });
  });
});

describe('the coming harvest\'s stock (launchSecs, engine/launchAt.ts)', () => {
  // the save written at the moment the test runs (not when the file is collected: a full run starts seconds later)
  const s2040Now = () => { const now = new Date(); return (now.getTime() - now.getTimezoneOffset() * 60000) / 1000 - Date.UTC(2040, 0, 1) / 1000 + 4 * 86400; };
  const status = { version: '0.2.36', mode: 'local', game_running: true, save_path: '', save_mtime: 0, save_sha1: '', cloud_synced: true,
    backups: 0, job: null, frame_rate: { fps: 172, jitter: 0, double: 0, triple: 0, source: 'settings' },
    fixed_frame: { available: true, on: true, fps: null } } as never;

  it('in helper aim the search, its previews and the layout accepted all score at it; by hand never', async () => {
    S.helperStatus.value = status;
    S.setPlayMode('auto');
    S.town.value = { saved: { seconds_since_2040: s2040Now(), world_time: 0, last_harvest_world_time: 0 } } as never;
    S.launchAt.value = 500;
    expect(S.searchScoreOpts()).toMatchObject({ aim: 'scripted', launchSecs: 500 });
    expect(S.scoreOpts()).toMatchObject({ launchSecs: 500 });
    // a search counts it again from now (the save was written just now: 0 s + 180), and the editor keeps that value
    search.mockClear();
    void S.runSearch({ ...S.searchScoreOpts(), seed: 1 }, () => undefined);
    await Promise.resolve();
    const ls = (search.mock.calls[0][2] as { launchSecs?: number }).launchSecs;
    expect(ls).toBeGreaterThanOrEqual(180);
    expect(ls).toBeLessThanOrEqual(181);
    expect(S.scoreOpts()).toMatchObject({ launchSecs: ls });
    S.stopSearch();
    S.setPlayMode('manual');
    expect(S.searchScoreOpts()).not.toHaveProperty('launchSecs');
    S.helperStatus.value = null;
  });
});
