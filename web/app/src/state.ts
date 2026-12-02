// App state: the loaded town, the layout being edited (with undo), the live score, and settings.
import { batch, computed, effect, signal } from '@preact/signals';
import { engine } from './engine';
import type { AimMode, EconInfo, Evaluation, LaunchExact, Layout, MapInfo, PlannedBuilding, Plan, PlayerGoal, SearchOpts, SearchProgress, SearchResult, Town, WorldLaunch } from './engine';
import { helperBase, mockHelper, pairHelper, readPairLink, realHelper, type Helper, type HelperStatus } from './helper/client';

export type Route = 'start' | 'town' | 'optimise' | 'apply' | 'upgrades' | 'characters' | 'harvest';
export const ROUTES: { id: Route; label: string }[] = [
  { id: 'town', label: 'Town' },
  { id: 'optimise', label: 'Optimise' },
  { id: 'harvest', label: 'Harvest' },
  { id: 'apply', label: 'Apply' },
  { id: 'upgrades', label: 'Upgrades' },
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
  aim: aimMode.value, goal: goal.value });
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
  reevaluate(0);
});
effect(() => { void scoring.value; void map.value; void refreshEcon(); });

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

/** Search from the layout being edited. One search at a time: starting one stops the last. Its result becomes the
 *  proposal only while it is still the current search (not stopped, no other save loaded); a stopped search rejects
 *  with an AbortError. */
export async function runSearch(opts: SearchOpts, onProgress: (p: SearchProgress) => void): Promise<SearchResult | null> {
  stopSearch();
  const ac = new AbortController();
  searchRun = ac;
  try {
    const res = await engine.search(layout.value, planned.value, opts, onProgress, ac.signal);
    if (ac.signal.aborted || searchRun !== ac) return null;
    proposal.value = res;
    return res;
  } finally {
    if (searchRun === ac) searchRun = null;
  }
}

/** Stop the running search, if any (the Stop button, leaving Optimise, loading another save). */
export function stopSearch() {
  const ac = searchRun;
  searchRun = null;
  ac?.abort();
}

/** Use a search proposal: its layout, planned buildings and the launch it was scored at go into the editor (undoable). */
export function acceptProposal(p: SearchResult) {
  commit({ ...layout.value, ...p.layout }, p.planned, proposalLaunch(p));
  proposal.value = null;
}

// ---- loading a save ----
export async function loadSave(bytes: Uint8Array, name = 'meta1.yankai', opts: { applied?: boolean } = {}) {
  stopSearch();
  // after the helper wrote the edited layout: the save has its positions but not its launch or planned buildings
  const kept = opts.applied ? { tuned: tuned.value, planned: planned.value } : { tuned: null, planned: [] };
  loading.value = true;
  loadError.value = null;
  try {
    const r = await engine.load(bytes);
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

// ---- helper ----
const params = new URLSearchParams(location.search);
// A double-click on the helper opens this page at #pair=<one-time code>: take the code and clear it from the address
// bar (and from history) before anything else, then swap it for the token below.
const pairLink = readPairLink(location.hash);
if (pairLink) history.replaceState(null, '', `${location.pathname}${location.search}#/start`);
const storedPort = Number(localStorage.getItem('helperPort')) || null;
export const helperPort = signal<number | null>(pairLink ? pairLink.port : storedPort);
export const helperToken = signal<string>(params.get('helper') === 'demo' ? 'demo' : localStorage.getItem('helperToken') ?? '');
export const helperStatus = signal<HelperStatus | null>(null);
export const helperError = signal<string | null>(null);
/** true while a pairing link from the helper is being swapped for its token */
export const helperPairing = signal(false);
export const helper = computed<Helper | null>(() => {
  const t = helperToken.value.trim();
  if (!t) return null;
  return t === 'demo' ? mockHelper(() => original.value) : realHelper(t, helperBase(helperPort.value));
});
export async function connectHelper(token: string) {
  helperToken.value = token.trim();
  if (token.trim() !== 'demo') localStorage.setItem('helperToken', token.trim());
  await refreshHelper();
}
export async function refreshHelper() {
  const h = helper.value;
  if (!h) { helperStatus.value = null; return; }
  try {
    helperStatus.value = await h.status();
    helperError.value = null;
  } catch (e) {
    helperStatus.value = null;
    helperError.value = (e as Error).message;
  }
}
export function forgetHelper() {
  localStorage.removeItem('helperToken');
  localStorage.removeItem('helperPort');
  helperToken.value = '';
  helperPort.value = null;
  helperStatus.value = null;
  helperError.value = null;
}
/** Connect with a pairing link's one-time code: no token to copy. Switches to Fully automated. */
export async function pairWithHelper(code: string, port: number | null) {
  helperPairing.value = true;
  helperError.value = null;
  try {
    const token = await pairHelper(code, helperBase(port));
    batch(() => { helperPort.value = port; playMode.value = 'auto'; aimMode.value = 'scripted'; });
    if (port) localStorage.setItem('helperPort', String(port)); else localStorage.removeItem('helperPort');
    await connectHelper(token);
  } catch (e) {
    // an old link (from history, say): the token this browser already has may still work
    const why = (e as Error).message;
    helperPort.value = storedPort;
    if (helperToken.value) {
      await refreshHelper();
      if (helperStatus.value) return;
    }
    helperError.value = why;
  } finally {
    helperPairing.value = false;
  }
}
if (pairLink) void pairWithHelper(pairLink.code, pairLink.port);
else if (helperToken.value) void refreshHelper();

export const goldPerRun = signal<number | null>(null);
export const fightWeight = signal(0.3);
