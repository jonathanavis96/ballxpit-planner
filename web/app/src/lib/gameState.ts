// Whether the game is running on the game PC, for the Live game light (components/LiveView.tsx). The helper says so in
// its status (game_running), which the page otherwise asks for only now and then; here it is asked every POLL_MS while
// something shows the light and the page is visible (the helper asks Windows each time, so not often). While the live
// view is open each picture says it too, at once: a picture is an open game, "the game window is not open" a closed one.
import { effect, signal } from '@preact/signals';
import { useEffect } from 'preact/hooks';
import type { Helper } from '../helper/client';
import { helper, helperJob, helperStatus } from '../state';

/** true: open, false: closed, null: not known (no helper, or it did not say) */
export const gameOpen = signal<boolean | null>(null);
export const POLL_MS = 30_000;
/** when the game's state was last heard (ms): nothing is asked while that is fresh */
let heard = 0;
/** The game's state, from whoever heard it last. */
export function saidOpen(v: boolean | null) { heard = Date.now(); gameOpen.value = v; }

// the status the rest of the page asks for (connecting, once a minute, after a job) says it as well
effect(() => {
  const st = helperStatus.value;
  if (st) saidOpen(!!st.game_running);
  else { heard = 0; gameOpen.value = null; }
});

/** What a failed live picture says about the game: closed, open (minimised, behind a window), or nothing. */
export function openFromFailure(msg: string): boolean | null {
  if (/window is not open/i.test(msg)) return false;
  if (/minimised|behind another window|off its monitor|came to the front/i.test(msg)) return true;
  return null;
}

let asking: Helper | null = null;
/** Ask the helper now (one question at a time to it). An answer from a helper no longer in use is dropped. */
export async function askGame(h: Helper): Promise<void> {
  if (asking === h) return;
  asking = h;
  try {
    const s = await h.status();
    if (helper.value === h) saidOpen(!!s.game_running);
  } catch {
    if (helper.value === h) gameOpen.value = null;
  } finally {
    if (asking === h) asking = null;
  }
}

let users = 0;
let timer: ReturnType<typeof setInterval> | undefined;
/** Asked only when nobody has said lately, the page is in view and no job has the game PC busy. */
const look = () => {
  const h = helper.value;
  if (!h || h.mock || !helperStatus.value || document.visibilityState !== 'visible') return;
  if (Date.now() - heard < POLL_MS - 5000 || (helperJob.value && !helperJob.value.over)) return;
  void askGame(h);
};
/** Keep gameOpen fresh while the component is shown (one poll for all of them). */
export function useGameOpen(): boolean | null {
  useEffect(() => {
    if (users++ === 0) {
      look();
      timer = setInterval(look, POLL_MS);
      document.addEventListener('visibilitychange', look);
    }
    return () => {
      if (--users > 0) return;
      clearInterval(timer);
      document.removeEventListener('visibilitychange', look);
    };
  }, []);
  return gameOpen.value;
}
