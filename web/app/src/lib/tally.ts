import type { Replay } from './replay';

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
