// The Guild Hall's re-roll advice in a player's words (engine-rs buynext/reroll.rs scores it; notes/reroll.md has the
// game's rules: 100 gold x (upgrade levels + earlier re-rolls) a try, every upgrade picked again, 2 offered a pick).
import type { RerollRow, Town } from '../engine/types';
import { AD, bdef } from './appdata';
import { num } from './format';
import { paceLabel, type RealPace } from './realPace';

export const GUILD_HALL = 'kGuildHall';

/** "Wheat Harvester ×2, Sprinter" */
export function upgradeList(m: Record<string, number>): string {
  return Object.entries(m).map(([k, n]) => `${AD.harvestUpgrades[k]?.name ?? k}${n > 1 ? ` ×${n}` : ''}`).join(', ');
}

/** "+3.4 %" */
export const pctText = (p: number) => `+${p >= 10 ? Math.round(p) : p.toFixed(1)} %`;

/** The pace paybacks are counted in: harvests a day. His real one when a source has a day of data (lib/realPace.ts:
 *  the helper's harvest log, else the browser's save marks with their wall clock), labelled "at your 23 harvests a day,
 *  last 7 days"; else the page's harvests an hour (per hour of play, from the save's play time) over 24 hours, as the
 *  auto-harvest keeps it, labelled "at 144 harvests a day". */
export interface Pace { perDay: number; label: string }
export function paceOf(harvestsPerHour: number | null | undefined, real: RealPace | null = null): Pace | null {
  if (!harvestsPerHour || !(harvestsPerHour > 0)) return null;
  if (real) return { perDay: real.perDay, label: paceLabel(real) };
  const perDay = harvestsPerHour * 24;
  return { perDay, label: `at ${num(Math.round(perDay))} harvests a day` };
}

/** A re-roll is advised only when its gold comes back within this many days at that pace. */
export const MAX_DAYS = 7;

type Pay = Pick<RerollRow, 'paybackH'>;
/** Days the gold takes to come back: the gain a harvest (gainH / harvests an hour) times harvests a day pays expCost. */
export const paybackDays = (r: Pay, harvestsPerHour: number, pace: Pace) => (r.paybackH * harvestsPerHour) / pace.perDay;
/** The gold comes back within MAX_DAYS (no pace: within MAX_DAYS x 24 h at the page's rate). */
export const paysBack = (r: Pay, harvestsPerHour: number | null | undefined, pace: Pace | null) =>
  pace && harvestsPerHour ? paybackDays(r, harvestsPerHour, pace) <= MAX_DAYS : r.paybackH <= MAX_DAYS * 24;
/** "about 3 days", "under a day", "never" */
export function daysText(d: number): string {
  if (!Number.isFinite(d)) return 'never';
  if (d < 1) return 'under a day';
  const n = Math.round(d);
  return `about ${num(n)} day${n === 1 ? '' : 's'}`;
}
/** "pays back in about 3 days at 144 harvests a day" */
export function paysText(r: Pay, harvestsPerHour: number | null | undefined, pace: Pace | null): string {
  if (!pace || !harvestsPerHour) return `pays back in ${Number.isFinite(r.paybackH) ? `${num(Math.max(1, r.paybackH))} h` : 'never'}`;
  const d = paybackDays(r, harvestsPerHour, pace);
  return Number.isFinite(d) ? `pays back in ${daysText(d)} ${pace.label}` : 'never pays back';
}

/** "200 g a try · about 3 tries, 900 g · pays back in about 3 days at 144 harvests a day" */
export function costLine(r: Pick<RerollRow, 'cost' | 'expRerolls' | 'expCost' | 'paybackH'>, harvestsPerHour?: number | null, pace: Pace | null = null): string {
  const tries = Math.max(1, Math.round(r.expRerolls));
  if (!Number.isFinite(r.expRerolls)) return `${num(r.cost)} g a try`;
  return `${num(r.cost)} g a try · ${tries === 1 ? 'usually 1 try' : `about ${tries} tries, ${num(r.expCost)} g`} · ${paysText(r, harvestsPerHour, pace)}`;
}

type Rule = Pick<RerollRow, 'best' | 'need' | 'needExact' | 'outcomes' | 'minGainPct'> & { set?: Record<string, number>[] };

/** The stopping rule in words: "Re-roll to: Gold Digger ×3" (one outcome), "Re-roll until it is A or B" (two or three),
 *  "Re-roll until it has Gold Digger" (every outcome holding it), "Re-roll until it has at least Gold Digger ×2", else
 *  "Re-roll until it gains at least +1.2 %". */
export function ruleLine(r: Rule): string {
  const need = Object.keys(r.need).length ? upgradeList(r.need) : '';
  if (r.outcomes === 1) return `Re-roll to: ${upgradeList(r.best)}`;
  if (need && r.needExact) {
    const levels = Object.values(r.need).reduce((a, b) => a + b, 0);
    return `Re-roll until it has ${levels > 1 && Object.keys(r.need).length === 1 ? 'at least ' : ''}${need}`;
  }
  if (r.set?.length && r.set.length === r.outcomes) {
    const each = r.set.map((o) => upgradeList(o).split(', ').join(' + '));
    return `Re-roll until it is ${each.length > 1 ? `${each.slice(0, -1).join(', ')} or ${each[each.length - 1]}` : each[0]}`;
  }
  return `Re-roll until it gains at least ${pctText(r.minGainPct)}${need ? ` (always with ${need})` : ''}`;
}

