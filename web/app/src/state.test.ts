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
    await vi.waitFor(() => expect(evaluate).toHaveBeenCalled());
    expect(evaluate.mock.lastCall).toMatchObject([S.layout.value, proposal.planned, { launch, staff: { 900: 'kCogitator' } }]);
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
