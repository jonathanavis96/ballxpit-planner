import { describe, expect, it } from 'vitest';
import { settledOf, track } from './useAsync';

describe('settled promises (a sheet opened again shows a cached answer at its first paint)', () => {
  it('knows what a tracked promise settled to, once it has', async () => {
    const p = track(Promise.resolve(42));
    expect(settledOf(p)).toBeUndefined();
    await p;
    await Promise.resolve();
    expect(settledOf(p)).toEqual({ value: 42, error: null });
    expect(settledOf(null)).toBeUndefined();
  });
  it('a failed one keeps its message', async () => {
    const p = track(Promise.reject(new Error('no')));
    await p.catch(() => undefined);
    await Promise.resolve();
    expect(settledOf(p)).toEqual({ value: null, error: 'no' });
  });
});
