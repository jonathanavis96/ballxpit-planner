// Who to play next for the loaded town, ranked by the engine (engine-rs buynext/play.rs) on workers of its own when the
// Characters tab opens; kept until the town, the layout or a setting it depends on changes. The re-roll advice waits for
// it (both take every core).
import { effect, signal } from '@preact/signals';
import { engine } from '../engine';
import type { PlayOut, RerollProgress, Town } from '../engine';
import { currentBuyRequest } from './buyStore';
import { requestKey } from './buynext';
import { searching } from '../state';

export interface PlayState { town: Town; key: string; prog: RerollProgress | null; out: PlayOut | null; error: string | null }
export const playState = signal<PlayState | null>(null);

let run: AbortController | null = null;

/** Start the ranking of `chars` unless the one running or done is for the same town and settings. */
export function ensurePlayOrder(t: Town | null, chars: string[]): void {
  const req = currentBuyRequest();
  if (!req || !t) return;
  const key = `${requestKey(req)}|${chars.join(',')}`;
  const cur = playState.peek();
  if (cur && cur.town === t && cur.key === key && !cur.error) return;
  run?.abort();
  const ac = new AbortController();
  run = ac;
  const set = (p: Partial<PlayState>) => { if (run === ac) playState.value = { ...playState.peek()!, ...p }; };
  playState.value = { town: t, key, prog: { done: 0, total: chars.length, what: '' }, out: null, error: null };
  engine.playOrder({ ...req, chars }, (prog) => set({ prog }), ac.signal).then(
    (out) => set({ out, prog: null }),
    (e: Error) => { if (e.name !== 'AbortError') set({ error: e.message, prog: null }); else if (run === ac) { run = null; playState.value = null; } },
  );
}

/** Whether the ranking for `t` is still running (the re-roll advice starts after it). */
export function playBusy(t: Town | null): boolean {
  const s = playState.value;
  return !!s && s.town === t && !!s.prog;
}

/** Whether the ranking for `t` has ended (a result or an error), read now rather than from the last render: the re-roll
 *  advice starts only then, so the two never hold the workers at once. */
export function playEnded(t: Town | null): boolean {
  const s = playState.peek();
  return !!s && s.town === t && !s.prog;
}

// a layout search takes every core: an unfinished run gives them up at once (Characters starts it again afterwards)
effect(() => {
  if (!searching.value) return;
  const cur = playState.peek();
  if (run && cur?.prog) {
    run.abort();
    run = null;
    playState.value = null;
  }
});
