// Typed access to src/data/appdata.json (built by scripts/build-appdata.py from the decoded game data).
import raw from '../data/appdata.json';
import type { Cost, Res } from '../engine/types';

export interface BDef {
  name: string; cat: string | null; inGame: boolean; size: [number, number] | null; buildCost: Cost;
  maxLevel: number; upgradeCost: Cost[]; upgradePts: number[]; scaffoldPts: number;
  workstation: Res | null; resource: Res | null; taskSecs: (number | null)[]; strength: (number | null)[];
  capacity: (number | null)[]; statBonus: string | null; statScaling: string | null; bonusAmt: number[];
  regrowRes: Res | null; aura: string | null; harvestKind: 'workstation' | 'house' | null;
  housesChar: string | null; blueprintLevels: string[]; starter: boolean; cards: string[][];
}
export interface CDef {
  name: string; inGame: boolean; dlc: number; house: string | null; flavor: string | null; gameplay: string | null;
  xpToNext: (number | null)[]; harvestUpgradeLvls: number[];
}
interface AppData {
  buildings: Record<string, BDef>;
  characters: Record<string, CDef>;
  harvestUpgrades: Record<string, { name: string; desc: string | null; inGame: boolean }>;
  biomes: Record<string, string>;
  marketValue: Record<Res, number>;
  houseAbilityLvls: number[];
}

export const AD = raw as unknown as AppData;
export const bdef = (t: string): BDef | undefined => AD.buildings[t];
export const RES: Res[] = ['kGold', 'kWheat', 'kWood', 'kStone'];
export const RES_NAME: Record<Res, string> = { kGold: 'gold', kWheat: 'wheat', kWood: 'wood', kStone: 'stone' };
export const STAT_NAME: Record<string, string> = {
  kStrength: 'Strength', kDexterity: 'Dexterity', kEndurance: 'Endurance', kSpeed: 'Speed',
  kIntelligence: 'Intelligence', kLeadership: 'Leadership',
};

/** House ability tier for a character's stored level: -1 off, 0 on (shown 4), 1 (shown 7), 2 (shown 9). */
export function abilityTier(storedLvl: number): number {
  let t = -1;
  AD.houseAbilityLvls.forEach((l, i) => { if (storedLvl >= l) t = i; });
  return t;
}
