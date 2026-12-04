// What a building does, in our own plain words, for the blueprint cards. The numbers that change with the level are not
// typed in: {bonus}, {time} ... are the game's own values at each level (gamedata.json levels[].params, "5 / 10 / 15"), {stat} a stat's name, and the
// houses' numbers are lib/houses.ts's. A value the game's data does not state is left out, never guessed.
import { AD, bdef, STAT_NAME } from './appdata';
import { houseTiers } from './houses';

export type LevelParams = Record<string, string | null | undefined>;

const WORDS: Record<string, string> = {
  kCobbler: 'workers move {bonus} faster during harvests',
  kCrystalCavern: 'with a worker in it, every bounce has a {bonus} chance to mine 1 gem crystal, up to {limit} times a harvest',
  kCrystalMonolith: 'gives gem crystals when harvested; holds {capacity}, and regrows faster at each level',
  kDenseWheat: 'gives wheat when harvested; holds {capacity}, and regrows faster at each level',
  kGrandTree: 'gives wood when harvested; holds {capacity}, and regrows faster at each level',
  kGraniteSlab: 'gives stone when harvested; holds {capacity}, and regrows faster at each level',
  kGoldMine: 'with a worker in it, every bounce mines 1 gold to at most {bonus}, up to {limit} times a harvest',
  kGuildHall: "re-roll characters' harvest upgrades for resources",
  kIdleFarm: 'with a worker in it, gathers up to {num} wheat from each wheat field next to it every {time}',
  kIdleLumberyard: 'with a worker in it, gathers up to {num} wood from each forest next to it every {time}',
  kIdleStoneMine: 'with a worker in it, gathers up to {num} stone from each boulder next to it every {time}',
  kIdleLauncher: 'sends its worker out to harvest for {harvest_length} in the direction you set, every {time}',
  kIdleManagement: 'workers keep gathering while the game is closed, up to 24 hours, {bonus} slower than in the game',
  kMarket: 'trade gold for other resources; the rates improve at each level',
  kMasseuse: 'pay gold to harvest again at once; cheaper at each level',
  kWatchTower: 'adds {bonus} to the harvest clock',
  kAbbey: '{bonus} more XP',
  kAdventurersGuild: 'keep exploring a level without end after its boss',
  kAntiqueShop: 'choose a passive at the start of each battle; it starts at level {bonus}',
  kGemsmith: 'choose an extra ball at the start of each battle; it starts at level {bonus}',
  kMatchMaker: "take two characters into a run with both abilities; the second one's ball starts at level {bonus}",
  kBagMaker: '{bonus} more ball slot',
  kCarpenter: '{bonus} more passive slot',
  kBank: '{bonus} more gold found in battles',
  kCandleMaker: 'fusion reactors hold at least {bonus} free upgrades',
  kCasino: 'level-up re-rolls cost {bonus} less',
  kGamblersDen: '{bonus} free level-up re-rolls each battle',
  kEvolutionChamber: 'new balls start at level 2',
  kRelicCollector: 'new passives start at level 2',
  kExorcist: 'banish up to {bonus} upgrades when levelling up',
  kFissionChamber: 'fission gives up to {bonus} upgrades',
  kFurnace: 'fused balls go up to level {bonus}',
  kJeweler: 'your starter ball starts at level {bonus}',
  kMagnetFactory: 'picks things up {bonus} further away',
  kMeditationTent: '4 upgrades to choose from when levelling up',
  kNecromancer: 'once a battle, dying brings you back with {bonus} health and kills every enemy nearby',
  kWarRoom: 'send characters to complete levels on their own',
  kWishingWell: 'a {bonus} chance of an extra upgrade point when levelling up',
  kGraveyardIdol: 'more Status Effect Power for each character you have completed The Bone Yard with, and again for each Fast tier',
  kBattlefieldIdol: 'more AOE Power for each character you have completed The Snowy Shores with, and again for each Fast tier',
  kDesertIdol: 'more critical hit chance for each character you have completed The Liminal Desert with, and again for each Fast tier',
  kShroomIdol: 'more HP for each character you have completed The Fungal Forest with, and again for each Fast tier',
  kSavannaIdol: 'more Ball Speed for each character you have completed The Gory Grasslands with, and again for each Fast tier',
  kHellIdol: 'more Baby Ball Damage for each character you have completed The Smoldering Depths with, and again for each Fast tier',
  kHeavenIdol: 'more Passive Power for each character you have completed The Heavenly Gates with, and again for each Fast tier',
  kMoonIdol: 'more Base Damage for each character you have completed The Vast Void with, and again for each Fast tier',
  kSewersIdol: 'in Risen Ballbylon, more Status Effect Power for each character you have completed The Flooded Sewers with, and again for each Fast tier',
  kAlleysIdol: 'in Risen Ballbylon, more AOE Power for each character you have completed The Shadowed Alleys with, and again for each Fast tier',
  kCastleIdol: 'in Risen Ballbylon, more Baby Ball Damage for each character you have completed The Castle Ramparts with, and again for each Fast tier',
  kSpireIdol: 'in Risen Ballbylon, more Base Damage for each character you have completed The Outstretched Spire with, and again for each Fast tier',
};

