// The Guild Hall's re-roll advice in a player's words (engine-rs buynext/reroll.rs scores it; notes/reroll.md has the
// game's rules: 100 gold x (upgrade levels + earlier re-rolls) a try, every upgrade picked again, 2 offered a pick).
import type { RerollRow, Town } from '../engine/types';
import { AD, bdef } from './appdata';
import { num } from './format';

export const GUILD_HALL = 'kGuildHall';

/** "Wheat Harvester ×2, Sprinter" */
export function upgradeList(m: Record<string, number>): string {
  return Object.entries(m).map(([k, n]) => `${AD.harvestUpgrades[k]?.name ?? k}${n > 1 ? ` ×${n}` : ''}`).join(', ');
}

/** "+3.4 %" */
export const pctText = (p: number) => `+${p >= 10 ? Math.round(p) : p.toFixed(1)} %`;

/** "200 g a try · about 3 tries, 900 g · pays back in 60 h" */
export function costLine(r: Pick<RerollRow, 'cost' | 'expRerolls' | 'expCost' | 'paybackH'>): string {
  const tries = Math.max(1, Math.round(r.expRerolls));
  if (!Number.isFinite(r.expRerolls)) return `${num(r.cost)} g a try`;
  return `${num(r.cost)} g a try · ${tries === 1 ? 'usually 1 try' : `about ${tries} tries, ${num(r.expCost)} g`} · pays back in ${Number.isFinite(r.paybackH) ? `${num(Math.max(1, r.paybackH))} h` : 'never'}`;
}

/** A Guild Hall stands in the town, built. */
export const hasGuildHall = (t: Town) => t.buildings.some((b) => b.type === GUILD_HALL && b.state === 'kNormal');

/** What unlocks re-rolls, when the town has no Guild Hall. */
export function unlockLine(t: Town): string {
  const b = bdef(GUILD_HALL);
  const name = b?.name ?? 'Guild Hall';
  if (t.buildings.some((x) => x.type === GUILD_HALL)) return `Finish the ${name} to re-roll harvest upgrades.`;
  if (t.blueprints.some((x) => x.type === GUILD_HALL && x.has)) return `Build a ${name} to re-roll harvest upgrades.`;
  const lv = (b?.blueprintLevels ?? []).map((l) => AD.biomes[l] ?? l).join(' or ');
  return `A ${name} re-rolls harvest upgrades${lv ? ` (blueprint: ${lv})` : ''}.`;
}

/** The Guild Hall line when no re-roll is worth it: the best small gain, or that the upgrades are already the best. */
export function noRerollLine(small: Pick<RerollRow, 'name' | 'best' | 'gainPct'> | null): string {
  if (!small) return 'Guild Hall: every character\'s harvest upgrades are already the best.';
  return `Guild Hall: no re-roll gains 1 % (best: ${small.name} to ${upgradeList(small.best)}, ${pctText(small.gainPct)}).`;
}
