// Try the demo: a sample town bundled with the site (a save the game wrote, frozen and checked for names and paths by
// scripts/make-demo-save.mjs), walked through the whole flow with no file: Town, Optimise with its live stats, the
// moves step by step, the before/after harvest replay, and what Apply would do. In Fully automated the helper is
// simulated in the page (helper/client.ts mockHelper): every step it would take is shown, nothing runs or is written.
import { batch, signal } from '@preact/signals';
import demoSaveUrl from '../data/demo-town.yankai?url';
import type { SearchResult } from '../engine';
import {
  acceptProposal, aimMode, demo, evaluation, go, helperError, helperStatus, layout, loadError, loading, loadSave, map, optimiseTab,
  lastResult, original, planned, playMode, proposal, refreshHelper, selected, simHelper, dropSearch, town, tuned, undo,
} from '../state';

export type DemoMode = 'manual' | 'auto';
export const DEMO_FILE = 'sample-town.yankai';
/** How long the demo's search runs: long enough to find a clearly better town, short enough to watch. */
export const DEMO_SECONDS = 10;

/** Where the walk-through is (index into DEMO_STEPS). */
export const demoStep = signal(0);
/** The walk-through card is folded down to one line. */
export const demoFolded = signal(false);
/** Optimise starts a DEMO_SECONDS search when this goes up (the walk-through's "Search" step). */
export const demoSearchRequest = signal(0);
export const demoBusy = signal(false);
/** The proposal the walk-through's Apply step put into the editor, so Back can take it out again. Belongs to one
 *  walk-through: starting or leaving the demo clears it, so the next one searches afresh. */
export const demoApplied = signal<SearchResult | null>(null);

export interface DemoStep { id: 'town' | 'search' | 'compare' | 'steps' | 'harvest' | 'apply'; label: string }
export const DEMO_STEPS: DemoStep[] = [
  { id: 'town', label: 'Town' },
  { id: 'search', label: 'Optimise' },
  { id: 'harvest', label: 'Harvest replay' },
  { id: 'compare', label: 'Before / after' },
  { id: 'steps', label: 'Step by step' },
  { id: 'apply', label: 'Apply' },
];

let cached: Uint8Array | null = null;
export async function demoBytes(): Promise<Uint8Array> {
  if (cached) return cached;
  const r = await fetch(demoSaveUrl);
  if (!r.ok) throw new Error(`The sample town did not load (answer ${r.status}).`);
  cached = new Uint8Array(await r.arrayBuffer());
  return cached;
}

/** Turn the simulated helper on (Fully automated) or off (Manual), with the aim that goes with each. */
export function setDemoMode(mode: DemoMode) {
  batch(() => {
    playMode.value = mode;
    aimMode.value = mode === 'auto' ? 'scripted' : 'human';
    simHelper.value = mode === 'auto';
    if (mode === 'manual') { helperStatus.value = null; helperError.value = null; }
  });
  if (mode === 'auto') void refreshHelper();
}

/** The sample town into the planner: true when it is open (else loadError says why). */
async function openDemo(): Promise<boolean> {
  try {
    await loadSave(await demoBytes(), DEMO_FILE);
    return !loadError.value;
  } catch (e) {
    loadError.value = (e as Error).message;
    return false;
  }
}

/** Set before the one reload below: start the demo, in this mode, once the page is back. */
const AFTER_RELOAD = 'demoAfterReload';
/** The site answers, so a reload gets its newest version (offline, a reload would lose the page). */
const siteAnswers = () => fetch(location.pathname, { cache: 'no-store', signal: AbortSignal.timeout(5000) }).then((r) => r.ok, () => false);

/** Load the sample town and start the walk-through at its first step. A first try that fails is made once more; when
 *  that fails too, the files this page names may be gone (a new version of the site went live while it was open), so
 *  the page reloads once, with nothing open to lose, and the demo starts by itself. */
