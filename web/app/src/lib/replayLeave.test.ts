// A worker that leaves the field before the clock runs out (its path ends 'returned': past a bound line) is seen
// leaving, not vanishing: drawn on along its last heading and fading for LEAVE_SECS, a "lost" mark where it left, and
// counted as lost (5 Dec: a launch into a pocket lost every worker under the bottom wall and the replay showed them
// simply disappear). The cursor gives the same frames.
import { describe, expect, it, vi } from 'vitest';
vi.mock('../engine', () => ({ engine: {} }));

import { LEAVE_SECS, ReplayCursor, replayFrame, type Replay } from './replay';

const rep: Replay = {
  launchX: 0,
  duration: 10,
  workers: [
    // goes down at 1 unit / s and leaves at t = 2, at (0, -1)
    { char: 'kA', name: 'A', speed: 5, end: 'returned', path: [[0, 1, 0, null, null], [0, 0, 1, 'wall', 5], [0, -1, 2, null, null]] },
    // flies to the clock's end
    { char: 'kB', name: 'B', speed: 5, end: 'clock', path: [[1, 0, 0, null, null], [1, 5, 10, null, null]] },
  ],
  events: [],
  stock: {},
  need: {},
  stockFrom: 'model',
  totals: { collected: {}, gold: 0, bp: 0 },
};

describe('a worker leaving the field', () => {
  it('is drawn flying on and fading, marked lost, then gone', () => {
    const before = replayFrame(rep, 1.5, []);
    expect(before.out).toBe(2);
    expect(before.lost).toBe(0);

    const mid = replayFrame(rep, 2 + LEAVE_SECS / 2, []);
    expect(mid.out).toBe(1);
    expect(mid.lost).toBe(1);
    const b = mid.layers.balls!.find((x) => x.c !== mid.layers.balls![1]?.c) ?? mid.layers.balls![0];
    expect(b.x).toBeCloseTo(0);
    expect(b.y).toBeCloseTo(-1 - LEAVE_SECS / 2);   // on down past where it left, at its last speed
    expect(b.a).toBeCloseTo(0.5);
    expect(mid.layers.pops!.some((p) => p.text === 'lost' && p.y === -1 + 0.3)).toBe(true);

    const after = replayFrame(rep, 2 + LEAVE_SECS + 0.01, []);
    expect(after.layers.balls!.length).toBe(1);
    expect(after.lost).toBe(1);
    expect(after.layers.pops!.some((p) => p.text === 'lost')).toBe(false);
  });

  it('the cursor gives the same frames', () => {
    const cur = new ReplayCursor(rep, []);
    for (let t = 0; t <= 4; t += 1 / 30) expect(cur.at(t)).toEqual(replayFrame(rep, t, []));
  });
});
