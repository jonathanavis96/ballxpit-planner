// The Upgrades sheet's "Wheat / Wood per hour, between harvests" is engine-rs's (appEvaluate's hourly: what the
// buildings with a worker make on their own), not a TypeScript model of regrowth and draws (lib/economy.ts, deleted
// 4 Dec: every number on the site comes from the Rust engine).
import { readFileSync } from 'node:fs';
import { describe, expect, it, vi } from 'vitest';
import { evaluate } from './core';
import { loadTest } from './test-engine';

const S = await loadTest(new Uint8Array(readFileSync(new URL('./fixtures/town.yankai', import.meta.url))));

describe('income per hour between harvests', () => {
  it('comes with the evaluation, from engine-rs, per resource', () => {
    const ev = evaluate(S, {}, [], { aim: 'scripted', goal: 'build' });
    expect(ev.hourly).toBeDefined();
    for (const r of ['kGold', 'kWheat', 'kWood', 'kStone']) {
      expect(Number.isFinite(ev.hourly![r])).toBe(true);
      expect(ev.hourly![r]).toBeGreaterThanOrEqual(0);
    }
    // the fixture town has staffed Farms and a Lumberyard: both make something between harvests
    expect(ev.hourly!.kWheat + ev.hourly!.kWood).toBeGreaterThan(0);
  });
});

describe('the Gold per run slider', () => {
  it('is engine-rs\'s: the save\'s average inside what the staffed Gold Mines can add', async () => {
    const { econ } = await import('./core');
    const g = econ(S, { aim: 'scripted', goal: 'build' }).gold_range!;
    const t = S.town as unknown as { stats: Record<string, number>; total_resources_ever: Record<string, number>;
      buildings: { id: number; type: string; state: string }[]; chars: { unlocked: unknown; worker_building_id: number | null }[] };
    expect(g.average).toBe(Math.round(t.total_resources_ever.kGold / t.stats.NumBattlesPlayed));
    const staffed = new Set(t.chars.filter((c) => c.unlocked && c.worker_building_id != null).map((c) => c.worker_building_id));
    expect(g.mines).toBe(t.buildings.filter((b) => b.type === 'kGoldMine' && b.state === 'kNormal' && staffed.has(b.id)).length);
    expect(g.min).toBeLessThanOrEqual(g.average);
    expect(g.max).toBeGreaterThan(g.average);
  });
});

describe('the engine request', () => {
  it('carries a result\'s hutAim beside its staffing, and nothing without one', () => {
    const spy = vi.spyOn(S.eng, 'appEvaluate');
    evaluate(S, {}, [], { aim: 'scripted', goal: 'build', hutAim: { 7: 44.5 } });
    expect(spy.mock.calls.at(-1)![3]).toMatchObject({ hutAim: { 7: 44.5 } });
    evaluate(S, {}, [], { aim: 'scripted', goal: 'build', hutAim: {} });
    expect(spy.mock.calls.at(-1)![3]).not.toHaveProperty('hutAim');
    evaluate(S, {}, [], { aim: 'scripted', goal: 'build' });
    expect(spy.mock.calls.at(-1)![3]).not.toHaveProperty('hutAim');
    spy.mockRestore();
  });
});
