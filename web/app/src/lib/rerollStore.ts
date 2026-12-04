// The Guild Hall's re-roll advice for the loaded town: worked out on a worker of its own when the Characters tab opens,
// kept until the town, the layout or a setting it depends on changes.
import { effect, signal } from '@preact/signals';
import { engine } from '../engine';
import type { RerollOut, RerollProgress, Town } from '../engine';
import { currentBuyRequest } from './buyStore';
import { requestKey } from './buynext';
import { searching } from '../state';

export interface RerollState { town: Town; key: string; prog: RerollProgress | null; out: RerollOut | null; error: string | null }
export const rerollState = signal<RerollState | null>(null);

let run: AbortController | null = null;

/** Start the run unless the one running or done is for the same town and settings. */
export function ensureReroll(t: Town | null): void {
  const req = currentBuyRequest();
  if (!req || !t) return;
  const key = requestKey(req);
  const cur = rerollState.peek();
  if (cur && cur.town === t && cur.key === key && !cur.error) return;
  run?.abort();
  const ac = new AbortController();
  run = ac;
  const set = (p: Partial<RerollState>) => { if (run === ac) rerollState.value = { ...rerollState.peek()!, ...p }; };
  rerollState.value = { town: t, key, prog: { done: 0, total: 0, what: '' }, out: null, error: null };
  engine.reroll(req, (prog) => set({ prog }), ac.signal).then(
    (out) => set({ out, prog: null }),
    (e: Error) => { if (e.name !== 'AbortError') set({ error: e.message, prog: null }); else if (run === ac) { run = null; rerollState.value = null; } },
  );
}

// a layout search takes every core: an unfinished run gives them up at once (Characters starts it again afterwards)
effect(() => {
  if (!searching.value) return;
  const cur = rerollState.peek();
  if (run && cur?.prog) {
    run.abort();
    run = null;
    rerollState.value = null;
  }
});
