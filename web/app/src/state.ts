// App state: the loaded town, the layout being edited (with undo), the live score, and settings.
import { batch, computed, effect, signal } from '@preact/signals';
import { engine } from './engine';
import type { AimMode, EconInfo, Evaluation, LaunchExact, Layout, MapInfo, PlannedBuilding, Plan, PlayerGoal, SearchOpts, SearchProgress, SearchResult, Town, WorldLaunch } from './engine';
import { HelperError, helperBase, mockHelper, pairHelper, readPairLink, realHelper, updateNews, type Helper, type HelperStatus, type Job } from './helper/client';
import { localNetworkState, offlineMessage, type LocalNetworkState } from './lib/localNetwork';
import { measureRefreshRate } from './lib/framerate';
import { foundKeeper, storedFound, type StoredFound } from './lib/foundStore';
import { KEEP_BEST } from './engine/types';

export type Route = 'start' | 'town' | 'optimise' | 'apply' | 'upgrades' | 'characters' | 'harvest';
export const ROUTES: { id: Route; label: string }[] = [
  { id: 'town', label: 'Town' },
  { id: 'optimise', label: 'Optimise' },
  { id: 'harvest', label: 'Harvest' },
  { id: 'apply', label: 'Apply' },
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
export const optimiseTab = signal<'compare' | 'steps' | 'aim' | 'harvest'>('compare');
effect(() => { localStorage.setItem('view', view.value); });
/** Manual (download the save, aim by hand) or Fully automated (the helper writes the save and aims). */
export const playMode = signal<'manual' | 'auto'>(stored('playMode', ['manual', 'auto'] as const, 'manual'));
effect(() => { localStorage.setItem('playMode', playMode.value); });
/** Which aim the score and the search assume: a person aiming by eye, or the helper aiming exactly. */
export const aimMode = signal<AimMode>(stored('aimMode', ['human', 'scripted'] as const, 'human'));
effect(() => { localStorage.setItem('aimMode', aimMode.value); });
/** Switch play mode and the aim it implies together: Manual aims by hand, Fully automated lets the helper aim. */
export function setPlayMode(mode: 'manual' | 'auto'): void {
  playMode.value = mode;
  aimMode.value = mode === 'auto' ? 'scripted' : 'human';
}

// ---- the game's frame rate: the simulated bounce paths depend on it (lib/framerate.ts) ----
/** This browser's refresh rate (requestAnimationFrame, median over about 1 s): Manual mode's default. */
export const screenFps = signal<number | null>(null);
void measureRefreshRate().then((r) => { if (r) screenFps.value = r; });
/** The frame rate, frame-time jitter and shares of doubled / tripled frames (a missed VSync) the helper reports for the
 *  player's game (its status; Fully automated). */
export const helperFps = signal<{ fps: number; jitter: number | null; double: number | null; triple: number | null } | null>(null);
const storedFps = Number(localStorage.getItem('simFps'));
/** The player's own frame rate, when they changed it (kept in this browser); null: automatic. */
export const fpsOverride = signal<number | null>(storedFps > 0 ? storedFps : null);
effect(() => { if (fpsOverride.value) localStorage.setItem('simFps', String(fpsOverride.value)); else localStorage.removeItem('simFps'); });
/** The frame rate every harvest is simulated at, and where it came from: the player's choice, the helper's report of
 *  the running game (Fully automated), or this screen's rate (Manual, and Fully automated until the helper reports).
 *  null: none known yet (the engine's own default). */
export const simFps = computed<{ fps: number; jitter?: number; double?: number; triple?: number; from: 'yours' | 'helper' | 'screen' } | null>(() => {
  if (fpsOverride.value) return { fps: fpsOverride.value, from: 'yours' };
  const h = helperFps.value;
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
 *  order an accepted search proposal was found (and scored) with, and who staffs its planned Gold Mines. */
export interface TunedLaunch { launch: WorldLaunch; launchExact?: LaunchExact; staff?: Record<number, string> }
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
export const scoring = signal<Scoring>(savedScoring ?? { lookaheadLevels: 0, harvestsPerHour: null, values: {} });
effect(() => { localStorage.setItem('scoring', JSON.stringify(scoring.value)); });
export const econ = signal<EconInfo | null>(null);
// ---- what the player is saving for: picked on the Optimise screen before the search (default construction first) ----
export const goal = signal<PlayerGoal>((localStorage.getItem('goal') as PlayerGoal | null) ?? 'build');
effect(() => { localStorage.setItem('goal', goal.value); });
/** Score options without the tuned launch: what a search starts from (the save's launch, as layout.py does), in the
 *  chosen aim mode. */
export const searchScoreOpts = () => ({ scaffold: scaffold.value, ...scoring.value, harvestsPerHour: scoring.value.harvestsPerHour ?? undefined,
  aim: aimMode.value, goal: goal.value, fps: simFps.value?.fps, frameJitter: simFps.value?.jitter,
  frameDouble: simFps.value?.double, frameTriple: simFps.value?.triple });
/** Score options for the layout being edited: at the tuned launch and Gold Mine staff when an accepted proposal
 *  brought them (state.tuned), so the editor scores it as the search did. */
export const scoreOpts = () => {
  const t = tuned.value;
  return { ...searchScoreOpts(), ...(t ? { launch: t.launch, ...(t.staff ? { staff: t.staff } : {}) } : {}) };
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
      const ev = await engine.evaluate(layout.value, planned.value, scoreOpts());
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

/** The launch a proposal was found and scored at (its evaluation's, else the search's), or null for the save's. */
export function proposalLaunch(p: SearchResult): TunedLaunch | null {
  const launch = p.evaluation.sim?.launch ?? p.launch;
  if (!launch) return null;
  const launchExact = p.evaluation.sim?.launchExact ?? p.launchExact;
  const staff = p.evaluation.sim?.staff;
  return { launch, ...(launchExact ? { launchExact } : {}), ...(staff && Object.keys(staff).length ? { staff } : {}) };
}

let searchRun: AbortController | null = null;
/** A search is running (or the best layout of a stopped one is being scored), whatever sheet is open. */
export const searching = signal(false);

/** Search from the layout being edited. One search at a time: starting one drops the last. Its result becomes the
 *  proposal only while it is still the current search (no newer one, no other save loaded); a stopped search's result is
 *  the best layout it had found (an AbortError when it had none). */
export async function runSearch(opts: SearchOpts, onProgress: (p: SearchProgress) => void): Promise<SearchResult | null> {
  dropSearch();
  const ac = new AbortController();
  searchRun = ac;
  showSeq++;
  searching.value = true;
  // what a search finds also goes to the browser's storage, so a tab that dies or is closed does not lose it
  const keeper = demo.value ? null : foundKeeper(originalSha1, opts);
  try {
    const res = await engine.search(layout.value, planned.value, opts, (p) => {
      if (searchRun !== ac) return; // dropped: another save or another search
      keeper?.progress(p);
      onProgress(p);
    }, ac.signal);
    if (searchRun !== ac || (ac.signal.aborted && ac.signal.reason !== KEEP_BEST)) return null;
    keeper?.result(res);
    proposal.value = res;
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
  return same && f.planned.length === planned.value.length ? null : f;
});
let showSeq = 0;
/** Make the kept layout the proposal again: scored now, at the launch and settings it was found with. */
export async function showKeptFound(f: StoredFound): Promise<void> {
  const gen = original.value, seq = ++showSeq;
  const l = { ...layout.value, ...f.layout };
  const evaluation = await engine.evaluate(l, f.planned, { ...searchScoreOpts(), aim: f.aim ?? aimMode.value, launch: f.launch, staff: f.staff });
  // another save, a search, Forget it or another proposal came first: it is not shown over them
  if (original.value !== gen || seq !== showSeq || searching.value || proposal.value || demo.value || storedFound.value?.at !== f.at) return;
  proposal.value = { layout: f.layout, planned: f.planned, evaluation, iters: f.iters, movesPerSec: 0, launch: f.launch };
}

/** Use a search proposal: its layout, planned buildings and the launch it was scored at go into the editor (undoable). */
export function acceptProposal(p: SearchResult) {
  commit({ ...layout.value, ...p.layout }, p.planned, proposalLaunch(p));
  proposal.value = null;
}

// ---- loading a save ----
export async function loadSave(bytes: Uint8Array, name = 'meta1.yankai', opts: { applied?: boolean } = {}) {
  dropSearch();
  // after the helper wrote the edited layout: the save has its positions but not its launch or planned buildings
  const kept = opts.applied ? { tuned: tuned.value, planned: planned.value } : { tuned: null, planned: [] };
  loading.value = true;
  loadError.value = null;
  try {
    const r = await engine.load(bytes);
    dropSearch(); // one started while the save was being read ran on the last save
    batch(() => {
      original.value = bytes;
      originalSha1.value = null;
      fileName.value = name;
      town.value = r.town;
      econ.value = r.econ;
      map.value = r.map;
      past.value = [];
      future.value = [];
      layout.value = {};
      planned.value = kept.planned;
      tuned.value = kept.tuned;
      // the loaded save says what is under construction; marks made on the last save no longer apply
      scaffold.value = [];
      proposal.value = null;
      selected.value = null;
      evaluation.value = null;
      layout.value = saveLayout();
    });
    crypto.subtle?.digest('SHA-1', bytes as BufferSource).then((d) => {
      if (original.value === bytes) originalSha1.value = [...new Uint8Array(d)].map((x) => x.toString(16).padStart(2, '0')).join('');
    }).catch(() => undefined);
    if (route.value === 'start') go('town');
  } catch (e) {
    loadError.value = (e as Error).message;
  } finally {
    loading.value = false;
  }
}

/** Read the save the helper just wrote from the edited layout. The writer writes positions only, so the save still
 *  holds its old launch and none of the planned buildings: the tuned launch (worker order, Gold Mine staff) and the
 *  planned buildings are kept. */
export const loadAppliedSave = (bytes: Uint8Array) => loadSave(bytes, 'meta1.yankai', { applied: true });

export const movedIds = computed(() => evaluation.value?.relations.moved ?? []);

/** The plan for the save writer: every building's final position (contract `Plan`). */
export function currentPlan(): Plan {
  const t = new Map((map.value?.buildings ?? []).map((b) => [b.id, b.type]));
  const tl = tuned.value;
  return {
    // the launch to harvest from, as layout.py writes it into a plan (launch, launch_exact, staff); the save writer
    // reads only `final`, so these travel with the plan as instructions
    ...(tl ? {
      launch: { x_world: tl.launch.x, aim: tl.launch.aim, ...(tl.launch.order ? { order: tl.launch.order } : {}) },
      ...(tl.launchExact ? { launch_exact: tl.launchExact } : {}),
      ...(tl.staff ? { staff: tl.staff } : {}),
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
  if (simHelper.value) return mockHelper(() => original.value);
  if (demo.value) return null;
  const t = helperToken.value.trim();
  return t ? realHelper(t, helperBase(helperPort.value)) : null;
});
/** The helper `helperStatus` came from. */
const statusFrom = signal<Helper | null>(null);
/** The helper the Apply sheet sends with: the one in use, once it has answered. Null while a status from another
 *  helper (the one before the demo started or ended, the mode switched) is still on show. */
export const readyHelper = computed<Helper | null>(() => (helperStatus.value && statusFrom.value === helper.value ? helper.value : null));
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
    batch(() => { helperStatus.value = st; statusFrom.value = h; helperError.value = null; helperOffline.value = false; });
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
  await loadSave(bytes, 'meta1.yankai');
  return true;
}

/** Follow helper job `id` on `h` until it ends, asking every second. It stops, and touches nothing more, as soon as
 *  `h` is not the helper in use (the demo started or ended, its mode switched, another token): the end of a job
 *  started on one helper never reaches another. When a job on the real helper wrote or put back the save, reads that
 *  save so every sheet shows it (after a write the tuned launch is kept). Resolves to the last answer and whether the
 *  save was read, or null when it stopped early. */
export async function followJob(h: Helper, id: string, onJob: (j: Job) => void): Promise<{ job: Job; loaded: boolean } | null> {
  const current = () => helper.value === h;
  for (;;) {
    if (!current()) return null;
    const j = await h.job(id);
    if (!current()) return null;
    onJob(j);
    if (j.status !== 'running') {
      let loaded = false;
      // a finished harvest changed the save too (the game wrote it after the harvest), whether or not it wrote first
      if (j.status === 'done' && (j.kind === 'restore' || j.kind === 'harvest' || j.kind === 'now' || j.result?.written) && !h.mock) {
        const bytes = await h.save();
        if (!current()) return null;
        // New layout + harvest ('now') wrote a layout this page never saw: read it as a fresh save, as after a restore
        await (j.kind === 'restore' || j.kind === 'now' ? loadSave(bytes, 'meta1.yankai') : loadAppliedSave(bytes)).catch(() => undefined);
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

export const goldPerRun = signal<number | null>(null);
export const fightWeight = signal(0.3);
