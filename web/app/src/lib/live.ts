// The live game view's loop (components/LiveView.tsx): one picture at a time from the helper, at most `fps` a
// second, while `on()` holds. A failed picture (no game window, the game behind another window) is reported and
// asked again after 2 s; nothing is captured between requests (helper/live.py).
import type { Helper } from '../helper/client';

/** Ask for frames one after another, at most `fps` a second, while `on`. */
export async function runLive(h: Pick<Helper, 'liveFrame'>, fps: number, width: () => number, on: () => boolean,
  show: (url: string) => void, fail: (msg: string) => void, sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))) {
  const gap = 1000 / Math.max(0.2, Math.min(fps, 3));
  while (on()) {
    const t0 = performance.now();
    try {
      const blob = await h.liveFrame(width());
      if (!on()) break;
      show(URL.createObjectURL(blob));
    } catch (e) {
      if (!on()) break;
      fail((e as Error).message);
      await sleep(2000);
      continue;
    }
    const wait = gap - (performance.now() - t0);
    if (wait > 0) await sleep(wait);
  }
}

