// The building card on data without the game's wording (tools/strip_game_text.py, the public build): one line of the
// level's numbers, each with the unit the game's own description gives it (a farm's timer is minutes, not seconds).
import { describe, expect, it } from 'vitest';
import type { GameData } from '@ballxpit/engine';
import gamedata from '@ballxpit/engine/data/gamedata.json';
import { cardText } from './core';

/** The bundle as the public build ships it: no card text, everything else kept. */
function stripped(): GameData {
  const gd = structuredClone(gamedata) as unknown as GameData;
  for (const d of Object.values(gd.buildings)) for (const lv of d.levels ?? []) lv.text = lv.text.filter((s) => s.startsWith('Stat bonus: '));
  return gd;
}

describe('card text without the game wording', () => {
  const gd = stripped();

  it('gives idle harvester timers in minutes', () => {
    expect(cardText(gd, 'kIdleFarm', 1)).toEqual(['Bonus 2 · Holds 100 · Timer 5 min · Amount 2']);
    expect(cardText(gd, 'kIdleLumberyard', 1)[0]).toContain('Timer 8 min');
    expect(cardText(gd, 'kIdleStoneMine', 0)[0]).toContain('Timer 10 min');
  });

  it("gives a house's harvest timer in minutes", () => {
    expect(cardText(gd, 'kCozyHome', 0)[0]).toContain('Timer 9 min');
  });

  it('never shows a timer whose unit the game does not state', () => {
    for (const t of Object.keys(gd.buildings)) {
      for (let i = 0; i < (gd.buildings[t].levels ?? []).length; i++) {
        for (const line of cardText(gd, t, i)) {
          for (const timer of line.match(/Timer[^·]*/g) ?? []) expect(timer, `${t} level ${i}`).toMatch(/^Timer [\d.]+ (min|s|h) ?$/);
        }
      }
    }
    expect(cardText(gd, 'kFarm', 0)[0]).not.toContain('Timer');
  });

  it('keeps the units of other numbers', () => {
    expect(gd.buildings.kIdleLauncher.units?.harvest_length).toBe('s');
    expect(cardText(gd, 'kIdleLauncher', 0)[0]).toMatch(/Harvest length \d+ s/);
  });
});
