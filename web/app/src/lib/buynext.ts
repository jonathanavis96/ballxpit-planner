// The request the Buy next panel sends to the engine (tools/buy_next.py in the worker), from the app's settings:
// harvests per hour (the Town sheet's, else the save's average), the aim mode, and the Upgrades sheet's "Gold per run"
// (null: the save's average, total gold ever / battles), which sets the gold income behind affordability and order.
import type { AimMode, BuyNextRequest } from '../engine/types';
import { num1 } from './format';

/** Harvests per hour: the Town sheet's setting, else the save's lifetime average (tools/layout.harvest_cadence's
 *  fallback; the Python tool also reads the save history, which the browser does not have). */
export function cadence(t: { num_harvests: unknown; stats: Record<string, unknown> }, set: number | null): [number, string] {
  if (set) return [set, 'set on the Town sheet'];
  const n = Number(t.num_harvests ?? 0);
  const h = Number(t.stats.PlayTime ?? 0) / 3600;
  if (n >= 3 && h > 0) return [n / h, `your average: ${n} harvests in ${num1(h)} h of play`];
  return [0.5, 'default (too few harvests to estimate)'];
}

export interface BuyNextSettings { aim: AimMode; harvestsPerHour: number | null; goldPerRun: number | null; fps?: number | null; frameJitter?: number | null;
  frameDouble?: number | null; frameTriple?: number | null }

export function buyNextRequest(t: { num_harvests: unknown; stats: Record<string, unknown> }, s: BuyNextSettings): BuyNextRequest {
  const [hph, src] = cadence(t, s.harvestsPerHour);
  return { aim: s.aim, harvestsPerHour: hph, harvestsPerHourSource: src, goldPerRun: s.goldPerRun, steps: 5, ...(s.fps ? { fps: s.fps } : {}),
    ...(s.frameJitter != null ? { frameJitter: s.frameJitter } : {}), ...(s.frameDouble != null ? { frameDouble: s.frameDouble } : {}),
    ...(s.frameTriple != null ? { frameTriple: s.frameTriple } : {}) };
}

/** Changes whenever a setting the result depends on changes (the panel runs the engine again). */
export const requestKey = (r: BuyNextRequest) => JSON.stringify(r);
