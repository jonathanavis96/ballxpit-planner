// Try the demo: a sample town bundled with the site (a save the game wrote, frozen and checked for names and paths by
// scripts/make-demo-save.mjs), walked through the whole flow with no file: Town, Optimise with its live stats, the
// moves step by step, the before/after harvest replay, and what Apply would do. In Fully automated the helper is
// simulated in the page (helper/client.ts mockHelper): every step it would take is shown, nothing runs or is written.
import { batch, signal } from '@preact/signals';
import demoSaveUrl from '../data/demo-town.yankai?url';
import type { SearchResult } from '../engine';
import {
  acceptProposal, aimMode, demo, evaluation, go, helperError, helperStatus, layout, loadError, loadSave, map, optimiseTab,
  original, planned, playMode, proposal, refreshHelper, selected, simHelper, dropSearch, town, tuned, undo,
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
async function demoBytes(): Promise<Uint8Array> {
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

/** Load the sample town and start the walk-through at its first step. */
export async function startDemo(mode: DemoMode = playMode.value) {
  demoBusy.value = true;
  loadError.value = null;
  try {
    const bytes = await demoBytes();
    await loadSave(bytes, DEMO_FILE);
    if (loadError.value) return;
    batch(() => {
      demo.value = true;
      resetWalk();
    });
    setDemoMode(mode);
    go('town');
  } catch (e) {
    loadError.value = (e as Error).message;
  } finally {
    demoBusy.value = false;
  }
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
      if (p && p.evaluation.sim?.aimMode && p.evaluation.sim.aimMode !== aimMode.value) proposal.value = null;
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
