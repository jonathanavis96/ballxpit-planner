// App state: the loaded town, the layout being edited (with undo), the live score, and settings.
import { batch, computed, effect, signal } from '@preact/signals';
import { engine } from './engine';
import { setNativeSearch } from './engine/local';
import type { AimMode, EconInfo, Evaluation, LaunchExact, Layout, MapInfo, PlannedBuilding, Plan, PlayerGoal, SearchOpts, SearchProgress, SearchResult, StaffPlan, Town, WorldLaunch } from './engine';
import type { ScoredRate } from './engine/types';
import { HARVEST_NOW, HelperError, helperBase, mockHelper, pairHelper, readPairLink, realHelper, updateNews, type HarvestOptions, type Helper, type HelperStatus, type Job } from './helper/client';
import { localNetworkState, offlineMessage, type LocalNetworkState } from './lib/localNetwork';
import { FAST_HZ, fixedFrameDt, measureRefreshRate, snapRate } from './lib/framerate';
import { evaluateOnce } from './lib/replay';
import { launchSecsOf } from './engine/launchAt';
import { hutChanges, hutPlanKeys, staffingChanges, staffPlanKeys } from './lib/staffing';
import { foundKeeper, forgetFound, storedFound, type StoredFound } from './lib/foundStore';
import { hutPlanOf, KEEP_BEST, staffPlanOf } from './engine/types';
import { createSaveWatch, sameBuildings, startSaveWatch, type WatchSource } from './lib/saveWatch';
import type { SaveHandle } from './lib/savePicker';
import { checkSiteVersion } from './lib/siteVersion';

export type Route = 'start' | 'town' | 'optimise' | 'apply' | 'upgrades' | 'characters' | 'harvest';
/** The tabs: the three steps in order (numbered), then the rest after a gap. The harvest sheet has no tab of its own: the
 *  result shows the replay, and Town links to it. */
export const ROUTES: { id: Route; label: string; step?: number }[] = [
  { id: 'town', label: 'Town', step: 1 },
  { id: 'optimise', label: 'Optimise', step: 2 },
  { id: 'apply', label: 'Apply', step: 3 },
  { id: 'upgrades', label: 'Buy next' },
  { id: 'characters', label: 'Characters' },
];

