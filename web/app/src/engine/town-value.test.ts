// The Town sheet's headline is what the town makes per hour (resources + XP + build points). 3 Dec, live with the
// helper: it showed -7,371 gold equivalents while the town produced 452.6 wheat, 412.6 gold ... an hour, because the
// layout rules' penalties (build sites short of build points, resource tiles not harvested), which steer the search,
// were shown as the town's value. The headline is now `town`; the rules it breaks are listed in plain words.
import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import gamedata from '@ballxpit/engine/data/gamedata.json';
import { loadGameData } from '@ballxpit/engine';
import { evaluate, loadSave } from './core';
import { ruleCount, townOf } from '../lib/format';

const S = loadSave(loadGameData(gamedata), new Uint8Array(readFileSync(new URL('./fixtures/town.yankai', import.meta.url))));

describe('town value per hour', () => {
  it('is resources + XP + build points, with the broken layout rules listed apart', () => {
    for (const aim of ['scripted', 'human'] as const) {
      const ev = evaluate(S, {}, [], { aim, goal: 'build' });
      const m = Object.fromEntries(ev.score.metrics.map((x) => [x.key, x.value as number]));
      const town = townOf(ev.score);
      expect(town).toBeCloseTo(m.v_production + m.v_xp + m.v_bp, 6);
      expect(town).toBeGreaterThan(0);
      // the save's own layout breaks rules here, so the search's score sits below what the town makes (with the
      // save's own harvest rate, PR #28, the town makes enough that the score is no longer below zero)
      expect(ev.score.total).toBeLessThan(town - 100);
      const rules = ev.score.rules ?? [];
      expect(ruleCount(ev.score)).toBeGreaterThan(0);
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

  it('names each rule in plain words', () => {
    const ev = evaluate(S, {}, [], { aim: 'scripted', goal: 'build' });
    const text = (ev.score.rules ?? []).map((r) => r.text).join(' | ');
    expect(text).toMatch(/building sites? gets? fewer than 8 build points from a harvest|wheat fields?, forests? or boulders? (is|are) not harvested enough/);
  });
});