/** One value for every level ("5 / 10 / 15"), once when they are all the same; null when the data lacks one. */
export function perLevel(vals: (string | number | null | undefined)[], unit = ''): string | null {
  if (!vals.length || vals.some((v) => v == null || v === '' || v === '?')) return null;
  const s = vals.map(String);
  const bare = s.map((v) => v.replace(/%$/, ''));
  const u = s.every((v) => v.endsWith('%')) ? '%' : unit;
  const joined = new Set(bare).size === 1 ? bare[0]! : bare.join(' / ');
  return u === '%' ? `${joined}%` : u ? `${joined} ${u}` : joined;
}

const UNIT: Record<string, string> = { min: 'minutes', s: 'seconds' };

export interface Does {
  /** what it does, a sentence; null: the game's data does not say */
  text: string | null;
  /** what the numbers' steps are ("at level 1 / 2 / 3", a house's character levels), or null */
  steps: string | null;
  /** values the data has for something it does not describe */
  values: string | null;
}

/** What `type` does, from its levels' params in the game data (null while that loads). */
export function buildingDoes(type: string, levels: LevelParams[] | null, units: Record<string, string> = {}): Does {
  const d = bdef(type);
  const none: Does = { text: null, steps: null, values: null };
  if (!d) return none;
  const house = d.housesChar ? houseTiers(type) : null;
  if (house) return { text: house, steps: `its character at level ${AD.houseAbilityLvls.map((l) => l + 1).join(' / ')}`, values: null };
  const n = Math.max(1, d.maxLevel);
  const steps = n > 1 ? `level ${Array.from({ length: n }, (_, i) => i + 1).join(' / ')}` : null;
  if (d.statBonus) {
    const all = d.cards.slice(0, n).map((c) => /Stat bonus: \+(\d+)/.exec(c[0] ?? '')?.[1]);
    // the data states the first levels of the tall statues only: those, and which they are
    const end = all.findIndex((x) => x == null);
    const known = end < 0 ? all : all.slice(0, end);
    const v = perLevel(known);
    return v ? { text: `+${v} ${STAT_NAME[d.statBonus] ?? d.statBonus} for everyone`, steps: known.length < n ? `levels 1 to ${known.length} of ${n}` : steps, values: null } : none;
  }
  if (d.statScaling) {
    return { text: `raises ${STAT_NAME[d.statScaling] ?? d.statScaling} scaling; the game's data does not say by how much`, steps: null, values: null };
  }
  const word = WORDS[type];
  const lv = levels?.slice(0, n) ?? null;
  if (!word) {
    const v = lv ? perLevel(lv.map((p) => p.bonus)) : null;
    return { text: null, steps: v && n > 1 ? steps : null, values: v };
  }
  let missing = false, stepped = false;
  const text = word.replace(/\{(\w+)\}/g, (_, k: string) => {
    const v = k === 'capacity' ? perLevel(d.capacity.slice(0, n)) : lv ? perLevel(lv.map((p) => p[k]), UNIT[units[k] ?? ''] ?? units[k] ?? '') : null;
    if (v == null) { missing = true; return ''; }
    if (v.includes(' / ')) stepped = true;
    return v;
  });
  return missing ? none : { text, steps: stepped ? steps : null, values: null };
}