/** The gain beside the rule: the outcome's, or for a rule several outcomes reach, its average. */
export const ruleGain = (r: Pick<RerollRow, 'outcomes' | 'gainPct'>) => `${pctText(r.gainPct)}${r.outcomes > 1 ? ' on average' : ''}`;

/** The biggest gain is worth its own line only when it shows bigger than the advice. */
export const topShown = (r: Pick<RerollRow, 'gainPct'>, top: Pick<RerollRow, 'gainPct'> | null | undefined) =>
  !!top && pctText(top.gainPct) !== pctText(r.gainPct);

/** "Each pick, take: Gold Digger, else Wheat Harvester, else Sprinter" (the first of the two offered in this order). */
export function guideLine(guide: string[]): string {
  if (!guide.length) return '';
  const names = guide.map((k) => AD.harvestUpgrades[k]?.name ?? k);
  return `Each pick, take: ${names.join(', else ')}${names.length > 1 ? '' : ' when offered'}; otherwise either.`;
}

/** "Re-roll: not worth the gold (best pays back in about 22 days at 144 harvests a day)." */
export const notWorthLine = (r: Pay, harvestsPerHour: number | null | undefined, pace: Pace | null) =>
  `Re-roll: not worth the gold (best ${paysText(r, harvestsPerHour, pace)}).`;

/** The biggest gain, when it is another rule: its cost, or that it is not worth the gold. */
export function topLine(t: Pick<RerollRow, 'best' | 'gainPct' | 'cost' | 'expRerolls' | 'expCost' | 'paybackH'>, harvestsPerHour: number | null | undefined, pace: Pace | null): string {
  const head = `Biggest gain: ${upgradeList(t.best)} ${pctText(t.gainPct)}`;
  return paysBack(t, harvestsPerHour, pace) ? `${head} · ${costLine(t, harvestsPerHour, pace)}` : `${head}, not worth the gold (${paysText(t, harvestsPerHour, pace)}).`;
}

/** The card names at most this many of a guide's types (engine-rs reroll.rs SHOWN_MAX). */
export const SHOWN_MAX = 3;

/** "take Stone Master", "take Stone Master, else Sprinter", "take A, else B, else C": the guide's first types that carry
 *  the value, in its priority order (of two offered, the earlier one; Codex, PR #300: "or" lost that), `shown` of them
 *  (the engine's count; at most SHOWN_MAX); "take anything" when no pick matters. `enough` false: those three are not
 *  enough (the rest picked badly loses over 5 %), so the order goes on: "take A, else B, else C, …" (the hover has it). */
export function takeLine(guide: string[], shown?: number, enough = true): string {
  const names = guide.slice(0, Math.min(shown ?? SHOWN_MAX, SHOWN_MAX)).map((k) => AD.harvestUpgrades[k]?.name ?? k);
  if (!names.length) return 'take anything';
  return `take ${names.join(', else ')}${!enough && guide.length > names.length ? ', …' : ''}`;
}

/** The card's first line after the gain: "about 1 try · 200 g", "about 3 tries · 900 g". */
export function triesLine(r: Pick<RerollRow, 'cost' | 'expRerolls' | 'expCost'>): string {
  if (!Number.isFinite(r.expRerolls)) return `${num(r.cost)} g a try`;
  const tries = Math.max(1, Math.round(r.expRerolls));
  return `about ${tries} ${tries === 1 ? 'try' : 'tries'} · ${num(Math.round(r.expCost))} g`;
}

/** The card's second line: "pays back in under a day", "pays back in about 3 days" (the pace is in the hover). */
export function paysShort(r: Pay, harvestsPerHour: number | null | undefined, pace: Pace | null): string {
  if (!pace || !harvestsPerHour) return `pays back in ${Number.isFinite(r.paybackH) ? `${num(Math.max(1, Math.round(r.paybackH)))} h of play` : 'never'}`;
  const d = paybackDays(r, harvestsPerHour, pace);
  return Number.isFinite(d) ? `pays back in ${daysText(d)}` : 'never pays back';
}

/** Everything the card leaves out, for its hover: the rule in full, the average gain an hour, the chance, the whole pick
 *  guide, the pace the days are counted at, and the biggest gain when it is another rule. */
export function rerollTitle(rr: RerollRow, harvestsPerHour: number | null | undefined, pace: Pace | null): string {
  const lines = paysBack(rr, harvestsPerHour, pace)
    ? [rr.shownEnough === false && rr.guide.length ? guideLine(rr.guide) : '',
       `${ruleLine(rr)} ${ruleGain(rr)}, +${num(Math.round(rr.gainH))}/h`,
       `Chance one re-roll reaches it: ${Math.round(rr.chance * 100)} % (${rr.tried} outcomes scored).`,
       rr.guide.length && rr.shownEnough !== false ? guideLine(rr.guide) : '',
       costLine(rr, harvestsPerHour, pace) + '.']
    : [notWorthLine(rr, harvestsPerHour, pace)];
  if (rr.top && topShown(rr, rr.top)) lines.push(topLine({ ...rr.top, cost: rr.cost }, harvestsPerHour, pace));
  return lines.filter(Boolean).join('\n');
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
