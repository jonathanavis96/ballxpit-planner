// Buy next's run, kept outside the Buy next sheet: it starts by itself a moment after a save loads, goes on while another
// sheet is open, and its result stays until the town, the layout or a setting it depends on changes (going to another
// tab and back used to simulate everything again). It gives the cores up when a layout search starts.
import { effect, signal } from '@preact/signals';
import { engine } from '../engine';
import type { BuyNextProgress, BuyNextRequest, BuyNextView, Town } from '../engine';
import { KEEP_BEST } from '../engine/types';
import { aimMode, demo, econ, evaluation, goldPerRun, layout, map, route, saveLayout, scoring, searching, simFps, town, tuned } from '../state';
import { buyNextRequest, layoutChange, type RankBy, requestKey } from './buynext';
import { harvestsPerDay } from './saveHistory';

export interface BuyState {
  town: Town; key: string;
  /** running: its progress; null once it ended */
  prog: BuyNextProgress | null;
  view: BuyNextView | null;
  error: string | null;
  /** stopped before anything was scored */
  stoppedEmpty: boolean;
}
export const buyState = signal<BuyState | null>(null);

/** How the list is ranked (kept in the browser). */
const kept = typeof localStorage === 'undefined' ? null : localStorage.getItem('buyRank');
export const rankBy = signal<RankBy>(kept === 'gain' ? 'gain' : 'payback');
effect(() => { if (typeof localStorage !== 'undefined') localStorage.setItem('buyRank', rankBy.value); });

/** "Buy by itself": when a ranking ends, its top purchase is bought through the helper with no press (lib/autobuy
 *  autoPick, components/BuyNext). Off unless the player turns it on (kept in the browser). */
export const buyAuto = signal<boolean>(typeof localStorage !== 'undefined' && localStorage.getItem('buyAuto') === '1');
effect(() => { if (typeof localStorage !== 'undefined') localStorage.setItem('buyAuto', buyAuto.value ? '1' : '0'); });
/** The rankings "Buy by itself" already acted on (per town as loaded, the request keys): each buys at most once,
 *  refused or not. A purchase reloads the town (a new object), so its next ranking may buy again. */
const tried = new WeakMap<Town, Set<string>>();
export function autoTry(t: Town, key: string): boolean {
  const k = tried.get(t) ?? new Set<string>();
  tried.set(t, k);
  if (k.has(key)) return false;
  k.add(key);
  return true;
}

export const STARTING: BuyNextProgress = { phase: 'base', done: 0, total: 0, what: '', elapsedMs: 0, leftMs: null, frac: 0, skipped: [], workers: 0 };

/** The request for the town as the page has it now: its layout (an accepted or sent one is not in the save) and launch. */
export function currentBuyRequest(): BuyNextRequest | null {
  const t = town.value;
  if (!t || !map.value) return null;
  return buyNextRequest(t, { aim: aimMode.value, harvestsPerHour: scoring.value.harvestsPerHour, goldPerRun: goldPerRun.value, fps: simFps.value?.fps,
    frameJitter: simFps.value?.jitter, frameDouble: simFps.value?.double, frameTriple: simFps.value?.triple, frameDt: simFps.value?.dt,
    layout: layoutChange(saveLayout(), layout.value), launch: tuned.value?.launch ?? null, cadence: econ.value?.opts ?? null,
    harvestsPerDay: demo.value ? null : harvestsPerDay(t) });
}

let run: AbortController | null = null;

function drop() {
  run?.abort();
  run = null;
}

/** Start the run unless the one running or done is for the same town and settings (`again`: start it all the same). */
export function ensureBuyNext(again = false): void {
  const req = currentBuyRequest();
  const t = town.value;
  if (!req || !t) return;
  const key = requestKey(req);
  const cur = buyState.peek();
  if (!again && cur && cur.town === t && cur.key === key) return;
  drop();
  const ac = new AbortController();
  run = ac;
  const set = (p: Partial<BuyState>) => { if (run === ac) buyState.value = { ...buyState.peek()!, ...p }; };
  buyState.value = { town: t, key, prog: STARTING, view: null, error: null, stoppedEmpty: false };
  engine.buyNext(req, (prog) => { if (buyState.peek()?.view === null) set({ prog }); }, ac.signal).then(
    (view) => set({ view, prog: null }),
    (e: Error) => {
      if (e.name !== 'AbortError') set({ error: e.message, prog: null });
      else if (ac.signal.aborted && ac.signal.reason === KEEP_BEST) set({ stoppedEmpty: true, prog: null });
      else if (run === ac) { run = null; buyState.value = null; } // another save is loading
    },
  );
}

/** Stop the run and keep the ranking so far. */
export const stopBuyNext = () => run?.abort(KEEP_BEST);

// ---- by itself: once per loaded save, when its first score is there, and not for the demo town or during a search
const AUTO_MS = 1500;
let timer: ReturnType<typeof setTimeout> | undefined;
let auto: Town | null = null;
effect(() => {
  const t = town.value, ready = evaluation.value !== null, busy = searching.value, d = demo.value;
  if (buyState.peek() && buyState.peek()!.town !== t) { drop(); buyState.value = null; }
  if (!t || !ready || busy || d || auto === t) return;
  clearTimeout(timer);
  timer = setTimeout(() => {
    if (town.peek() !== t || searching.peek() || demo.peek()) return;
    auto = t;
    ensureBuyNext();
  }, AUTO_MS);
});
// a run in the background for a layout or setting that has changed since: nobody will see its result
effect(() => {
  const req = currentBuyRequest(), cur = buyState.peek();
  if (cur?.prog && req && route.peek() !== 'upgrades' && cur.key !== requestKey(req)) { drop(); buyState.value = null; }
});
// a layout search takes every core: a run in the background (not on the screen) starts again after it
effect(() => {
  if (!searching.value) return;
  clearTimeout(timer);
  if (buyState.peek()?.prog && route.peek() !== 'upgrades') { drop(); buyState.value = null; auto = null; }
});
