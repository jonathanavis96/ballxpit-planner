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
