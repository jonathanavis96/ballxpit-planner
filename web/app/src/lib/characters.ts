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
/** One row of the ranked list: why this character is where it is, in a player's words. */
export interface Ranked extends Suggestion { rank: number; tier: 'aura' | 'house' | 'unlock' | 'unbuilt' | 'done' }

const xp = (n: number) => n.toLocaleString('en-GB');
/** "brings a harvest upgrade", "switches on the Villa ability", "brings a harvest upgrade and switches on ..." */
const verb = (what: string) => (what.startsWith('switches') ? what : `brings ${what}`);

/** Every character, best next unlock first: a house aura that helps other houses while it is off, then a house
 *  ability closest to switching on, then the nearest harvest upgrade or stronger ability, then characters whose house
 *  is not built yet (only their harvest upgrades count today), then those with nothing left to unlock.
 *  Within a group the one closest to its unlock (least XP) comes first. */
export function rankCharacters(rows: CharRow[], ev: Evaluation | null, town: Town): Ranked[] {
  const houseIds = new Map(town.buildings.map((b) => [b.type, b.id]));
  const auraReach = (type: string) => ev?.relations.ranges.find((r) => r.id === houseIds.get(type) && r.kind === 'aura')?.reach.length ?? 0;
  const builtHouse = (r: CharRow) => !!r.house && houseIds.has(r.house);
  const out: (Omit<Ranked, 'rank'> & { key: number })[] = rows.map((r) => {
    const n = r.next;
    if (!n) return { row: r, tier: 'done', key: 0, reason: 'Nothing left to unlock: more levels only raise stats.' };
    const left = `${xp(n.xpLeft)} XP to level ${n.shown}`;
    if (builtHouse(r) && !r.abilityOn) {
      // ranked by the XP to the ability itself; a harvest upgrade on the way is said too
      const at = AD.houseAbilityLvls[0];
      const toAbility = xpBetween(r.c, at);
      const aura = bdef(r.house!)?.aura === 'house';
      const what = aura
        ? `switches on the ${r.houseName}: +${bdef(r.house!)?.bonusAmt[0] ?? 20}% XP for the ${auraReach(r.house!)} ${auraReach(r.house!) === 1 ? 'house' : 'houses'} in its range, so every later level comes faster`
        : `switches on the ${r.houseName} ability`;
      const reason = n.storedLvl === at
        ? `${left} ${aura ? what : verb(n.what)}.`
        : `${left} ${verb(n.what)}, and ${xp(toAbility)} XP to level ${at + 1} ${what}.`;
      return { row: r, tier: aura ? 'aura' : 'house', key: toAbility, reason };
    }
    if (r.house && !builtHouse(r) && !r.abilityOn) {
      const up = n.what.includes('harvest upgrade');
      return up
        ? { row: r, tier: 'unlock', key: n.xpLeft, reason: `${left} brings a harvest upgrade. Build the ${r.houseName} to make its ability count too.` }
        : { row: r, tier: 'unbuilt', key: n.xpLeft, reason: `${left} ${verb(n.what)}, but only once the ${r.houseName} is built.` };
    }
    return { row: r, tier: 'unlock', key: n.xpLeft, reason: `${left} ${verb(n.what)}.` };
  });
  const order = { aura: 0, house: 1, unlock: 2, unbuilt: 3, done: 4 } as const;
  out.sort((a, b) => order[a.tier] - order[b.tier] || a.key - b.key || a.row.c.name.localeCompare(b.row.c.name));
  return out.map(({ key: _k, ...x }, i) => ({ ...x, rank: i + 1 }));
}

/** Whom to play next: the top of rankCharacters, or null when nobody has anything left to unlock. */
export function suggestNext(rows: CharRow[], ev: Evaluation | null, town: Town): Suggestion | null {
  const top = rankCharacters(rows, ev, town)[0];
  return top && top.tier !== 'done' ? { row: top.row, reason: top.reason } : null;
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
