// The game's frame rate on the player's PC sets the simulated bounce paths (the game moves the workers by each frame's
// own delta), and it differs per screen and setting (60, 120, 144, 165, 240 Hz, VSync, frame caps). Manual mode
// starts from this browser's refresh rate, measured here: the game usually runs at the screen's rate with VSync on.

/** Common screen refresh rates: a measurement within 3 % of one is shown as that rate. */
const COMMON = [30, 50, 60, 72, 75, 90, 100, 120, 144, 165, 170, 175, 180, 200, 240, 280, 300, 360, 480, 500];

/** A measured rate, snapped to a common refresh rate when within 3 % of one, else rounded. */
export function snapRate(fps: number): number {
  const near = COMMON.find((r) => Math.abs(fps - r) / r <= 0.03);
  return near ?? Math.round(fps);
}

/** The fast harvest's frame rate (the "Fast harvest" setting; helper/fixeddt.py FAST_HZ, engine-rs harvest::FAST_FRAME_HZ):
 *  every frame 1/25 s of game time, so the game runs its harvest as many times faster than real time as it renders frames
 *  over 25 a second, still exact (two physics passes of exactly 0.02 s a frame; notes/fixed-dt.md "Fast harvest"). */
export const FAST_HZ = 25;

/** The exact frame length the helper fixes a harvest at for a rate: the game's own count (round(141120000 / fps) ticks) read
 *  back as a float, as helper/fixeddt.py dt_of_count and the engine's frameDtForRate do. */
export function fixedFrameDt(fps: number): number {
  return Math.fround(Math.round(141120000 / fps) * (1 / 141120000));
}

/** The site's rate against the one the helper knows for the game's PC: what to say when they are more than 3 % apart. */
export function fpsMismatch(site: number, own: number | null | undefined): string | null {
  if (!own || !(own > 0)) return null;
  const o = snapRate(own);
  if (Math.abs(site / o - 1) <= 0.03) return null;
  const x = site > o ? site / o : o / site;
  return `The helper finds ${o} fps on your game's PC, not ${Math.round(site)}. The harvest still runs at ${Math.round(site)} fps, about ${x.toFixed(1)}x ${site > o ? 'slower' : 'faster'} to watch.`;
}

/** The median of `xs` (non-empty). */
export function median(xs: number[]): number {
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

/** This browser's refresh rate: the median frame interval of requestAnimationFrame over about `ms` milliseconds,
 *  as frames per second (snapped to a common rate). null without requestAnimationFrame, in a hidden tab (frames are
 *  throttled) or with too few frames to tell. */
export function measureRefreshRate(ms = 1000): Promise<number | null> {
  const raf = globalThis.requestAnimationFrame;
  if (typeof raf !== 'function' || (typeof document !== 'undefined' && document.visibilityState === 'hidden')) return Promise.resolve(null);
  return new Promise((resolve) => {
    const gaps: number[] = [];
    let last: number | null = null, start: number | null = null;
    const tick = (t: number) => {
      if (last !== null) gaps.push(t - last);
      last = t;
      start ??= t;
      if (t - start < ms) raf(tick);
      else {
        const ok = gaps.filter((g) => g > 0);
        resolve(ok.length >= 10 ? snapRate(1000 / median(ok)) : null);
      }
    };
    raf(tick);
  });
}
