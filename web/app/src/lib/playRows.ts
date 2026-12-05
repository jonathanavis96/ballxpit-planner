// Who to play next, as the Characters tab shows it: the engine's rows (engine-rs buynext/play.rs) split into the ones
// whose next unlock adds to the town (numbered, gain per XP first) and the ones whose next unlock adds nothing the score
// sees yet (nearest unlock first, each with the reason in a few words). A run gives the same XP to whoever plays it
// (GameOverUI.CalculateXPEarned: kills x the level's XP rate x (1 + UpgradeMgr.BonusCharXP)), except that a character
// whose house stands in the Veteran's Hut's range (The Embedded, in the Hut, too) earns the Hut's bonus on top
// (UpgradeMgr.CalculateStats), so gain per XP of play (the XP left / (1 + that bonus)) is the order.
import type { PlayRow } from '../engine';
import { num, num1 } from './format';

/** A gain under this many gold equivalents an hour reads as none (the engine's own cut is 0.1 % of the town). */
const NOTHING_H = 0.5;

/** The engine's rows in its order: ranked (numbered) first, then the rest. */
export function splitPlay(rows: PlayRow[]): { ranked: PlayRow[]; rest: PlayRow[] } {
  const byRank = [...rows].sort((a, b) => a.rank - b.rank);
  return { ranked: byRank.filter((r) => r.tier === 'value' && r.target), rest: byRank.filter((r) => !(r.tier === 'value' && r.target)) };
}

/** XP to the unlock and, for a ranked row, the gain per 1,000 XP: "1,646 XP away · +81/h per 1,000 XP"; with the
 *  Veteran's Hut's bonus: "1,646 XP away (+25 % XP: Veteran's Hut) · ...". */
export function xpLine(p: PlayRow): string | null {
  const u = p.target;
  if (!u) return null;
  const bonus = u.xpBonus ?? 0;
  const xp = `${num(u.xpLeft)} XP away${bonus > 0 ? ` (+${Math.round(bonus * 100)} % XP: Veteran's Hut)` : ''}`;
  return p.tier === 'value' ? `${xp} · +${num1(p.perKxp)}/h per 1,000 XP` : xp;
}

/** Why a row is not ranked, in a few words (null for a ranked row). */
export function whyNot(p: PlayRow): string | null {
  const u = p.target;
  if (!u) return null; // "Everything unlocked." says it
  if (p.tier === 'value') return null;
  if (u.gainH <= -NOTHING_H) return `It would lower your harvest (−${num1(-u.gainH)}/h).`;
  if (u.gainH >= NOTHING_H) return `+${num1(u.gainH)}/h: under 0.1 % of your town.`;
  if (u.upgrades && u.houseTier == null) {
    return p.harvests === false ? 'It does not go out on your harvest (not in your workers’ order), so a harvest upgrade does nothing yet.'
      : 'No upgrade it could pick lifts your harvest.';
  }
  if (!u.upgrades && u.houseTier != null) return 'Its house’s new strength adds nothing to the harvest.';
  return 'Adds nothing to your harvest yet.';
}

/** The gold its house would pay during runs, when that is part of the gain: "+97 gold/h from runs (its house pays
 *  during a run)" (null when there is none). Laboratory: a completed level; Sheriff's Office: N kills; Mausoleum: a death. */
export function runGoldLine(p: PlayRow): string | null {
  const g = p.target?.runGoldH ?? 0;
  if (g < NOTHING_H) return null;
  const per = p.target?.house === 'kLab' ? 'a completed level' : p.target?.house === 'kSheriffOffice' ? 'enemies killed' : p.target?.house === 'kMausoleum' ? 'a death' : 'runs';
  return `+${num1(g)} gold/h from runs (its house pays for ${per})`;
}
