import { describe, expect, it } from 'vitest';
import { buyIn, buyLimit, buyOut, buyProgress, newBuyRun, type BuyTask } from './buyRun';

const t = (w: number, buy = true): BuyTask => ({ w, what: 'Build Forest', buy });

describe('buy next progress', () => {
  it('counts purchases of all, and says about how long is left from the speed measured', () => {
    const run = newBuyRun();
    run.purchases = 40; // land still to be handed out
    for (let i = 0; i < 10; i++) buyOut(run, 'score', t(50));
    buyOut(run, 'score', t(1, false)); // a plot's choice: no purchase of its own
    expect(buyProgress(run, 100, 4, 4)).toMatchObject({ phase: 'score', done: 0, total: 40, leftMs: null });
    for (let i = 0; i < 5; i++) buyIn(run, 'score', t(50), 1000); // 20 ms a unit of work
    const p = buyProgress(run, 1250, 4, 4);
    expect(p).toMatchObject({ phase: 'score', done: 5, total: 40 });
    expect(p.leftMs).toBeCloseTo((20 * 251) / 4, 5);
    run.ahead = 400;
    expect(buyProgress(run, 1250, 4, 4).leftMs!).toBeGreaterThan(p.leftMs!);
  });

  it('the bar never goes back when more work turns up', () => {
    const run = newBuyRun();
    for (let i = 0; i < 4; i++) buyOut(run, 'score', t(50));
    for (let i = 0; i < 3; i++) buyIn(run, 'score', t(50), 500);
    const a = buyProgress(run, 1500, 1, 1).frac;
    run.ahead = 5000;
    expect(buyProgress(run, 1600, 1, 1).frac).toBeGreaterThanOrEqual(a);
  });

  it('every task has a time limit, between 20 and 60 s', () => {
    const run = newBuyRun();
    expect(buyLimit(run, 'score', t(50))).toBe(60_000);
    buyOut(run, 'score', t(100));
    buyIn(run, 'score', t(100), 1000);
    expect(buyLimit(run, 'score', t(50))).toBe(20_000);
    expect(buyLimit(run, 'deep', t(1e6))).toBe(60_000);
    expect(buyLimit(run, 'deep', t(400))).toBe(32_000);
  });
});
