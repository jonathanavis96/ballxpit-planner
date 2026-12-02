// Character levels, next unlocks and who to play next, from the save and the game's XP table.
import type { Evaluation, SaveChar, Town } from '../engine/types';
import { abilityTier, AD, bdef } from './appdata';

export interface Milestone { storedLvl: number; shown: number; what: string; xpLeft: number }
export interface CharRow {
  c: SaveChar;
  shown: number;
  xpToNext: number | null;
  xpNeeded: number | null;
  house: string | null;
  houseName: string | null;
  abilityOn: boolean;
  next: Milestone | null;
  job: string | null;
}

function xpBetween(c: SaveChar, toStored: number): number {
  const table = AD.characters[c.type]?.xpToNext ?? [];
  let need = -c.cur_xp;
  for (let l = c.lvl; l < toStored; l++) need += table[l] ?? 0;
  return Math.max(0, need);
}

export function characterRows(town: Town): CharRow[] {
  const names = new Map(town.buildings.map((b) => [b.id, b.name]));
  return town.chars.filter((c) => c.unlocked).map((c) => {
    const d = AD.characters[c.type];
    const table = d?.xpToNext ?? [];
    const house = d?.house ?? null;
    const ms: Milestone[] = [];
    for (const l of d?.harvestUpgradeLvls ?? []) ms.push({ storedLvl: l, shown: l + 1, what: 'a harvest upgrade', xpLeft: 0 });
    if (house) {
      AD.houseAbilityLvls.forEach((l, i) => ms.push({ storedLvl: l, shown: l + 1, xpLeft: 0,
        what: i === 0 ? `switches on the ${bdef(house)?.name ?? 'house'} ability` : `a stronger ${bdef(house)?.name ?? 'house'} ability` }));
    }
    ms.sort((a, b) => a.storedLvl - b.storedLvl);
    const nextMs = ms.filter((m) => m.storedLvl > c.lvl);
    const first = nextMs[0];
    const next = first ? { ...first, what: nextMs.filter((m) => m.storedLvl === first.storedLvl).map((m) => m.what).join(' and '),
      xpLeft: xpBetween(c, first.storedLvl) } : null;
    return {
      c, shown: c.lvl + 1,
      xpNeeded: table[c.lvl] ?? null,
      xpToNext: table[c.lvl] != null ? Math.max(0, table[c.lvl]! - c.cur_xp) : null,
      house, houseName: house ? bdef(house)?.name ?? house : null,
      abilityOn: house ? abilityTier(c.lvl) >= 0 : false,
      next,
      job: c.worker_building_id != null ? names.get(c.worker_building_id) ?? 'a workstation' : null,
    };
  });
}

export interface Suggestion { row: CharRow; reason: string }

/** Whom to play next: a house aura that helps other houses comes first while it is off, then the house ability
 *  closest to switching on, then the nearest harvest upgrade. */
export function suggestNext(rows: CharRow[], ev: Evaluation | null, town: Town): Suggestion | null {
  const houseIds = new Map(town.buildings.map((b) => [b.type, b.id]));
  const auraReach = (type: string) => ev?.relations.ranges.find((r) => r.id === houseIds.get(type) && r.kind === 'aura')?.reach.length ?? 0;
  const builtHouse = (r: CharRow) => !!r.house && houseIds.has(r.house);
  const aura = rows.filter((r) => builtHouse(r) && !r.abilityOn && bdef(r.house!)?.aura === 'house' && r.next)
    .sort((a, b) => a.next!.xpLeft - b.next!.xpLeft)[0];
  if (aura) {
    const n = auraReach(aura.house!);
    const bonus = bdef(aura.house!)?.bonusAmt[0] ?? 20;
    return { row: aura, reason: `${aura.next!.xpLeft.toLocaleString('en-GB')} XP to level ${aura.next!.shown} switches on the ${aura.houseName}: +${bonus}% XP for the ${n} houses in its range, so every later level comes faster.` };
  }
  const house = rows.filter((r) => builtHouse(r) && !r.abilityOn && r.next).sort((a, b) => a.next!.xpLeft - b.next!.xpLeft)[0];
  if (house) {
    return { row: house, reason: `${house.next!.xpLeft.toLocaleString('en-GB')} XP to level ${house.next!.shown}, which ${house.next!.what}.` };
  }
  const any = rows.filter((r) => r.next).sort((a, b) => a.next!.xpLeft - b.next!.xpLeft)[0];
  return any ? { row: any, reason: `${any.next!.xpLeft.toLocaleString('en-GB')} XP to level ${any.next!.shown}, which brings ${any.next!.what}.` } : null;
}

export interface BlueprintGroup { biome: string; key: string; completed: boolean; missing: string[]; owned: string[] }

export function blueprints(town: Town) {
  const has = new Set(town.blueprints.filter((b) => b.has).map((b) => b.type));
  const done = new Map(town.level_data.map((l) => [l.level, !!l.DidComplete]));
  const groups = new Map<string, BlueprintGroup>();
  const owned: string[] = [];
  for (const [t, d] of Object.entries(AD.buildings)) {
    if (!d.inGame) continue;
    if (has.has(t)) owned.push(d.name);
    for (const lv of d.blueprintLevels) {
      const g = groups.get(lv) ?? { biome: AD.biomes[lv] ?? lv, key: lv, completed: done.get(lv) ?? false, missing: [], owned: [] };
      (has.has(t) ? g.owned : g.missing).push(d.name);
      groups.set(lv, g);
    }
  }
  const order = Object.keys(AD.biomes);
  const list = [...groups.values()].sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
  list.forEach((g) => { g.missing.sort(); g.owned.sort(); });
  return { owned: owned.sort(), groups: list, missingTotal: list.reduce((n, g) => n + g.missing.length, 0) };
}
