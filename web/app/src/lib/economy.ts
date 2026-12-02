// Income from workstations and harvesting houses, from the game data and the town as it stands.
//
// Per resource tile: regrowth = 1 unit every taskSecs[tile level] (faster by a regrowth booster in range, e.g.
// Villa +25/35/45 %). Each staffed workstation (and each harvesting house whose character has its ability on)
// draws up to strength[level] from every tile in its range every taskSecs[level]. A tile yields
// min(total draw, regrowth). This reproduces notes/upgrade-plan.md: Farm L3 draws 4.5 wheat/min from 6 fields,
// the fields regrow 2/min, 2.5 with the Villa.

import type { Evaluation, Res, Town, UpgradeRow } from '../engine/types';
import { abilityTier, AD, bdef, RES } from './appdata';

export type PerHour = Record<Res, number>;
const zero = (): PerHour => ({ kGold: 0, kWheat: 0, kWood: 0, kStone: 0 });

interface Overrides { lvl?: Record<number, number> }

export function incomePerHour(town: Town, ev: Evaluation | null, o: Overrides = {}): { total: PerHour; by: Record<number, PerHour> } {
  const total = zero();
  const by: Record<number, PerHour> = {};
  if (!ev) return { total, by };
  const blds = new Map(town.buildings.map((b) => [b.id, b]));
  const lvlOf = (id: number) => o.lvl?.[id] ?? blds.get(id)?.upgrade_lvl ?? 0;
  const staffed = new Set(town.chars.filter((c) => c.unlocked && c.worker_building_id != null).map((c) => c.worker_building_id!));
  const charLvl = new Map(town.chars.filter((c) => c.unlocked).map((c) => [c.type, c.lvl]));

  // regrowth boost per tile id
  const boost = new Map<number, number>();
  // draw per tile id: list of [harvester id, units per hour]
  const draws = new Map<number, [number, number][]>();
  for (const r of ev.relations.ranges) {
    const b = blds.get(r.id);
    const d = b && bdef(b.type);
    if (!b || !d || b.state === 'kScaffold') continue;
    if (r.kind === 'regrow' && d.housesChar) {
      const tier = abilityTier(charLvl.get(d.housesChar) ?? -1);
      if (tier < 0) continue;
      for (const t of r.reach) boost.set(t, Math.max(boost.get(t) ?? 0, (d.bonusAmt[tier] ?? 0) / 100));
    }
    if (r.kind === 'harvest') {
      let secs: number | null, str: number | null;
      if (d.harvestKind === 'workstation') {
        if (!staffed.has(b.id)) continue;
        secs = d.taskSecs[lvlOf(b.id)] ?? null; str = d.strength[lvlOf(b.id)] ?? null;
      } else {
        const tier = d.housesChar ? abilityTier(charLvl.get(d.housesChar) ?? -1) : -1;
        if (tier < 0) continue;
        secs = d.taskSecs[tier] ?? null; str = d.strength[tier] ?? null;
      }
      if (!secs || !str) continue;
      for (const t of r.reach) {
        const tile = blds.get(t);
        if (!tile || bdef(tile.type)?.resource !== d.workstation) continue;
        (draws.get(t) ?? draws.set(t, []).get(t)!).push([b.id, (str * 3600) / secs]);
      }
    }
  }
  for (const [tid, list] of draws) {
    const tile = blds.get(tid)!;
    const d = bdef(tile.type)!;
    const res = d.resource!;
    const secs = d.taskSecs[lvlOf(tid)];
    const regrow = secs ? (3600 / secs) * (1 + (boost.get(tid) ?? 0)) : Infinity;
    const want = list.reduce((s, [, u]) => s + u, 0);
    const got = Math.min(want, regrow);
    total[res] += got;
    for (const [hid, u] of list) {
      (by[hid] ??= zero())[res] += (got * u) / want;
    }
  }
  return { total, by };
}

export const valueOf = (p: PerHour) => RES.reduce((s, r) => s + p[r] * AD.marketValue[r], 0);

