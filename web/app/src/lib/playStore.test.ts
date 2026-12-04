import { describe, expect, it } from 'vitest';
import type { Town } from '../engine';
import { playBusy, playEnded, playState } from './playStore';

describe('who to play next, before the re-roll advice', () => {
  const t = {} as Town, other = {} as Town;
  it('has not ended before it starts, nor while it runs', () => {
    playState.value = null;
    expect(playEnded(t)).toBe(false);
    playState.value = { town: t, key: 'k', prog: { done: 0, total: 3, what: '' }, out: null, error: null };
    expect(playBusy(t)).toBe(true);
    expect(playEnded(t)).toBe(false);
  });
  it('has ended with a result or an error, for that town only', () => {
    playState.value = { town: t, key: 'k', prog: null, out: { aim: 'scripted', base: 1, rows: [], ms: 1 }, error: null };
    expect(playEnded(t)).toBe(true);
    expect(playEnded(other)).toBe(false);
    playState.value = { town: t, key: 'k', prog: null, out: null, error: 'x' };
    expect(playEnded(t)).toBe(true);
  });
});
