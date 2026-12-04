// What each character's house does, in our own plain words, with the numbers for its three ability tiers (its character
// at level 4, 7 and 9). The numbers are the game's (data/desc_params.json, data/native_values.json, notes/economy-model.md).
import { abilityTier, AD } from './appdata';

type Tiers = [number, number, number];
const WORDS: Record<string, [string, ...Tiers[]]> = {
  kSheriffOffice: ['1 bonus gold for every # enemies killed in a level', [10, 9, 8]],
  kHauntedHouse: ['speeds up the first # workers to hit it each harvest by #%', [2, 3, 4], [25, 30, 35]],
  kCozyHome: ['gathers # wood from each forest nearby every # minutes', [1, 2, 3], [9, 8, 7]],
  kVeteranHut: ['characters in nearby houses get #% more XP', [20, 25, 30]],
  kVilla: ['nearby wheat regrows #% faster', [25, 35, 45]],
  kSingleFamilyHome: ['gathers # wheat from each wheat field nearby every # minutes', [1, 2, 3], [6, 5, 4]],
  kMausoleum: ['# gold whenever a character dies in a level', [50, 75, 100]],
  kRockyHill: ['nearby boulders regrow #% faster', [25, 35, 45]],
  kMansion: ['1 gold a minute for each building within # tiles', [3.5, 4.5, 5.5]],
  kLab: ['# extra gold for completing a level', [100, 150, 200]],
  kBrickHouse: ['every hit adds # build points to all scaffolds nearby', [2, 3, 4]],
  kHovel: ['gathers # stone from each boulder nearby every # minutes', [1, 2, 3], [10, 9, 8]],
  kMonastery: ['every hit adds # s to the harvest clock, up to 100 times', [0.05, 0.06, 0.07]],
  kCaptainQuarters: ['stat buildings within # tiles give +1 more', [3, 5, 7]],
  kCampground: ['nearby forests regrow #% faster', [25, 35, 45]],
  kStoneDomain: ['+# Endurance for everyone', [1, 2, 3]],
  kHiddenTemple: ['+# Dexterity for everyone', [1, 2, 3]],
  kUnstableTower: ['+# Strength for everyone', [1, 2, 3]],
  kFalconryHut: ['+# Speed for everyone', [1, 2, 3]],
  kPartyHouse: ['+# Leadership for everyone', [1, 2, 3]],
  kLogCabin: ['+# Intelligence for everyone', [1, 2, 3]],
  kGuardHouse: ["crystal monoliths within # tiles can't be destroyed by a harvest", [2, 3, 4]],
  kUnwalledGarden: ['nearby crystal monoliths regrow #% faster', [25, 35, 45]],
  kDisheveledStudio: ['#% more gem crystals in Risen Ballbylon', [6, 8, 10]],
  kGlassHouse: ['# gem crystals when a nearby crystal monolith is destroyed', [10, 20, 30]],
  kChiseledDwelling: ['gathers # gem crystals from each crystal monolith nearby every # minutes', [1, 2, 3], [12, 11, 10]],
  kSoupKitchen: ['every hit has a #% chance to add a gem crystal to nearby monoliths, up to 100 times', [40, 50, 60]],
  kStaffsQuarters: ['one extra revive each battle, with #% health', [25, 50, 75]],
  kCopperCottage: ['every hit has a #% chance to set off nearby gold mines and crystal caverns', [6, 8, 10]],
};

/** What the house does with its character at this stored level; below level 4, what it will do from then. */
export function houseDoes(house: string | null, storedLvl: number): string | null {
  const w = house ? WORDS[house] : undefined;
  if (!w) return null;
  const tier = abilityTier(storedLvl);
  const tiers = w.slice(1) as Tiers[];
  let i = 0;
  const text = w[0].replace(/#/g, () => String(tiers[i++]![Math.max(0, tier)]));
  return tier < 0 ? `${text} (from level ${AD.houseAbilityLvls[0]! + 1})` : text;
}

/** What the house does, with its three tiers' numbers ("10 / 9 / 8": its character at level 4, 7 and 9). */
export function houseTiers(house: string): string | null {
  const w = WORDS[house];
  if (!w) return null;
  const tiers = w.slice(1) as Tiers[];
  let i = 0;
  return w[0].replace(/#/g, () => { const t = tiers[i++]!; return new Set(t).size === 1 ? String(t[0]) : t.join(' / '); });
}
