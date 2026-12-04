import { beforeEach, describe, expect, it } from 'vitest';
import { clampPlace, EDGE, keepPlace, MIN_W, readPlace } from './floatPanel';

const tall = (w: number) => 80 + (w * 9) / 16;

describe('clampPlace', () => {
  const win = { w: 1600, h: 900 };
  it('leaves a place inside the window alone', () => {
    expect(clampPlace({ x: 300, y: 200, w: 440 }, win, tall)).toEqual({ x: 300, y: 200, w: 440 });
  });
  it('keeps the whole panel inside, dragged past any edge', () => {
    expect(clampPlace({ x: -500, y: -500, w: 440 }, win, tall)).toMatchObject({ x: EDGE, y: EDGE });
    const p = clampPlace({ x: 9999, y: 9999, w: 440 }, win, tall);
    expect(p.x + p.w).toBeLessThanOrEqual(win.w - EDGE);
    expect(p.y + tall(p.w)).toBeLessThanOrEqual(win.h - EDGE + 1);
  });
  it('a place kept on a big window fits a small one, its bar in view', () => {
    const small = { w: 360, h: 300 };
    const p = clampPlace({ x: 1200, y: 700, w: 900 }, small, tall);
    expect(p.x).toBeGreaterThanOrEqual(EDGE);
    expect(p.y).toBeGreaterThanOrEqual(EDGE);
    expect(p.x + p.w).toBeLessThanOrEqual(small.w - EDGE);
  });
  it('is never narrower than the least width', () => {
    expect(clampPlace({ x: 0, y: 0, w: 10 }, win, tall).w).toBe(MIN_W);
  });
});

describe('the kept place', () => {
  beforeEach(() => localStorage.clear());
  it('comes back, and a broken one is ignored', () => {
    keepPlace('p', { x: 1, y: 2, w: 300 });
    expect(readPlace('p')).toEqual({ x: 1, y: 2, w: 300 });
    localStorage.setItem('p', '{"x":"a"}');
    expect(readPlace('p')).toBeNull();
    localStorage.setItem('p', 'nonsense');
    expect(readPlace('p')).toBeNull();
  });
});
