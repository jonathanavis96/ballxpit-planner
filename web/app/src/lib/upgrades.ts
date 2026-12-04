// Port of tools/upgrades_available.classify() plus each row's next-level effect: contract `upgrades()`.
import type { Cost, Town, UpgradeRow, UpgradeState } from '../engine/types';
import { bdef, RES, STAT_NAME } from './appdata';

export function nextEffect(type: string, storedLvl: number): string {
  const d = bdef(type);
  if (!d) return '';
  const next = storedLvl + 1;
  if (next >= d.maxLevel) return '';
  if (d.statBonus) return `Every character gets +${d.bonusAmt[next]} ${STAT_NAME[d.statBonus] ?? d.statBonus} instead of +${d.bonusAmt[storedLvl]}`;
  if (d.statScaling) return `${STAT_NAME[d.statScaling] ?? d.statScaling} scaling goes up one grade`;
  if (d.workstation && d.harvestKind === 'workstation') {
    const t0 = (d.taskSecs[storedLvl] ?? 0) / 60, t1 = (d.taskSecs[next] ?? 0) / 60;
    return `Takes ${d.strength[next]} from each tile every ${t1} min, instead of ${d.strength[storedLvl]} every ${t0} min`;
  }
  if (d.resource) {
    const t0 = (d.taskSecs[storedLvl] ?? 0) / 60, t1 = (d.taskSecs[next] ?? 0) / 60;
    return `Holds ${d.capacity[next]} instead of ${d.capacity[storedLvl]}; grows back 1 every ${t1} min instead of ${t0}`;
  }
  const card = d.cards[next]?.[d.cards[next].length - 1];
  if (card) return card;
  // Data without the game's wording (tools/strip_game_text.py): say what the ability number becomes.
  const b0 = d.bonusAmt[storedLvl], b1 = d.bonusAmt[next];
  return b1 != null && b1 !== b0 ? `Ability ${b1} (now ${b0 ?? 0})` : '';
}

const mins = (secs: number | null | undefined) => `${+((secs ?? 0) / 60).toFixed(1)} min`;
/** What the next level gives, in a few words for Buy next's one-line rows (4 Dec: "too much text"), the stored level as
 *  nextEffect's, in plain words (4 Dec audit): "Each holds 5 instead of 3 and grows back every 6 min instead of 8". Empty at
 *  the top level or with nothing to say. */
export function nextGives(type: string, storedLvl: number): string {
  const d = bdef(type);
  if (!d || storedLvl < 0) return '';
  const next = storedLvl + 1;
  if (next >= d.maxLevel) return '';
  if (d.statBonus) return `Everyone gets +${d.bonusAmt[next]} ${STAT_NAME[d.statBonus] ?? d.statBonus} instead of +${d.bonusAmt[storedLvl]}`;
  if (d.statScaling) return `${STAT_NAME[d.statScaling] ?? d.statScaling} scaling goes up one grade`;
  if (d.workstation && d.harvestKind === 'workstation') {
    return `Takes ${d.strength[next]} every ${mins(d.taskSecs[next])} instead of ${d.strength[storedLvl]} every ${mins(d.taskSecs[storedLvl])}`;
  }
  if (d.resource) return `Each holds ${d.capacity[next]} instead of ${d.capacity[storedLvl]} and grows back every ${mins(d.taskSecs[next])} instead of ${mins(d.taskSecs[storedLvl])}`;
  return nextEffect(type, storedLvl);
}

export function upgradeRows(town: Town): UpgradeRow[] {
  const have = town.resources;
  return town.buildings.map((b): UpgradeRow => {
    const d = bdef(b.type);
    const lvl = b.upgrade_lvl;
    const maxLevel = d?.maxLevel ?? 1;
    const base = { id: b.id, type: b.type, name: b.name, level: lvl + 1, maxLevel, cost: {} as Cost, shortBy: {} as Cost,
      nextEffect: nextEffect(b.type, lvl) };
    let state: UpgradeState;
    if (b.state !== 'kNormal') state = 'busy';
    else if (maxLevel <= 1) state = 'none';
    else if (lvl + 1 >= maxLevel) state = 'max';
    else {
      base.cost = d!.upgradeCost[lvl] ?? {};
      for (const r of RES) {
        const need = base.cost[r] ?? 0;
        if (need > (have[r] ?? 0)) base.shortBy[r] = need - (have[r] ?? 0);
      }
      state = Object.keys(base.shortBy).length ? 'short' : 'afford';
    }
    return { ...base, state };
  });
}
