// The order of moves from the save to a proposal, worked out in a worker (lib/sequence.ts can take seconds on a big
// town) and ended after MOVE_ORDER_MS whatever it is doing, so the proposal shows at once and the page never waits.
import type { BuildingView, Layout, MapInfo } from '../engine';
import { overlapOrder, type MoveStep } from './sequence';

/** sequence()'s own limit is 5 s; this one also covers a worker that has not started or does not answer. */
export const MOVE_ORDER_MS = 12_000;

export interface MoveOrder { ok: boolean; steps: MoveStep[]; error?: string }

const NO_ORDER = 'No order the game can follow was found in the time allowed: the town has too few free spots to park the buildings that are in the way. These moves are shown in the order that overlaps least; some land on a building that has not moved yet.';

/** Start working out the order. `done` resolves with it (or the order that overlaps least); `stop` ends the worker. */
export function moveOrder(map: MapInfo, base: BuildingView[], final: Layout, ms = MOVE_ORDER_MS): { done: Promise<MoveOrder>; stop: () => void } {
  let stop: () => void = () => undefined;
  const done = new Promise<MoveOrder>((res) => {
    const fallback = (why: string) => {
      console.warn('No move order found for this proposal (shown on screen):', why);
      let steps: MoveStep[] = [];
      try { steps = overlapOrder(map, base, final); } catch (e) { console.warn(e); }
      res({ ok: false, steps, error: NO_ORDER });
    };
    let w: Worker;
    try {
      w = new Worker(new URL('./sequence.worker.ts', import.meta.url), { type: 'module' });
    } catch (e) {
      fallback((e as Error).message);
      return;
    }
    let over = false;
    const end = (f?: () => void) => {
      if (over) return;
      over = true;
      clearTimeout(timer);
      w.terminate();
      f?.();
    };
    const timer = setTimeout(() => end(() => fallback(`no answer in ${ms / 1000} s`)), ms);
    stop = () => end();
    w.onmessage = (e: MessageEvent<{ steps?: MoveStep[]; error?: string }>) => end(() => {
      if (e.data.steps) res({ ok: true, steps: e.data.steps });
      else fallback(e.data.error ?? 'failed');
    });
    w.onerror = (e) => end(() => fallback(e.message || 'the worker failed'));
    w.postMessage({ map, base, final });
  });
  return { done, stop: () => stop() };
}
