// The frame rate Manual mode simulates at by default: this screen's refresh rate, measured with requestAnimationFrame.
import { afterEach, describe, expect, it } from 'vitest';
import { fixedFrameDt, fpsMismatch, measureRefreshRate, median, snapRate } from './framerate';

const g = globalThis as { requestAnimationFrame?: (cb: (t: number) => void) => number };
const saved = g.requestAnimationFrame;
afterEach(() => { g.requestAnimationFrame = saved; });

/** A fake requestAnimationFrame at `hz`, with a few late frames (the median ignores them). */
function fakeScreen(hz: number) {
  let t = 0, n = 0;
  g.requestAnimationFrame = (cb) => { n++; t += 1000 / hz * (n % 17 === 0 ? 3 : 1); setTimeout(() => cb(t), 0); return n; };
}

describe('frame rate', () => {
  it('snaps a measurement to a common refresh rate, else rounds it', () => {
    expect(snapRate(143.2)).toBe(144);
    expect(snapRate(59.94)).toBe(60);
    expect(snapRate(164)).toBe(165);
    expect(snapRate(239.7)).toBe(240);
    expect(snapRate(212.4)).toBe(212);
    expect(median([5, 1, 3])).toBe(3);
    expect(median([4, 1, 3, 2])).toBe(2.5);
  });

  it('measures the median frame interval over about a second', async () => {
    for (const hz of [60, 120, 144, 165, 240]) {
      fakeScreen(hz);
      expect(await measureRefreshRate(1000)).toBe(hz);
    }
  });

  it('gives null without requestAnimationFrame (the engine default then applies)', async () => {
    g.requestAnimationFrame = undefined;
    expect(await measureRefreshRate()).toBeNull();
  });

  it('the fixed frame length is the game\'s own count read back as a float (helper/fixeddt.py dt_of_count)', () => {
    expect(fixedFrameDt(240)).toBe(Math.fround(1 / 240));
    expect(fixedFrameDt(60)).toBe(Math.fround(1 / 60));
    expect(fixedFrameDt(165)).toBe(Math.fround(855273 * (1 / 141120000)));
  });

  it('says a helper rate more than 3 % from the site\'s', () => {
    expect(fpsMismatch(144, 143.1)).toBeNull();
    expect(fpsMismatch(144, null)).toBeNull();
    expect(fpsMismatch(144, 240)).toMatch(/240 fps.*not 144.*1\.7x faster/);
    expect(fpsMismatch(240, 60)).toMatch(/4\.0x slower/);
  });
});
