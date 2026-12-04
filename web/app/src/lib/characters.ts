// Character levels and next unlocks, how to get the locked ones, and the blueprints, from the save and the game's data.
import type { SaveChar, Town } from '../engine/types';
import { AD, bdef } from './appdata';
import { houseDoes } from './houses';

export interface Milestone { storedLvl: number; shown: number; what: string }
export interface CharRow {
  c: SaveChar;
  shown: number;
  xpNeeded: number | null;
  house: string | null;
  houseName: string | null;
  next: Milestone | null;
}

export function characterRows(town: Town): CharRow[] {
  return town.chars.filter(playable).map((c) => {
    const d = AD.characters[c.type];
    const table = d?.xpToNext ?? [];
    const house = d?.house ?? null;
    const ms: Milestone[] = [];
    for (const l of d?.harvestUpgradeLvls ?? []) ms.push({ storedLvl: l, shown: l + 1, what: 'a harvest upgrade' });
    if (house) {
      AD.houseAbilityLvls.forEach((l, i) => ms.push({ storedLvl: l, shown: l + 1,
        what: i === 0 ? `the ${bdef(house)?.name ?? 'house'} starts working` : `a stronger ${bdef(house)?.name ?? 'house'}` }));
    }
    ms.sort((a, b) => a.storedLvl - b.storedLvl);
    const nextMs = ms.filter((m) => m.storedLvl > c.lvl);
    const first = nextMs[0];
    const next = first ? { ...first, what: nextMs.filter((m) => m.storedLvl === first.storedLvl).map((m) => m.what).join(' and ') } : null;
    return {
      c, shown: c.lvl + 1,
      xpNeeded: table[c.lvl] ?? null,
      house, houseName: house ? bdef(house)?.name ?? house : null,
      next,
    };
  });
}

/** Where a character who is not playable yet stands: the one thing to do next, in a player's words. */
export interface LockedChar { type: string; name: string; house: string | null; does: string | null; how: string; ready: boolean }

const COST_NAME: Record<string, string> = { kGold: 'gold', kWheat: 'wheat', kWood: 'wood', kStone: 'stone', kGem: 'gem crystals' };
export function costWords(cost: Record<string, number | undefined>): string {
  return Object.entries(COST_NAME).filter(([k]) => cost[k]).map(([k, n]) => `${cost[k]!.toLocaleString('en-GB')} ${n}`).join(', ') || 'free';
}

/** The False Messiah: unlocked in every save (MetaSaveData's constructor), but CharInfo.IncludeInGame shows the
 *  character only while TwitchMgr.IsAuthed, so a save cannot tell whether the player has it. */
const TWITCH_CHAR = 'kInfluencer';
/** Characters playable from the save: unlocked, part of the game, and (the one only Twitch shows) played before. */
export const playable = (c: SaveChar) => c.unlocked && AD.characters[c.type]?.inGame !== false
  && (c.type !== TWITCH_CHAR || c.lvl > 0 || c.cur_xp > 0 || !!c.num_battles);

/** How to get each character the player does not have. A character unlocks when its house is built
 *  (BaseGridMgr.OnHousingBuilt -> SaveMgr.UnlockChar); the house needs its blueprint from a level. */
export function lockedCharacters(town: Town): LockedChar[] {
  const have = new Set(town.chars.filter(playable).map((c) => c.type));
  const owned = new Set(town.blueprints.filter((b) => b.has).map((b) => b.type));
  const standing = new Set(town.buildings.map((b) => b.type));
  const out: LockedChar[] = [];
  for (const [type, c] of Object.entries(AD.characters)) {
    if (!c.inGame || have.has(type)) continue;
    const b = c.house ? bdef(c.house) : undefined;
    const base = { type, name: c.name, house: b?.name ?? null, does: houseDoes(c.house, AD.houseAbilityLvls[0]!) };
    if (type === TWITCH_CHAR) {
      out.push({ ...base, ready: false, how: 'Connect your Twitch account under Twitch in the game\'s settings. The game shows this character only while Twitch is connected.' });
    } else if (b && standing.has(c.house!)) {
      out.push({ ...base, ready: true, how: `The ${b.name} is in your town: finish building it.` });
    } else if (b && owned.has(c.house!)) {
      out.push({ ...base, ready: true, how: `You have the blueprint: build the ${b.name} (${costWords(b.buildCost)}).` });
    } else if (b) {
      const lv = b.blueprintLevels.map((l) => AD.biomes[l] ?? l).join(' or ');
      out.push({ ...base, ready: false, how: `${lv ? `Find the ${b.name} blueprint in ${lv}` : `Find the ${b.name} blueprint`}${c.dlc ? ' (Risen Ballbylon DLC)' : ''}, then build it (${costWords(b.buildCost)}).` });
    }
  }
  return out.sort((x, y) => Number(y.ready) - Number(x.ready));
}

/** One level's blueprints, as the game's level screen counts them (its trophy and its boss's house included). */
export interface Blueprint { type: string; name: string }
export interface BlueprintGroup { biome: string; key: string; missing: Blueprint[]; owned: Blueprint[] }

export function blueprints(town: Town) {
  const has = new Set(town.blueprints.filter((b) => b.has).map((b) => b.type));
  const groups = new Map<string, BlueprintGroup>();
  for (const [t, d] of Object.entries(AD.buildings)) {
    if (!d.inGame) continue;
    for (const lv of d.blueprintLevels) {
      const g = groups.get(lv) ?? { biome: AD.biomes[lv] ?? lv, key: lv, missing: [], owned: [] };
      (has.has(t) ? g.owned : g.missing).push({ type: t, name: d.name });
      groups.set(lv, g);
    }
  }
  const order = Object.keys(AD.biomes);
  const list = [...groups.values()].sort((a, b) => order.indexOf(a.key) - order.indexOf(b.key));
  const byName = (a: Blueprint, b: Blueprint) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0);
  list.forEach((g) => { g.missing.sort(byName); g.owned.sort(byName); });
  const found = list.reduce((n, g) => n + g.owned.length, 0);
  return { groups: list, found, total: found + list.reduce((n, g) => n + g.missing.length, 0) };
}
