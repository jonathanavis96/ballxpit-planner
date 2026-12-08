import type { Evaluation } from '../engine';
import type { Replay } from './replay';
import { townOf } from './format';

/** The hourly figures the counter above a replay rolls up, with the resource each one follows. */
export const TALLY_RATES: [metric: string, res: string, label: string][] = [
  ['wheat_h', 'kWheat', 'Wheat'], ['wood_h', 'kWood', 'Wood'], ['stone_h', 'kStone', 'Stone'], ['gold_h', 'kGold', 'Gold'],
];

function totalOf(rep: Replay, res: string): number {
  return res === 'kGold' ? rep.totals.gold : res === 'bp' ? rep.totals.bp : rep.totals.collected[res] ?? 0;
}

/** How far one replayed harvest has got, 0 to 1: the counter shows each hourly figure times this share, so the figure
 *  rolls up as the workers gather and stands at the engine's own number once the harvest is over. No figure is worked
 *  out here: the share only paces the engine's number.
 *  - `res` given: the share of that resource this harvest gathers by its end, from the engine's traced events
 *    (`got`: replayFrame's running totals);
 *  - no `res`: the share of everything it gathers (units, coins and build points together);
 *  - nothing to gather (a resource only idle harvesters bring in): the share of the harvest's time gone. */
export function tallyShare(rep: Replay, got: Record<string, number>, t: number, res?: string): number {
  if (t >= rep.duration) return 1;
  if (t <= 0) return 0;
  let have = 0, all = 0;
  if (res) {
    have = got[res] ?? 0;
    all = totalOf(rep, res);
  } else {
    for (const k of new Set([...Object.keys(rep.totals.collected), 'kGold', 'bp'])) {
      all += totalOf(rep, k);
      have += got[k] ?? 0;
    }
  }
  const share = all > 0 ? have / all : t / rep.duration;
  return Math.max(0, Math.min(1, share));
}

/** How the headline difference of the town value splits: the build points' part (`v_bp`, which only counts while the
 *  build sites are being built) and everything else. Null when the town value is not an economy value, or when neither
 *  side has build points worth a line (under 1 gold eq. an hour). */
export function gainSplit(ev: Pick<Evaluation, 'econ' | 'score' | 'save'>): { bp: number; rest: number; d: number } | null {
  if (!ev.econ) return null;
  const bp = (r: Evaluation['score']) => r.metrics.find((m) => m.key === 'v_bp')?.points ?? 0;
  const now = bp(ev.save), will = bp(ev.score);
  if (Math.max(now, will) < 1) return null;
  const d = townOf(ev.score) - townOf(ev.save);
  return { bp: will - now, rest: d - (will - now), d };
}
