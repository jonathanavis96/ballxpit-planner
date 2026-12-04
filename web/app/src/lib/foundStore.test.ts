import { signal } from '@preact/signals';
import { beforeEach, describe, expect, it } from 'vitest';
import type { SearchProgress, SearchResult } from '../engine/types';
import { forgetFound, foundKeeper, storedFound } from './foundStore';

const p = (elapsedMs: number, total: number, changed: number[] = [1]) => ({
  iters: 5, best: total, current: total, elapsedMs, budgetMs: 1e5, changed, found: { layout: { 1: { x: total, y: 0, rot: 0 } }, planned: [], total },
}) as unknown as SearchProgress;

describe('foundKeeper', () => {
  beforeEach(() => forgetFound());

  it('keeps the best layout as the search runs, at most every 2 s, under the save it is for', () => {
    const k = foundKeeper(signal('abc'), { aim: 'human' });
    k.progress(p(100, 5, [])); // the start layout: nothing moved
    expect(storedFound.value).toBeNull();
    k.progress(p(2100, 6));
    expect(storedFound.value).toMatchObject({ sha1: 'abc', aim: 'human', ended: false, layout: { 1: { x: 6 } } });
    k.progress(p(3000, 7)); // too soon
    expect(storedFound.value!.layout[1].x).toBe(6);
    k.progress(p(4200, 7));
    expect(storedFound.value!.layout[1].x).toBe(7);
    k.progress(p(9000, 7)); // no better
    expect(JSON.parse(localStorage.getItem('foundLayout')!).layout[1].x).toBe(7);
  });

  it('keeps the settings the search ran with (put back on the form when it is shown again after a reload)', () => {
    const r = { layout: { 1: { x: 9, y: 0, rot: 0 } }, planned: [], iters: 3, stopped: true, evaluation: { relations: { moved: [1] } } } as unknown as SearchResult;
    foundKeeper(signal('abc'), { aim: 'scripted', seconds: 120, seed: 3, planned: ['kFarm'], scaffold: [4], noReserve: true }).result(r);
    expect(storedFound.value).toMatchObject({ aim: 'scripted', stopped: true,
      settings: { seconds: 120, seed: 3, planned: ['kFarm'], scaffold: [4], noReserve: true, startFromEdits: false } });
  });

  it('keeps the result, and nothing for a result that moves nothing', () => {
    const r = (moved: number[]) => ({ layout: { 1: { x: 9, y: 0, rot: 0 } }, planned: [], iters: 3, evaluation: { relations: { moved } } }) as unknown as SearchResult;
    foundKeeper(signal('abc'), {}).result(r([]));
    expect(storedFound.value).toBeNull();
    foundKeeper(signal('abc'), {}).result(r([1]));
    expect(storedFound.value).toMatchObject({ ended: true, layout: { 1: { x: 9 } } });
  });

  it('a search that ends with nothing puts back what an earlier one found', () => {
    const none = { layout: {}, planned: [], iters: 3, evaluation: { relations: { moved: [] } } } as unknown as SearchResult;
    const k0 = foundKeeper(signal('abc'), {});
    k0.progress(p(2100, 6));
    k0.result(none); // its own checks kept the save's layout: the one found on the way is not offered
    expect(storedFound.value).toBeNull();
    const k1 = foundKeeper(signal('abc'), {});
    k1.progress(p(2100, 8));
    const k2 = foundKeeper(signal('abc'), {});
    k2.progress(p(2100, 5));
    k2.result(none);
    expect(storedFound.value!.layout[1].x).toBe(8);
  });

  it('a planned-building search is on another scale: its layout replaces the main search\'s', () => {
    const k = foundKeeper(signal('abc'), {});
    k.progress(p(2100, 1000));
    k.progress({ ...p(2300, 900), phase: 2 });
    expect(storedFound.value!.layout[1].x).toBe(900);
  });

  it('without the save\'s hash yet, keeps nothing', () => {
    foundKeeper(signal<string | null>(null), {}).progress(p(5000, 6));
    expect(storedFound.value).toBeNull();
  });
});