export async function startDemo(mode: DemoMode = playMode.value) {
  if (demoBusy.value) return;
  demoBusy.value = true;
  loadError.value = null;
  // a save the player opens meanwhile is theirs to keep: nothing below replaces it or reloads the page over it
  const before = original.value;
  const moved = () => original.value !== before || loading.value;
  try {
    let ok = await openDemo();
    if (!ok) {
      await new Promise((r) => setTimeout(r, 400));
      if (moved()) return;
      loadError.value = null;
      ok = await openDemo();
    }
    if (!ok) {
      if (!town.value && sessionStorage.getItem(AFTER_RELOAD) === null && await siteAnswers() && !moved()) {
        sessionStorage.setItem(AFTER_RELOAD, mode);
        location.reload();
      }
      return;
    }
    sessionStorage.removeItem(AFTER_RELOAD);
    batch(() => {
      demo.value = true;
      resetWalk();
    });
    setDemoMode(mode);
    go('town');
  } finally {
    demoBusy.value = false;
  }
}

/** After that reload: start the demo. The mark says 'tried' until the demo opens, so a site that still fails is
 *  not reloaded again and again. */
export function resumeDemo() {
  const mode = sessionStorage.getItem(AFTER_RELOAD);
  if ((mode !== 'manual' && mode !== 'auto') || town.value) return;
  sessionStorage.setItem(AFTER_RELOAD, 'tried');
  void startDemo(mode);
}

/** The walk-through back at its first step, with nothing kept from an earlier one. */
function resetWalk() {
  demoStep.value = 0;
  demoFolded.value = false;
  demoSearchRequest.value = 0;
  demoApplied.value = null;
}

/** The player loaded a save of their own: the walk-through and the simulated helper end; the town stays. */
export function endDemo() {
  // (?helper=demo without the demo, for the screenshot scripts, keeps its simulated helper)
  if (!demo.value) return;
  batch(() => {
    demo.value = false;
    simHelper.value = false;
    // the simulated helper's answer is not the player's helper's
    helperStatus.value = null;
    helperError.value = null;
  });
  // the player's own helper, kept away from the demo in either mode, takes over again (or the status clears); a job
  // the simulated helper was still showing stops following, as it is no longer the helper in use (state.ts followJob)
  void refreshHelper();
}

/** Leave the demo: the sample town is put away and the start screen comes back. */
export function leaveDemo() {
  dropSearch();
  batch(() => {
    endDemo();
    resetWalk();
    proposal.value = null;
    lastResult.value = null;
    evaluation.value = null;
    selected.value = null;
    layout.value = {};
    planned.value = [];
    tuned.value = null;
    town.value = null;
    map.value = null;
    original.value = null;
  });
  go('start');
}

/** Take the walk-through to step `i`: the sheet, the proposal tab, the search, the layout put into the editor. */
export function goDemoStep(i: number) {
  const s = DEMO_STEPS[Math.max(0, Math.min(DEMO_STEPS.length - 1, i))];
  demoStep.value = DEMO_STEPS.indexOf(s);
  const applied = demoApplied.value;
  if (s.id !== 'apply' && applied && !proposal.value) {
    // back from Apply: the editor goes back to the save, and the proposal comes back to look at
    undo();
    proposal.value = applied;
  }
  if (s.id !== 'apply') demoApplied.value = null;
  switch (s.id) {
    case 'town': go('town'); break;
    case 'search': {
      go('optimise');
      const p = proposal.value;
      // a proposal searched for the other aim (the mode was switched): search again for this one
      if (p && p.evaluation.sim?.aimMode && p.evaluation.sim.aimMode !== aimMode.value) batch(() => { proposal.value = null; lastResult.value = null; });
      if (!proposal.value) demoSearchRequest.value++;
      break;
    }
    case 'compare': case 'steps': case 'harvest':
      optimiseTab.value = s.id;
      go('optimise');
      break;
    case 'apply':
      if (proposal.value) { demoApplied.value = proposal.value; acceptProposal(proposal.value); }
      go('apply');
      break;
  }
}