export interface Rec {
  row: UpgradeRow;
  econ: PerHour;        // extra units per hour after the upgrade
  econValue: number;    // in market-value units per hour
  fight: number;        // stat points for every character
  scarceCost: number;
  hoursToAfford: number;
  runsToAfford: number;
  benefitText: string;
  score: number;
}

/** Cost weighted by scarcity: gold and stone count in full (stone at its top market price, 40 gold), wheat and
 *  wood count a tenth while the stock covers them. */
export function scarceCost(cost: UpgradeRow['cost'], have: Record<string, number>, values?: Record<string, number> | null) {
  return RES.reduce((s, r) => {
    const c = cost[r] ?? 0;
    if (!c) return s;
    if (values && values[r] != null) return s + c * values[r]; // the economy model's own value per unit
    const scarce = r === 'kGold' || r === 'kStone' || c > (have[r] ?? 0);
    return s + c * AD.marketValue[r] * (scarce ? 1 : 0.1);
  }, 0);
}

export function recommend(town: Town, ev: Evaluation | null, rows: UpgradeRow[], fightWeight: number,
                          goldPerRun: number, stonePerHarvest: number, values?: Record<string, number> | null): Rec[] {
  const base = incomePerHour(town, ev);
  const nChars = town.chars.filter((c) => c.unlocked).length;
  const recs: Rec[] = [];
  for (const row of rows) {
    if (row.state !== 'afford' && row.state !== 'short') continue;
    const d = bdef(row.type)!;
    const stored = row.level - 1;
    const after = incomePerHour(town, ev, { lvl: { [row.id]: stored + 1 } }).total;
    const econ = zero();
    for (const r of RES) econ[r] = after[r] - base.total[r];
    let fight = 0;
    if (d.statBonus) fight = (d.bonusAmt[stored + 1] ?? 0) - (d.bonusAmt[stored] ?? 0);
    else if (d.statScaling) fight = 1;
    const parts: string[] = [];
    for (const r of RES) if (econ[r] > 0.005) parts.push(`+${econ[r].toFixed(2).replace(/0$/, '')} ${r.slice(1).toLowerCase()}/h`);
    if (d.statBonus && fight) parts.push(`+${fight} ${d.statBonus.slice(1)} for all ${nChars} characters`);
    if (d.statScaling) parts.push(`better ${d.statScaling.slice(1)} scaling`);
    // time to afford
    let hours = 0, runs = 0;
    for (const r of RES) {
      const short = row.shortBy[r] ?? 0;
      if (!short) continue;
      if (r === 'kGold') runs = Math.max(runs, goldPerRun > 0 ? Math.ceil(short / goldPerRun) : Infinity);
      else if (base.total[r] > 0) hours = Math.max(hours, short / base.total[r]);
      else if (r === 'kStone' && stonePerHarvest > 0) runs = Math.max(runs, Math.ceil(short / stonePerHarvest));
      else hours = Infinity;
    }
    if (!parts.length && (d.harvestKind === 'workstation' || d.resource)) {
      const reached = ev?.relations.ranges.some((q) => q.kind === 'harvest' && (q.id === row.id || q.reach.includes(row.id)));
      parts.push(d.resource
        ? (reached ? `${row.nextEffect}; its workstation already takes all it can` : `${row.nextEffect}: more ${d.resource.slice(1).toLowerCase()} each harvest when workers bounce on it (no workstation reaches it)`)
        : 'No extra income now: the tiles in its range regrow slower than it harvests already');
    }
    recs.push({ row, econ, econValue: valueOf(econ), fight, scarceCost: scarceCost(row.cost, town.resources, values),
      hoursToAfford: hours, runsToAfford: runs,
      benefitText: parts.join(', ') || (row.nextEffect ? row.nextEffect : 'No measured effect on income or stats'), score: 0 });
  }
  const maxE = Math.max(1e-9, ...recs.map((r) => r.econValue));
  const maxF = Math.max(1e-9, ...recs.map((r) => r.fight));
  for (const r of recs) {
    const benefit = (1 - fightWeight) * (r.econValue / maxE) + fightWeight * (r.fight / maxF);
    r.score = benefit / Math.max(1, r.scarceCost);
  }
  return recs.sort((a, b) => b.score - a.score || a.scarceCost - b.scarceCost);
}
