// The Town sheet's headline is what the town makes per hour (resources + XP + build points). 3 Dec, live with the
// helper: it showed -7,371 gold equivalents while the town produced 452.6 wheat, 412.6 gold ... an hour, because the
// layout rules' penalties (build sites short of build points, resource tiles not harvested), which steer the search,
// were shown as the town's value. The headline is now `town`; the rules it breaks are listed in plain words.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { evaluate } from './core';
import { loadTest } from './test-engine';
import { ruleCount, townOf } from '../lib/format';

const S = await loadTest(new Uint8Array(readFileSync(new URL('./fixtures/town.yankai', import.meta.url))));

describe('town value per hour', () => {
  it('is resources + XP + build points, with the broken layout rules listed apart', () => {
    for (const aim of ['scripted', 'human'] as const) {
      const ev = evaluate(S, {}, [], { aim, goal: 'build' });
      const m = Object.fromEntries(ev.score.metrics.map((x) => [x.key, x.value as number]));
      const town = townOf(ev.score);
      expect(town).toBeCloseTo(m.v_production + m.v_xp + m.v_bp, 6);
      expect(town).toBeGreaterThan(0);
      // the score is income since 4 Dec (#167): only real losses count, so the search's score is the town's value unless a
      // standing rule (build first, unlock first) is broken; never above it
      // (town is the sum of three metrics kept to 3 decimals: up to 0.0015 of rounding against the unrounded total)
      expect(ev.score.total).toBeLessThanOrEqual(town + Math.abs(m.v_structure ?? 0) + 2e-3);
      const rules = ev.score.rules ?? [];
      expect(ruleCount(ev.score)).toBe(rules.reduce((a, r) => a + r.count, 0));
      for (const r of rules) {
        expect(r.count).toBeGreaterThan(0);
        expect(r.points).toBeLessThan(0);
        expect(r.text).toMatch(/^\d+ /);
        expect(r.text).not.toMatch(/penalty|sites_short|dead_tiles|undefined|NaN/);
      }
      // nothing is lost: the search's score is the value, the layout-shape term and the rule penalties (no moves)
      const pen = rules.reduce((a, r) => a + r.points, 0);
      expect(ev.score.total).toBeCloseTo(town + m.v_structure + pen, 2); // the parts are kept to 3 decimals
      // the unmoved save scores the same as "the save"
      expect(townOf(ev.save)).toBeCloseTo(town, 9);
    }
  });

  it('names each broken rule in plain words', () => {
    const ev = evaluate(S, {}, [], { aim: 'scripted', goal: 'build' });
    const text = (ev.score.rules ?? []).map((r) => r.text).join(' | ');
    // income only (#167): the rules left are build first and unlock first; each, when broken, in plain words
    for (const t of text ? text.split(' | ') : []) expect(t).toMatch(/building sites? gets? fewer than 8 build points from a harvest|unlock/);
  });
});