const hashRoute = (): Route => {
  const h = location.hash.replace(/^#\/?/, '') as Route;
  return ['start', 'town', 'optimise', 'apply', 'upgrades', 'characters', 'harvest'].includes(h) ? h : 'start';
};
export const route = signal<Route>(hashRoute());
addEventListener('hashchange', () => { route.value = hashRoute(); });
export const go = (r: Route) => { location.hash = `#/${r}`; };

// ---- how the town is shown, and how the player harvests ----
const stored = <T extends string>(key: string, ok: readonly T[], dflt: T): T => {
  const v = localStorage.getItem(key) as T | null;
  return v && ok.includes(v) ? v : dflt;
};
/** Map (top-down plan, for editing) or 3D (an orbitable model of the same town). */
export const view = signal<'map' | '3d'>(stored('view', ['map', '3d'] as const, 'map'));
/** The proposal's tab on the Optimise sheet (the demo's walk-through turns it too). */
export const optimiseTab = signal<'harvest' | 'compare' | 'steps' | 'aim'>('harvest');
effect(() => { localStorage.setItem('view', view.value); });
/** Manual (download the save, aim by hand) or Fully automated (the helper writes the save and aims). */
export const playMode = signal<'manual' | 'auto'>(stored('playMode', ['manual', 'auto'] as const, 'manual'));
effect(() => { localStorage.setItem('playMode', playMode.value); });
/** Which aim the score and the search assume: a person aiming by eye, or the helper aiming exactly. */
export const aimMode = signal<AimMode>(stored('aimMode', ['human', 'scripted'] as const, 'human'));
effect(() => { localStorage.setItem('aimMode', aimMode.value); });
/** The player chose who aims (the aim switch, Manual or Fully automated): a helper that connects then leaves it alone. */
const aimChosen = signal(localStorage.getItem('aimChosen') === '1');
effect(() => { if (aimChosen.value) localStorage.setItem('aimChosen', '1'); });
/** Who aims, as the player picks it. */
export function chooseAim(mode: AimMode, choose = true): void {
  if (choose) aimChosen.value = true;
  aimMode.value = mode;
}
/** Switch play mode and the aim it implies together: Manual aims by hand, Fully automated lets the helper aim. */
export function setPlayMode(mode: 'manual' | 'auto', choose = true): void {
  playMode.value = mode;
  chooseAim(mode === 'auto' ? 'scripted' : 'human', choose);
}

// ---- the game's frame rate: the simulated bounce paths depend on it (lib/framerate.ts) ----
/** This browser's refresh rate (requestAnimationFrame, median over about 1 s): Manual mode's default. */
export const screenFps = signal<number | null>(null);
/** Measured when the page opens; a tab opened in the background cannot tell (frames are throttled), so it is measured
 *  when the player first looks at it. */
function measureScreen(): void {
  void measureRefreshRate().then((r) => { if (r) screenFps.value = r; });
}
measureScreen();
if (typeof document !== 'undefined') document.addEventListener?.('visibilitychange', () => { if (document.visibilityState === 'visible' && !screenFps.value) measureScreen(); });
/** The frame rate, frame-time jitter and shares of doubled / tripled frames (a missed VSync) the helper reports for the
 *  player's game (its status; Fully automated). */
export const helperFps = signal<{ fps: number; jitter: number | null; double: number | null; triple: number | null } | null>(null);
const storedFps = Number(localStorage.getItem('simFps'));
/** The player's own frame rate, when they changed it (kept in this browser); null: automatic. */
export const fpsOverride = signal<number | null>(storedFps > 0 ? storedFps : null);
effect(() => { if (fpsOverride.value) localStorage.setItem('simFps', String(fpsOverride.value)); else localStorage.removeItem('simFps'); });
/** What the helper says about the fixed frame time (its status): it can set it, the switch, the rate it was last sent, and
 *  whether the game runs on this PC (this screen's rate is the game's then). null: no helper, or one from before it. */
export const helperFixed = signal<{ available: boolean; on: boolean; fps: number | null; here: boolean; fast: boolean;
  /** the rate the helper picks for its harvests (the highest exact rate at or below the monitor's refresh rate), null:
   *  an older helper, or the refresh rate is not known */
  rate: { fps: number; refresh: number | null } | null;
  /** the rate the game held through recent harvests: information only */
  held: number | null } | null>(null);
/** The Fast harvest is on (the helper keeps the setting, fixed frame time on): every harvest the helper aims, and every
 *  simulation here, at 1/25 s of game time a frame (FAST_HZ). */
export const fastHarvest = computed(() => !!helperFixed.value?.available && helperFixed.value.on && helperFixed.value.fast);
/** The harvest runs at a fixed frame time (the helper aims and fixes it): every simulated frame is exactly that long. */
export const fixedFrame = computed(() => aimMode.value === 'scripted' && !!helperFixed.value?.available && helperFixed.value.on);
/** The frame rate every harvest is simulated at, and where it came from: the player's choice, the helper's report of
 *  the running game (Fully automated), or this screen's rate (Manual, and Fully automated until the helper reports).
 *  With a fixed frame time (dt) it is also THE rate the helper fixes the harvest at: the player's choice, else this screen's
 *  when the game runs on this PC, else the helper's own (a common rate).
 *  null: none known yet (the engine's own default). */
export const simFps = computed<{ fps: number; jitter?: number; double?: number; triple?: number; dt?: number; from: 'yours' | 'helper' | 'screen' | 'fast' | 'picked' } | null>(() => {
  const h = helperFps.value;
  if (fixedFrame.value && fastHarvest.value) return { fps: FAST_HZ, from: 'fast', jitter: 0, double: 0, triple: 0, dt: fixedFrameDt(FAST_HZ) };
  // the helper picks the rate (4 Dec): the highest one at or below the monitor's whose launch gap stays exact; not changed here
  const picked = helperFixed.value?.rate?.fps;
  if (fixedFrame.value && picked) return { fps: picked, from: 'picked', jitter: 0, double: 0, triple: 0, dt: fixedFrameDt(picked) };
  if (fixedFrame.value) {
    const screen = screenFps.value ? { fps: screenFps.value, from: 'screen' as const } : null;
    const own = h ? { fps: snapRate(h.fps), from: 'helper' as const } : null;
    const f = fpsOverride.value ? { fps: fpsOverride.value, from: 'yours' as const } : helperFixed.value!.here ? screen ?? own : own ?? screen;
    return f ? { ...f, jitter: 0, double: 0, triple: 0, dt: fixedFrameDt(f.fps) } : null;
  }
  if (fpsOverride.value) return { fps: fpsOverride.value, from: 'yours' };
  if (playMode.value === 'auto' && h) return { fps: h.fps, ...(h.jitter != null ? { jitter: h.jitter } : {}),
    ...(h.double != null ? { double: h.double } : {}), ...(h.triple != null ? { triple: h.triple } : {}), from: 'helper' };
  return screenFps.value ? { fps: screenFps.value, from: 'screen' } : null;
});
export const reducedMotion = signal(matchMedia('(prefers-reduced-motion: reduce)').matches);
matchMedia('(prefers-reduced-motion: reduce)').addEventListener?.('change', (e) => { reducedMotion.value = e.matches; });

// ---- the save ----
export const town = signal<Town | null>(null);
export const map = signal<MapInfo | null>(null);
export const original = signal<Uint8Array | null>(null);
export const fileName = signal<string>('meta1.yankai');
export const originalSha1 = signal<string | null>(null);
export const loadError = signal<string | null>(null);
export const loading = signal(false);

// ---- the layout being edited ----
/** The launch the layout is meant to be harvested from, when it is not the save's own: the launch x, aim and worker
 *  order an accepted search proposal was found (and scored) with, and who works where. */
export interface TunedLaunch extends StaffPlan { launch: WorldLaunch; launchExact?: LaunchExact; staff?: Record<number, string>;
  /** the layout as the search found it: what the page calls the search's and what the player moved since */
  found?: Layout }
interface Snap { layout: Layout; planned: PlannedBuilding[]; tuned: TunedLaunch | null }
export const layout = signal<Layout>({});
export const planned = signal<PlannedBuilding[]>([]);
/** null: score at the save's own launch */
export const tuned = signal<TunedLaunch | null>(null);
const past = signal<Snap[]>([]);
const future = signal<Snap[]>([]);
export const canUndo = computed(() => past.value.length > 0);
export const canRedo = computed(() => future.value.length > 0);

export function saveLayout(): Layout {
  const out: Layout = {};
  for (const b of map.value?.buildings ?? []) if (!b.planned) out[b.id] = { x: b.x, y: b.y, rot: b.rot };
  return out;
}

const snap = (): Snap => ({ layout: layout.value, planned: planned.value, tuned: tuned.value });
function restore(s: Snap) {
  layout.value = s.layout;
  planned.value = s.planned;
  tuned.value = s.tuned;
}

/** A new editor state (undoable). The tuned launch stays as it is unless `nextTuned` is given. */
export function commit(next: Layout, nextPlanned: PlannedBuilding[] = planned.value, nextTuned: TunedLaunch | null = tuned.value) {
  batch(() => {
    past.value = [...past.value.slice(-199), snap()];
    future.value = [];
    restore({ layout: next, planned: nextPlanned, tuned: nextTuned });
  });
}
export function undo() {
  const p = past.value.at(-1);
  if (!p) return;
  batch(() => {
    future.value = [snap(), ...future.value];
    past.value = past.value.slice(0, -1);
    restore(p);
  });
}
export function redo() {
  const f = future.value[0];
  if (!f) return;
  batch(() => {
    past.value = [...past.value, snap()];
    future.value = future.value.slice(1);
    restore(f);
  });
}
export const resetToSave = () => commit(saveLayout(), [], null);
/** Score and plan at the save's own launch again (undoable). */
export const clearTunedLaunch = () => commit(layout.value, planned.value, null);

// ---- settings that change the score ----
export const scaffold = signal<number[]>([]);
export const noReserve = signal(false);

// ---- how the economy model scores (ignored by the older weighted score) ----
export interface Scoring { lookaheadLevels: number; harvestsPerHour: number | null; values: Record<string, number> }
const savedScoring = (() => { try { return JSON.parse(localStorage.getItem('scoring') ?? 'null'); } catch { return null; } })();
// the abilities and harvests-an-hour inputs are gone (worked out from the save): what an earlier visit stored for them is dropped
export const scoring = signal<Scoring>({ lookaheadLevels: 0, harvestsPerHour: null, values: savedScoring?.values ?? {} });
effect(() => { localStorage.setItem('scoring', JSON.stringify(scoring.value)); });
export const econ = signal<EconInfo | null>(null);
// ---- what the player is saving for: picked on the Optimise screen before the search (default construction first) ----
/** One goal for every search (the three-way choice is gone): build sites first, then the rest. */
export const goal = signal<PlayerGoal>('build');
effect(() => { localStorage.setItem('goal', goal.value); });
/** Score options without the tuned launch: what a search starts from (the save's launch, as layout.py does), in the
 *  chosen aim mode. */
/** Helper aim's one exact run at the coming harvest's stock (engine/launchAt.ts, layout_now.py --launch-secs): seconds
 *  after the save, fixed when the save is read and again when a search starts, so the search, its previews and the
 *  layout accepted all score the same harvest. undefined: the save has no clock (each tile's median stock). */
export const launchAt = signal<number | undefined>(undefined);
const launchSecsOpt = (aim: string | undefined) => (aim === 'scripted' && launchAt.value !== undefined ? { launchSecs: launchAt.value } : {});
export const searchScoreOpts = () => ({ ...launchSecsOpt(aimMode.value), scaffold: scaffold.value, ...scoring.value, harvestsPerHour: scoring.value.harvestsPerHour ?? undefined,
  aim: aimMode.value, goal: goal.value, fps: simFps.value?.fps, frameJitter: simFps.value?.jitter,
  frameDouble: simFps.value?.double, frameTriple: simFps.value?.triple, frameDt: simFps.value?.dt,
  // the player walks to the launch only when nothing can write it (no save file here, no helper): then hand aim keeps
  // to the walkable x (engine-rs ScoreCtx.walk_to_launch)
  ...(launchWritten() ? {} : { walkToLaunch: true }) });
/** The plan's launch (a search's launch_exact) differs from the save's own: writing it is a change by itself. */
export const launchChanged = computed(() => {
  const le = tuned.value?.launchExact, own = town.value?.last_harvest;
  if (!le) return false;
  return !own || Math.abs(own.x - le.x_world) > 1e-4 || Math.abs(own.aim[0] - le.aim[0]) > 1e-6 || Math.abs(own.aim[1] - le.aim[1]) > 1e-6;
});
/** The launch goes into the save: the new save written here (a save file is open) or the helper's harvest. */
export const launchWritten = () => !!original.value || !!readyHelper.value;
/** Score options for the layout being edited: at the tuned launch and Gold Mine staff when an accepted proposal
 *  brought them (state.tuned), so the editor scores it as the search did. */
export const scoreOpts = () => {
  const t = tuned.value;
  return { ...searchScoreOpts(), ...(t ? { launch: t.launch, ...(t.staff ? { staff: t.staff } : {}), ...(t.staffing ? { staffing: t.staffing } : {}), ...(t.hutAim ? { hutAim: t.hutAim } : {}) } : {}) };
};
async function refreshEcon() {
  if (!map.value) return;
  try { econ.value = await engine.econ(scoreOpts()); } catch { econ.value = null; }
}

// ---- live evaluation ----
export const evaluation = signal<Evaluation | null>(null);
export const evalError = signal<string | null>(null);
let evalSeq = 0;
let evalTimer: number | undefined;
export function reevaluate(delay = 0) {
  if (!map.value) return;
  clearTimeout(evalTimer);
  evalTimer = window.setTimeout(async () => {
    const seq = ++evalSeq;
    try {
      let ev = await evaluateOnce(layout.value, planned.value, scoreOpts(), town.value);
      // with a search's launch (or staff) in use, "the save" is still what the town makes now at its own launch, the
      // Town sheet's figure (the maintainer's decision, 4 Dec): one number everywhere, so a gain is income gained
      if (tuned.value) ev = { ...ev, save: (await evaluateOnce(saveLayout(), [], searchScoreOpts(), town.value)).score };
      if (seq === evalSeq) { evaluation.value = ev; evalError.value = null; }
    } catch (e) {
      if (seq === evalSeq) evalError.value = (e as Error).message;
    }
  }, delay);
}
effect(() => {
  void layout.value; void planned.value; void tuned.value; void scaffold.value; void scoring.value; void aimMode.value; void goal.value;
  void simFps.value;
  reevaluate(0);
});
effect(() => { void scoring.value; void map.value; void simFps.value; void refreshEcon(); });

/** Score a layout without touching the editor (drag preview). */
export const preview = signal<Evaluation | null>(null);

// ---- selection ----
export const selected = signal<number | null>(null);

// ---- optimise ----
export const proposal = signal<SearchResult | null>(null);
/** The last search's result on the open save, used or not: the Optimise sheet shows it whenever it is opened again (from
 *  Apply, another sheet, a reload: lib/foundStore.ts) until the save changes, a new search starts or it is discarded. */
export const lastResult = signal<SearchResult | null>(null);
/** The player asked to search again: Optimise shows its form, with the last result a click away, until a search starts. */
export const searchAgain = signal(false);
/** Make a result the proposal and the last result (a search's end, a kept one shown again). */
function showResult(p: SearchResult | null) {
  batch(() => { proposal.value = p; lastResult.value = p; searchAgain.value = false; });
}
/** Forget the last result (Discard): the proposal, the kept copy in the browser and the one Optimise shows again. */
export function discardResult() {
  forgetFound();
  batch(() => { proposal.value = null; lastResult.value = null; searchAgain.value = false; });
}

/** The launch a proposal was found and scored at (its evaluation's, else the search's), or null for the save's. */
export function proposalLaunch(p: SearchResult): TunedLaunch | null {
  const launch = p.evaluation.sim?.launch ?? p.launch;
  if (!launch) return null;
  const launchExact = p.evaluation.sim?.launchExact ?? p.launchExact;
  const staff = p.evaluation.sim?.staff;
  return { launch, ...(launchExact ? { launchExact } : {}), ...(staff && Object.keys(staff).length ? { staff } : {}),
    ...staffPlanOf(p.staffing ? p : p.evaluation.sim), ...hutPlanOf(p) };
}

/** The rate the search scores at right now (simFps): the Fast harvest's 25 Hz, the exact rate the helper fixes, or the
 *  player's. Null when none is known yet (the engine's own default). */
export function scoredRateNow(): ScoredRate | null {
  const f = simFps.value;
  return f ? { fps: f.fps, ...(f.dt ? { dt: f.dt } : {}), fast: f.from === 'fast' } : null;
}
/** One short phrase for a rate: "25 Hz, the Fast harvest's rate" or "172 Hz, the exact rate your harvests run at". */
export function rateText(r: ScoredRate): string {
  if (r.fast) return `${FAST_HZ} Hz, the Fast harvest's rate`;
  return `${Math.round(r.fps)} Hz${r.dt ? ', the exact rate your harvests run at' : ', your frame rate'}`;
}
/** The rate in a few words: "25 Hz (Fast harvest)" or "172 Hz". */
export function rateShort(r: ScoredRate): string {
  return r.fast ? `${FAST_HZ} Hz (Fast harvest)` : `${Math.round(r.fps)} Hz`;
}
/** The rate a result was scored at, when the search would score at another one now (the Fast harvest switched since):
 *  its numbers are for harvests that will not run that way (trapdrop, 7 Dec). Null when they match or either is unknown. */
export function staleRate(p: SearchResult | null): { then: ScoredRate; now: ScoredRate } | null {
  const then = p?.scoredAt, now = scoredRateNow();
  if (!then || !now) return null;
  const same = then.fast === now.fast && (then.dt && now.dt ? Math.abs(then.dt - now.dt) < 1e-9 : Math.round(then.fps) === Math.round(now.fps));
  return same ? null : { then, now };
}

let searchRun: AbortController | null = null;
/** A search is running (or the best layout of a stopped one is being scored), whatever sheet is open. */
export const searching = signal(false);

/** Search from the layout being edited. One search at a time: starting one drops the last. Its result becomes the
 *  proposal only while it is still the current search (no newer one, no other save loaded); a stopped search's result is
 *  the best layout it had found (an AbortError when it had none). */
export async function runSearch(opts: SearchOpts, onProgress: (p: SearchProgress) => void): Promise<SearchResult | null> {
  void checkSiteVersion(); // a page older than the site says so (the bar in app.tsx); the search itself does not wait
  dropSearch();
  const ac = new AbortController();
  searchRun = ac;
  showSeq++;
  // a new search drops the last result (it stays shown until then: Search again)
  batch(() => { searching.value = true; lastResult.value = null; searchAgain.value = false; });
  // what a search finds also goes to the browser's storage, so a tab that dies or is closed does not lose it
  // the coming harvest counted from now (layout_now.py counts from the search's start too); the evaluations after it use it
  launchAt.value = launchSecsOf(town.value?.saved);
  opts = { ...opts, launchSecs: undefined, ...launchSecsOpt(opts.aim) };
  const keeper = demo.value ? null : foundKeeper(originalSha1, opts);
  const scoredAt = scoredRateNow();
  try {
    const found = await engine.search(layout.value, planned.value, opts, (p) => {
      if (searchRun !== ac) return; // dropped: another save or another search
      keeper?.progress(p);
      onProgress(p);
    }, ac.signal);
    const res: SearchResult = scoredAt ? { ...found, scoredAt } : found;
    if (searchRun !== ac || (ac.signal.aborted && ac.signal.reason !== KEEP_BEST)) return null;
    keeper?.result(res);
    showResult(res);
    return res;
  } finally {
    if (searchRun === ac) { searchRun = null; searching.value = false; }
  }
}

/** Stop the running search and keep the best layout it found (the Stop button, leaving Optimise). */
export function stopSearch() {
  searchRun?.abort(KEEP_BEST);
}
/** End the running search and drop what it found (another save loaded, a new search, the demo starts or ends). */
export function dropSearch() {
  const ac = searchRun;
  searchRun = null;
  searching.value = false;
  ac?.abort();
}

/** The layout the last search on this save found, kept in the browser (lib/foundStore.ts): offered again when the page was
 *  closed or stopped answering before it was used. Null once it is the editor's layout, or discarded. */
export const keptFound = computed<StoredFound | null>(() => {
  const f = storedFound.value;
  if (!f || demo.value || f.sha1 !== originalSha1.value || proposal.value || searching.value) return null;
  const same = Object.entries(f.layout).every(([id, p]) => {
    const q = layout.value[Number(id)];
    return q && q.x === p.x && q.y === p.y && (q.rot - p.rot) % 4 === 0;
  });
  // a kept layout that moves nothing may still change who works where
  // (and may only turn a Gatherer's Hut)
  return same && (!f.staffingChanges?.length || tuned.value?.staffing) && (!hutChanges(town.value, f).length || tuned.value?.hutAim) && f.planned.length === planned.value.length ? null : f;
});
let showSeq = 0;
/** Make the kept layout the proposal again: scored now, at the launch and settings it was found with. */
export async function showKeptFound(f: StoredFound): Promise<void> {
  const gen = original.value, seq = ++showSeq;
  const l = { ...layout.value, ...f.layout };
  const evaluation = await engine.evaluate(l, f.planned, { ...searchScoreOpts(), aim: f.aim ?? aimMode.value, launch: f.launch, staff: f.staff, ...(f.staffing ? { staffing: f.staffing } : {}), ...(f.hutAim ? { hutAim: f.hutAim } : {}) });
  // another save, a search, Forget it or another proposal came first: it is not shown over them
  if (original.value !== gen || seq !== showSeq || searching.value || proposal.value || demo.value || storedFound.value?.at !== f.at) return;
  showResult({ layout: f.layout, planned: f.planned, evaluation, iters: f.iters, movesPerSec: 0, launch: f.launch, ...staffPlanOf(f), ...(f.stopped ? { stopped: true } : {}) });
}

/** What a result's button asked the Apply sheet to open at once: its send-and-harvest or its send question. */
export const sendAsked = signal<'harvest' | 'send' | null>(null);
/** The result the layout in the editor came from, so Apply can go back to it. */
const taken = signal<{ p: SearchResult; now: Snap; before: Snap } | null>(null);
const sameSnap = (a: Snap | undefined, b: Snap) => !!a && a.layout === b.layout && a.planned === b.planned && a.tuned === b.tuned;
/** Only while the editor holds exactly what accepting put there, on top of what was there: one undo then gives back what was
 *  there before. A later edit, also one moved back by hand, ends it until it is undone. */
export const canGoBackToResult = computed(() => !!taken.value && !proposal.value
  && sameSnap({ layout: layout.value, planned: planned.value, tuned: tuned.value }, taken.value.now) && sameSnap(past.value.at(-1), taken.value.before));
export function backToResult() {
  const p = taken.value?.p;
  if (!p || !canGoBackToResult.value) return;
  undo();
  batch(() => { showResult(p); taken.value = null; sendAsked.value = null; });
  // scored again: the game may have saved newer levels or upgrades since it was accepted (lib/saveWatch.ts keeps it)
  void rescoreProposal();
  go('optimise');
}

/** The editor holds exactly what using this result put there: Optimise's actions then only go on to Apply or the Town,
 *  without putting it into the editor again (an extra undo step over the same layout). */
/** What the layout in the editor leaves unbuilt by the check of the search that found it (SearchResult.leaves): the
 *  result shown, else the one in use while the editor still holds it; null for a layout from anywhere else. */
export const layoutLeaves = computed(() => {
  const p = proposal.value ?? (taken.value && resultInUse(taken.value.p) ? taken.value.p : null);
  return p?.leaves ?? null;
});

export function resultInUse(p: SearchResult | null): boolean {
  return !!p && !proposal.value && taken.value?.p === p && sameSnap({ layout: layout.value, planned: planned.value, tuned: tuned.value }, taken.value.now);
}

/** Use a search proposal: its layout, planned buildings and the launch it was scored at go into the editor (undoable). */
export function acceptProposal(p: SearchResult) {
  const l = { ...layout.value, ...p.layout }, t = proposalLaunch(p);
  const before = snap();
  commit(l, p.planned, t && { ...t, found: l });
  taken.value = { p, now: snap(), before };
  proposal.value = null;
}

// ---- loading a save ----
/** Where the open save came from, so the page can follow it when the game writes it again (lib/saveWatch.ts): the
 *  helper it was read from, or the file the player granted (a file from the plain file input cannot be read again). */
export type SaveSource = { kind: 'helper'; h: Helper } | { kind: 'file'; handle: SaveHandle };
export const saveSource = signal<SaveSource | null>(null);
/** The open save was read again by itself, newer from the game: when (ms) and whether the editor's changes stayed. */
export const autoLoaded = signal<{ at: number; kept: boolean } | null>(null);

/** Open a save. `source`: where it came from (followed from then on), none: not followed. `auto`: the game wrote a newer
 *  save of the town that is open (lib/saveWatch.ts): no sheet changes, a save that cannot be read leaves the open one
 *  as it is and shows no error, and when the buildings stand where they stood the editor's changes, the launch, a
 *  search result and the undo history stay. Resolves to whether the save opened. */
export async function loadSave(bytes: Uint8Array, name = 'meta1.yankai',
  opts: { applied?: boolean; auto?: boolean; manual?: boolean; source?: SaveSource | null } = {}): Promise<boolean> {
  const quiet = !!opts.auto && !opts.manual; // the watch's own read: no error shown
  if (!opts.auto) dropSearch();
  // after the helper wrote the edited layout: the save has its positions but not its launch or planned buildings
  const kept = opts.applied ? { tuned: tuned.value, planned: planned.value } : { tuned: null, planned: [] };
  const wasMap = map.value;
  loading.value = true;
  if (!quiet) loadError.value = null;
  try {
    const r = await engine.load(bytes);
    const keep = !!opts.auto && sameBuildings(wasMap?.buildings, r.map.buildings) && map.value === wasMap;
    if (!opts.auto || !keep) dropSearch(); // one started while the save was being read ran on the last save
    batch(() => {
      original.value = bytes;
      originalSha1.value = null;
      fileName.value = name;
      town.value = r.town;
      launchAt.value = launchSecsOf(r.town.saved);
      econ.value = r.econ;
      map.value = r.map;
      saveSource.value = opts.source ?? null;
      autoLoaded.value = opts.auto && !opts.manual ? { at: Date.now(), kept: keep } : null;
      loadError.value = null;
      // the save says what is under construction; marks made on the last save no longer apply
      scaffold.value = [];
      if (keep) return;
      past.value = [];
      future.value = [];
      layout.value = {};
      planned.value = kept.planned;
      tuned.value = kept.tuned;
      proposal.value = null;
      lastResult.value = null;
      searchAgain.value = false;
      taken.value = null;
      sendAsked.value = null;
      selected.value = null;
      evaluation.value = null;
      layout.value = saveLayout();
    });
    if (keep) { reevaluate(0); void rescoreProposal(); } // the same layouts scored on the newer save (levels, stock, upgrades)
    sha1Hex(bytes).then((h) => { if (original.value === bytes) originalSha1.value = h; }).catch(() => undefined);
    if (route.value === 'start' && !opts.auto) go('town');
    return true;
  } catch (e) {
    if (!quiet) loadError.value = (e as Error).message;
    return false;
  } finally {
    loading.value = false;
  }
}
/** A search result kept over a newer save of the same town (loadSave's auto): scored again on it, at the launch and staff
 *  it was found with, as a new object so every preview that hangs on it (Optimise's comparison, its harvest) runs again. */
async function rescoreProposal() {
  const p = proposal.value ?? lastResult.value;
  if (!p) return;
  const t = proposalLaunch(p), gen = original.value;
  try {
    const evaluation = await engine.evaluate({ ...layout.value, ...p.layout }, p.planned, { ...searchScoreOpts(),
      ...(t ? { launch: t.launch, ...(t.staff ? { staff: t.staff } : {}), ...(t.staffing ? { staffing: t.staffing } : {}), ...(t.hutAim ? { hutAim: t.hutAim } : {}) } : {}) });
    if (original.value !== gen) return;
    const q = { ...p, evaluation };
    batch(() => {
      if (proposal.value === p) proposal.value = q;
      if (lastResult.value === p) lastResult.value = q;
      if (taken.value?.p === p) taken.value = { ...taken.value, p: q };
    });
  } catch {
    // it cannot be scored on this save: not shown with old figures
    if (original.value === gen) batch(() => { if (proposal.value === p) proposal.value = null; if (lastResult.value === p) lastResult.value = null; });
  }
}
export async function sha1Hex(bytes: Uint8Array): Promise<string> {
  const d = await crypto.subtle.digest('SHA-1', bytes as BufferSource);
  return [...new Uint8Array(d)].map((x) => x.toString(16).padStart(2, '0')).join('');
}

/** Read the save the helper just wrote from the edited layout. The save still holds none of
 *  the planned buildings and may hold its old launch: the tuned launch (worker order, staffing) and the planned
 *  buildings are kept. */
export const loadAppliedSave = (bytes: Uint8Array, source: SaveSource | null = null) => loadSave(bytes, 'meta1.yankai', { applied: true, source });

export const movedIds = computed(() => evaluation.value?.relations.moved ?? []);

/** Where the layout in the editor came from: the search, the search and then the player's own moves, or the player. */
export const layoutFrom = computed<'search' | 'search-edited' | 'edits'>(() => {
  const f = tuned.value?.found;
  if (!f) return 'edits';
  const l = layout.value, ids = new Set([...Object.keys(f), ...Object.keys(l)].map(Number));
  return [...ids].every((i) => f[i]?.x === l[i]?.x && f[i]?.y === l[i]?.y && f[i]?.rot === l[i]?.rot) ? 'search' : 'search-edited';
});

/** The buildings of the save whose worker the layout in the editor changes. */
export const workerChanges = computed(() => staffingChanges(town.value, tuned.value));

/** The plan for the save writer: every building's final position (contract `Plan`). */
export function currentPlan(): Plan {
  const t = new Map((map.value?.buildings ?? []).map((b) => [b.id, b.type]));
  const tl = tuned.value;
  return {
    // the launch to harvest from, as layout.py writes it into a plan (launch, launch_exact, staff, staffing,
    // staffing_changes, crew, hut_aim): the helper writes the worker order and who works where; the browser's own save writer
    // reads only `final`
    ...(tl ? {
      launch: { x_world: tl.launch.x, aim: tl.launch.aim, ...(tl.launch.order ? { order: tl.launch.order } : {}) },
      ...(tl.launchExact ? { launch_exact: tl.launchExact } : {}),
      ...(tl.staff ? { staff: tl.staff } : {}),
      ...staffPlanKeys(town.value, tl),
      ...hutPlanKeys(tl),
    } : {}),
    final: [
      ...Object.entries(layout.value).map(([id, p]) => ({ id: Number(id), type: t.get(Number(id)), pos: [p.x, p.y, p.rot] as [number, number, number] })),
      ...planned.value.map((p) => ({ id: p.id, type: p.type, pos: [p.x, p.y, p.rot] as [number, number, number], planned: true })),
    ],
  };
}

// ---- the demo: a bundled sample town (src/lib/demo.ts), and a simulated helper for Fully automated ----
/** The sample town is loaded (Try the demo), not a save of the player's own. */
export const demo = signal(false);
const params = new URLSearchParams(location.search);
/** The helper is simulated in the page (the demo's Fully automated walk-through; ?helper=demo for screenshots). */
export const simHelper = signal(params.get('helper') === 'demo');

// ---- helper ----
// A double-click on the helper opens this page at #pair=<one-time code>: take the code and clear it from the address
// bar (and from history) before anything else, then swap it for the token below.
const pairLink = readPairLink(location.hash);
if (pairLink) history.replaceState(null, '', `${location.pathname}${location.search}#/start`);
const storedPort = Number(localStorage.getItem('helperPort')) || null;
export const helperPort = signal<number | null>(pairLink ? pairLink.port : storedPort);
export const helperToken = signal<string>(localStorage.getItem('helperToken') ?? '');
export const helperStatus = signal<HelperStatus | null>(null);
export const helperError = signal<string | null>(null);
// the game's frame rate as the helper reports it (HelperStatus.frame_rate, /api/status), for the simulation in Fully automated
effect(() => {
  const f = helperStatus.value?.frame_rate;
  const fps = f && typeof f.fps === 'number' && f.fps > 0 ? f.fps : null;
  const jitter = f && typeof f.jitter === 'number' && f.jitter >= 0 ? f.jitter : null;
  const share = (q: unknown) => (typeof q === 'number' && q >= 0 && q < 1 ? q : null);
  const double = share(f?.double), triple = share(f?.triple);
  const cur = helperFps.peek(); // read without subscribing: this effect writes it
  if (fps === null) { if (cur) helperFps.value = null; }
  else if (!cur || cur.fps !== fps || cur.jitter !== jitter || cur.double !== double || cur.triple !== triple)
    helperFps.value = { fps, jitter, double, triple }; // new object only on change
});
effect(() => {
  const st = helperStatus.value, f = st?.fixed_frame;
  const r = f?.rate, ok = (v: unknown): v is number => typeof v === 'number' && v > 0 && Number.isFinite(v);
  const next = st && f ? { available: f.available, on: f.on, fps: f.fps ?? null, here: st.mode === 'local', fast: f.fast === true,
    rate: r && ok(r.fps) ? { fps: r.fps, refresh: ok(r.refresh_hz) ? r.refresh_hz : null } : null,
    held: ok(f.held_fps) ? f.held_fps : null } : null;
  const cur = helperFixed.peek();
  if (JSON.stringify(cur) !== JSON.stringify(next)) helperFixed.value = next; // new object only on change
});
/** true while a pairing link from the helper is being swapped for its token */
export const helperPairing = signal(false);
/** The browser's Local Network Access permission for this page (lib/localNetwork): Chrome and Edge block the fetch to
 *  127.0.0.1 until the player allows it. */
export const localNetwork = signal<LocalNetworkState>('unknown');
export async function readLocalNetwork() { localNetwork.value = await localNetworkState(); return localNetwork.value; }
void readLocalNetwork();
/** The helper did not answer at all (the fetch failed): the page offers Try again, which raises the browser's prompt. */
export const helperOffline = signal(false);
/** A pairing code whose swap never reached the helper (the fetch failed, so the code is still unused): Try again
 *  sends it once more. Kept in memory only. */
let pendingPair: { code: string; port: number | null } | null = null;
/** The message for a failed helper call: for one that never reached the helper, says why that may be (the browser's
 *  Local Network Access rule) and how to allow it. */
async function helperFailure(e: unknown): Promise<{ msg: string; offline: boolean }> {
  const msg = (e as Error).message;
  if (!(e instanceof HelperError) || e.code !== 'offline') return { msg, offline: false };
  return { msg: offlineMessage(msg, await readLocalNetwork()), offline: true };
}
/** The helper in use. While the demo runs it is the simulated one (Fully automated) or none (Manual), never the
 *  player's own: the sample town must not reach their game, whatever token is saved. */
export const helper = computed<Helper | null>(() => {
  if (simHelper.value) return mockHelper(() => original.value, () => import('./lib/demo').then((d) => d.demoBytes()));
  if (demo.value) return null;
  const t = helperToken.value.trim();
  return t ? realHelper(t, helperBase(helperPort.value)) : null;
});
/** The helper `helperStatus` came from. */
const statusFrom = signal<Helper | null>(null);
/** The helper the Apply sheet sends with: the one in use, once it has answered. Null while a status from another
 *  helper (the one before the demo started or ended, the mode switched) is still on show. */
export const readyHelper = computed<Helper | null>(() => (helperStatus.value && statusFrom.value === helper.value ? helper.value : null));
// Find a better layout runs on the connected helper's native engine when it offers it (helper/search.py, every core),
// else in this browser's Web Workers (engine/local.ts)
effect(() => {
  const h = readyHelper.value;
  // (rounds: a helper whose engine runs them and whose searches can run beside each other, status search_rounds)
  setNativeSearch(h && helperStatus.value?.search && h.search ? { ...h.search, rounds: helperStatus.value?.search_rounds === true } : null);
});
/** "Record this harvest" (components/RecordSwitch): off until the player turns it on; this browser remembers it. */
export const recordHarvest = signal(localStorage.getItem('recordHarvest') === '1');
effect(() => { if (recordHarvest.value) localStorage.setItem('recordHarvest', '1'); else localStorage.removeItem('recordHarvest'); });
/** The connected helper can record a harvest it is asked to (HelperControls.record). */
export const canRecord = computed(() => !!helperStatus.value?.controls?.record);
/** The options of a harvest the page starts: the one-button ones, at the rate the page simulates at (fixed frame time),
 *  recorded when the player switched Record this harvest on and the helper can. */
export function harvestOptions(): HarvestOptions {
  const f = simFps.value, hf = helperFixed.value;
  const rec: HarvestOptions = recordHarvest.value && canRecord.value ? { record: true } : {};
  if (!hf?.available || !hf.on) return { ...HARVEST_NOW, ...rec };
  if (f?.from === 'fast') return { ...HARVEST_NOW, fixed_frame: true, fast: true, ...rec };
  if (f?.from === 'picked') return { ...HARVEST_NOW, fixed_frame: true, fps: f.fps, ...rec }; // the helper's own pick, as scored
  // scored for a hand aim, the helper still aims this harvest: at the page's rate too, unless it is another PC's screen's
  const fps = f && (f.dt || f.from === 'yours' || (hf.here && f.from === 'screen')) ? f.fps : null;
  return { ...HARVEST_NOW, fixed_frame: true, ...(fps ? { fps } : {}), ...rec };
}
// the rate goes to the helper too, for the harvests it starts by itself (auto-harvest, New layout): the player's own or
// this screen's, once per change. The helper's own rate is never sent back to it as the site's.
let sentFps: { h: Helper; fps: number | null } | null = null;
effect(() => {
  const h = readyHelper.value, f = simFps.value;
  // fast and picked: the helper's own; only an older helper (no picked rate) is sent the site's
  if (!h?.setFixedFrame || !fixedFrame.value || !f || f.from === 'fast' || f.from === 'picked') return;
  const fps = f.from === 'helper' ? null : f.fps;
  if (sentFps?.h === h && sentFps.fps === fps) return;
  sentFps = { h, fps };
  if (helperFixed.peek()?.fps === fps) return;
  h.setFixedFrame({ fps }).then((r) => {
    if (helper.peek() === h && helperStatus.peek()) helperStatus.value = { ...helperStatus.peek()!, fixed_frame: r };
  }, () => { if (sentFps?.h === h) sentFps = null; }); // sent again at the next change of the status
});
/** The helper the 3D view reads the game's art from: these four GETs and nothing else of it. They read the game's own
 *  files, never a save, so the demo may use them too (the sample town in the player's game's look). The same object
 *  for as long as the token and address are the same, also while the helper is away: art it has given stays. */
export type ArtHelper = Pick<Helper, 'assets' | 'model' | 'texture' | 'scene'>;
let artMade: { key: string; h: ArtHelper } | null = null;
export const artHelper = computed<ArtHelper | null>(() => {
  const t = helperToken.value.trim(), base = helperBase(helperPort.value);
  const key = t ? `${t}|${base}` : '';
  const up = demo.value || readyHelper.value?.mock === false;
  if (artMade?.key !== key) artMade = null;
  if (!artMade && key && up) {
    const { assets, model, texture, scene } = realHelper(t, base);
    artMade = { key, h: { assets, model, texture, scene } };
  }
  return artMade?.h ?? null;
});
export async function connectHelper(token: string) {
  simHelper.value = false;
  pendingPair = null; // a token in hand: Try again asks this helper, never with an old pairing code
  helperToken.value = token.trim();
  localStorage.setItem('helperToken', token.trim());
  await refreshHelper();
}
export async function refreshHelper() {
  const h = helper.value;
  if (!h) { helperStatus.value = null; statusFrom.value = null; return; }
  try {
    const st = await h.status();
    // an answer from a helper no longer in use (the demo started while it was on its way) is dropped
    if (helper.value !== h) return;
    batch(() => {
      helperStatus.value = st; statusFrom.value = h; helperError.value = null; helperOffline.value = false;
      // a connected helper can aim exactly: it does unless the player chose otherwise
      // (never under a running search: it keeps its aim, and its screen would show the other)
      if (!aimChosen.value && !demo.value && !searching.value) { playMode.value = 'auto'; aimMode.value = 'scripted'; }
    });
  } catch (e) {
    if (helper.value !== h) return;
    const f = await helperFailure(e);
    if (helper.value !== h) return;
    batch(() => { helperStatus.value = null; statusFrom.value = null; helperError.value = f.msg; helperOffline.value = f.offline; });
  }
}
/** The version the helper just updated itself to ("Helper updated to vX"), until the player closes the notice. */
export const helperNews = signal<string | null>(null);
effect(() => {
  const st = helperStatus.value;
  if (!st || simHelper.value) return;
  const v = updateNews(st.update, localStorage.getItem('helperNewsSeen'));
  if (v && helperNews.peek() !== v) helperNews.value = v;
});
export function closeHelperNews() {
  if (helperNews.value) localStorage.setItem('helperNewsSeen', helperNews.value);
  helperNews.value = null;
}
/** Once a minute while the page is in view and a helper is connected: its status, so an update it took and a game that
 *  closed show without a click. A missed answer (it restarts for an update) waits for the next one before it counts. */
let missed = 0;
async function watchHelper() {
  const h = helper.value;
  if (!h || h.mock || !helperStatus.value || document.hidden) return;
  try {
    const st = await h.status();
    missed = 0;
    if (helper.value === h && helperStatus.value) helperStatus.value = st;
  } catch {
    if (++missed >= 2) { missed = 0; if (helper.value === h) await refreshHelper(); }
  }
}
if (!import.meta.env.SSR) setInterval(() => void watchHelper(), 60_000);
export function forgetHelper() {
  simHelper.value = false;
  localStorage.removeItem('helperToken');
  localStorage.removeItem('helperPort');
  helperToken.value = '';
  helperPort.value = null;
  helperStatus.value = null;
  helperError.value = null;
  helperOffline.value = false;
  pendingPair = null;
}
/** Connect with a pairing link's one-time code: no token to copy. Switches to Fully automated. The sample town never
 *  reaches the player's helper: during the demo no code is swapped, and a token that arrives once the demo has started
 *  is kept for when it ends, leaving the demo's mode and its simulated helper as they are. */
export async function pairWithHelper(code: string, port: number | null) {
  if (demo.value) {
    helperError.value = 'The helper opened this page during the demo. Leave the demo, then double-click the helper again to connect it.';
    return;
  }
  helperPairing.value = true;
  helperError.value = null;
  helperOffline.value = false;
  try {
    const token = await pairHelper(code, helperBase(port));
    pendingPair = null;
    if (port) localStorage.setItem('helperPort', String(port)); else localStorage.removeItem('helperPort');
    localStorage.setItem('helperToken', token);
    if (demo.value) {
      // the demo started while the code was on its way: the token waits, unused, until the demo ends (endDemo)
      batch(() => { helperPort.value = port; helperToken.value = token; });
      return;
    }
    batch(() => { helperPort.value = port; playMode.value = 'auto'; aimMode.value = 'scripted'; });
    await connectHelper(token);
  } catch (e) {
    // an old link (from history, say): the token this browser already has may still work
    const why = await helperFailure(e);
    // a swap that never reached the helper left the code unused: Try again sends it again
    pendingPair = why.offline ? { code, port } : null;
    helperPort.value = storedPort;
    if (demo.value) return;
    if (helperToken.value) {
      await refreshHelper();
      if (helperStatus.value) { pendingPair = null; return; }
    }
    batch(() => { helperError.value = why.msg; helperOffline.value = why.offline; });
  } finally {
    helperPairing.value = false;
  }
}
/** Try again after the helper did not answer, from a click: the fetch it makes is what raises Chrome and Edge's
 *  "access other apps and services on this device" prompt (no browser yet offers a call that asks for it directly). */
export async function retryHelper() {
  if (demo.value) return;
  const p = pendingPair;
  if (p) await pairWithHelper(p.code, p.port);
  else await refreshHelper();
}
if (pairLink) void pairWithHelper(pairLink.code, pairLink.port);
else if (helperToken.value || simHelper.value) void refreshHelper();

/** Read the save the helper finds on its PC and open it. An answer is dropped (false) when `h` is no longer the helper in
 *  use, or `wanted` says the player has moved on, by the time it comes. A save the planner cannot read is in loadError. */
export async function loadFromHelper(h: Helper, wanted: () => boolean = () => true): Promise<boolean> {
  const bytes = await h.save();
  if (helper.value !== h || !wanted()) return false;
  await loadSave(bytes, 'meta1.yankai', { source: h.mock ? null : { kind: 'helper', h } });
  return true;
}

/** Follow helper job `id` on `h` until it ends, asking every second. It stops, and touches nothing more, as soon as
 *  `h` is not the helper in use (the demo started or ended, its mode switched, another token): the end of a job
 *  started on one helper never reaches another. When a job on the real helper wrote or put back the save, reads that
 *  save so every sheet shows it (after a write the tuned launch is kept). Resolves to the last answer and whether the
 *  save was read, or null when it stopped early. */
const JOB_BLIPS = 3;
export async function followJob(h: Helper, id: string, onJob: (j: Job) => void): Promise<{ job: Job; loaded: boolean } | null> {
  const current = () => helper.value === h;
  let blips = 0;
  for (;;) {
    if (!current()) return null;
    let j: Job;
    try { j = await h.job(id); } catch (e) {
      // a blip (an answer too slow, the helper restarting): a few more tries before whoever follows hears of it
      const code = e instanceof HelperError ? e.code : null;
      if (code !== 'slow' && code !== 'offline' && code !== 'unreachable') throw e;
      if (++blips > JOB_BLIPS) throw e;
      await new Promise((r) => setTimeout(r, 2000));
      continue;
    }
    blips = 0;
    if (!current()) return null;
    onJob(j);
    if (j.status !== 'running') {
      let loaded = false;
      // a finished harvest changed the save too (the game wrote it after the harvest), whether or not it wrote first
      if (j.status === 'done' && (j.kind === 'restore' || j.kind === 'harvest' || j.kind === 'now' || j.result?.written) && !h.mock) {
        const bytes = await h.save();
        if (!current()) return null;
        // New layout + harvest ('now') wrote a layout this page never saw: read it as a fresh save, as after a restore
        const source: SaveSource = { kind: 'helper', h };
        await (j.kind === 'restore' || j.kind === 'now' ? loadSave(bytes, 'meta1.yankai', { source }) : loadAppliedSave(bytes, source)).catch(() => undefined);
        loaded = true;
      }
      void refreshHelper();
      return { job: j, loaded };
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
}

/** The helper job the page is following (Harvest now, Send to game, Restore), with its last answer, whether its end read the save,
 *  and the screenshot the helper took. It lives here, not on the Apply sheet, so a job keeps being followed, and its
 *  save read, while the player is on another sheet; Apply shows it again on return. Cleared once `h` is not the
 *  helper in use, so a job on one helper is never shown for another. */
export interface TrackedJob { h: Helper; id: string; job: Job | null; over: boolean; loaded: boolean; shot: string | null }
export const helperJob = signal<TrackedJob | null>(null);
/** The job that finished in front of the player (seen running, then done): its Done card shows until they leave Apply. */
export const freshDone = signal<string | null>(null);
let watched: string | null = null, plainTitle: string | null = null;
// the tab's title says what the helper is doing, whatever sheet is open (a player watches the game, not this page)
effect(() => {
  const t = helperJob.value, status = t?.job?.status;
  const was = watched;
  if (t?.job && status === 'running') watched = t.id;
  else if (t?.job && was === t.id && status === 'done') freshDone.value = t.id;
  if (typeof document === 'undefined') return;
  plainTitle ??= document.title;
  const word = t?.job && watched === t.id ? (status === 'running' ? 'Working… ' : status === 'done' ? 'Done! ' : 'Stopped: ') : '';
  document.title = word + plainTitle;
});
let lastRoute: string | null = null;
effect(() => {
  const r = route.value;
  if (lastRoute != null && r !== lastRoute && helperJob.peek()?.job?.status !== 'running') {
    if (lastRoute === 'apply') freshDone.value = null;
    watched = null;
    if (typeof document !== 'undefined' && plainTitle != null) document.title = plainTitle;
  }
  lastRoute = r;
});
let tracking: { h: Helper; id: string; run: Promise<TrackedJob | null> } | null = null;

/** Follow job `id` on `h` from the app, whatever sheet is open (followJob), into `helperJob`. Asking for the job
 *  already being followed joins that run. Resolves to the ended job, or null when it stopped early. */
export function trackJob(h: Helper, id: string): Promise<TrackedJob | null> {
  if (tracking && tracking.h === h && tracking.id === id) return tracking.run;
  const mine = () => helperJob.value?.h === h && helperJob.value.id === id;
  const update = (p: Partial<TrackedJob>) => { if (mine()) helperJob.value = { ...helperJob.value!, ...p }; };
  helperJob.value = { h, id, job: null, over: false, loaded: false, shot: null };
  const run = (async (): Promise<TrackedJob | null> => {
    const r = await followJob(h, id, (job) => update({ job }));
    if (!r) { if (mine()) helperJob.value = null; return null; }
    update({ job: r.job, over: true, loaded: r.loaded });
    if (r.job.screenshot) {
      const shot = await h.screenshot(id).catch(() => null);
      if (shot && helper.value === h) update({ shot });
    }
    return mine() ? helperJob.value : null;
  })();
  tracking = { h, id, run };
  // once it ends (or fails: the caller sees that), asking for this job again follows it afresh
  run.finally(() => { if (tracking?.run === run) tracking = null; }).catch(() => undefined);
  return run;
}
/** The job on `h` the Apply sheet should follow when it opens: one the helper reports (`statusJob`) that the app is not
 *  following yet (started in another tab, or before this page opened), else the app's own while it runs. Null when
 *  there is none, or the app's job has ended: that one only shows, and is not asked for or read again. */
export function jobToFollow(h: Helper, statusJob: string | null): string | null {
  const mine = helperJob.value?.h === h ? helperJob.value : null;
  if (statusJob && statusJob !== mine?.id) return statusJob;
  return mine && !mine.over ? mine.id : null;
}
// the helper in use changed (the demo started or ended, its mode switched, another token): its job is not shown
effect(() => {
  const h = helper.value;
  if (helperJob.peek() && helperJob.peek()!.h !== h) helperJob.value = null;
});

// ---- the save follows the game (lib/saveWatch.ts) ----
/** ms between looks at the save: the helper's stamp (a stat; one small ssh call in remote mode), an older helper's whole
 *  status, a file the player granted (read here, no helper) */
export const WATCH_MS = { stamp: 3000, status: 15_000, file: 2000 };
function watchSource(): WatchSource | null {
  const s = saveSource.value;
  if (!s || demo.value) return null;
  if (s.kind === 'file') {
    const f = () => s.handle.getFile();
    return { key: s.handle, every: WATCH_MS.file, read: async () => new Uint8Array(await (await f()).arrayBuffer()),
      stamp: async () => { const x = await f(); return `${x.size}:${x.lastModified}`; } };
  }
  const h = s.h;
  if (h.mock || helper.value !== h) return null;
  const quick = !!helperStatus.value?.save_stamp && !!h.saveStamp;
  return {
    key: h, every: quick ? WATCH_MS.stamp : WATCH_MS.status, read: () => h.save(),
    stamp: quick ? () => h.saveStamp!() : async () => {
      const st = await h.status();
      if (helper.value === h && helperStatus.value) helperStatus.value = st;
      return st.save_sha1 ? `${st.save_mtime}:${st.save_sha1}` : null;
    },
  };
}
/** A short line under the top bar after the save was read again by itself. */
export const autoNote = signal<string | null>(null);
let noteTimer: ReturnType<typeof setTimeout> | undefined;
export const saveWatch = createSaveWatch({
  source: watchSource,
  // a search runs on the open save, and a job the page follows reads the save itself when it ends
  busy: () => searching.value || loading.value || !!(helperJob.value && !helperJob.value.over) || !!helperStatus.value?.job,
  loadedSha1: () => originalSha1.value,
  sha1: sha1Hex,
  reload: async (bytes) => {
    const source = saveSource.value;
    const edited = past.value.length > 0 || !!proposal.value || !!tuned.value || planned.value.length > 0;
    const ok = await loadSave(bytes, fileName.value, { auto: true, source });
    if (ok) {
      const lost = edited && !autoLoaded.value?.kept;
      autoNote.value = lost ? 'Save updated from the game. The town changed there, so your unsent changes were cleared.' : 'Save updated from the game';
      clearTimeout(noteTimer);
      noteTimer = setTimeout(() => { autoNote.value = null; }, lost ? 15_000 : 6000);
    }
    // the helper's status (its save_sha1: Apply's "changed since you loaded it") describes the newer save too
    if (ok && source?.kind === 'helper') void refreshHelper();
    return ok;
  },
});
if (!import.meta.env.SSR && typeof document !== 'undefined') startSaveWatch(saveWatch, () => watchSource()?.every ?? WATCH_MS.stamp);

export const goldPerRun = signal<number | null>(null);
export const fightWeight = signal(0.3);
