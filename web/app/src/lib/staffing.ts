// Who works where and the launch order, as the layout search chose them: what a search result carries, what the plan sent
// to the helper says (layout.py's keys), and the rows the page shows. The helper writes both into the save.
import type { HutAim, PlannedBuilding, StaffingChange, StaffPlan, Town, WorldLaunch } from '../engine/types';
import { bdef } from './appdata';
import { charName } from './staff';

export const hasStaffing = (o: StaffPlan | null | undefined) => !!o?.staffing && Object.keys(o.staffing).length > 0;

/** The harvest upgrade a Gold Mine's worker mines more with (Gold Digger). */
const GOLD_DIGGER = 'kExtraGoldMined';

export interface StaffRow {
  id: number; type: string; name: string;
  /** as the game shows it (1 is the lowest); null for a building not in the save */
  level: number | null;
  from: string | null; to: string | null;
  fromName: string | null; toName: string | null;
  changed: boolean;
  /** `to` has Gold Digger and works a Gold Mine */
  goldDigger: boolean;
}

/** One row per building that has a worker in the plan or loses the one it has, changed ones first. A building the plan
 *  does not name keeps its worker. What changes is read from the save as it is now, so it is empty once written. */
export function staffRows(town: Town | null, plan: StaffPlan | null | undefined, planned: PlannedBuilding[] = []): StaffRow[] {
  if (!town || !hasStaffing(plan)) return [];
  const staffing = plan!.staffing!;
  const rows: StaffRow[] = [];
  const add = (id: number, type: string, name: string, level: number | null, from: string | null, to: string | null) => {
    if (!from && !to) return;
    const up = to ? town.chars.find((c) => c.type === to)?.harvest_upgrades?.[GOLD_DIGGER] : 0;
    rows.push({ id, type, name, level, from, to, fromName: from && charName(town, from), toName: to && charName(town, to),
      changed: from !== to, goldDigger: type === 'kGoldMine' && !!up });
  };
  for (const b of town.buildings) {
    const from = b.worker_char ?? null;
    const to = String(b.id) in staffing ? staffing[b.id] ?? null : from;
    add(b.id, b.type, bdef(b.type)?.name ?? b.name, (b.upgrade_lvl ?? 0) + 1, from, to);
  }
  for (const p of planned) {
    if (staffing[p.id] && !town.buildings.some((b) => b.id === p.id)) add(p.id, p.type, bdef(p.type)?.name ?? 'Planned building', null, null, staffing[p.id]);
  }
  return rows.sort((a, b) => Number(b.changed) - Number(a.changed) || a.name.localeCompare(b.name) || a.id - b.id);
}

/** The buildings of the save whose worker changes, in the plan's own form (layout.py staffing_changes). */
export function staffingChanges(town: Town | null, plan: StaffPlan | null | undefined): StaffingChange[] {
  if (!town) return plan?.staffingChanges ?? [];
  return staffRows(town, plan).filter((r) => r.changed).map(({ id, type, name, from, to }) => ({ id, type, name, from, to }));
}

/** What the plan sent to the helper says about the workers: nothing when the layout has no staffing. */
export function staffPlanKeys(town: Town | null, o: StaffPlan | null | undefined) {
  if (!hasStaffing(o)) return {};
  return { staffing: o!.staffing!, staffing_changes: staffingChanges(town, o), ...(o!.crew?.length ? { crew: o!.crew } : {}) };
}

/** Who launches, in order: the plan's crew, else the worker order without the characters that work a building. */
export function launchCrew(town: Town | null, plan: StaffPlan | null | undefined, launch?: Pick<WorldLaunch, 'order'> | null): string[] {
  if (plan?.crew?.length) return plan.crew;
  const busy = new Set(staffRows(town, plan).map((r) => r.to));
  return (launch?.order ?? []).filter((c) => !busy.has(c));
}

/** "8 buildings move", "2 buildings change worker", or both. */
export function changeWords(moves: number, workers: number): string {
  const out: string[] = [];
  if (moves || !workers) out.push(moves === 1 ? '1 building moves' : `${moves} buildings move`);
  if (workers) out.push(workers === 1 ? '1 building changes worker' : `${workers} buildings change worker`);
  return out.join(', ');
}

// ---- the Gatherer's Hut's direction (a search's `hutAim`: scored at it, and the helper writes it as LauncherAimDir) ----

export const hasHutAim = (o: Pick<StaffPlan, 'hutAim'> | null | undefined) => !!o?.hutAim && Object.keys(o.hutAim).length > 0;

/** What the plan sent to the helper says about the huts' directions ({id: degrees}): nothing when the layout has none. */
export function hutPlanKeys(o: Pick<StaffPlan, 'hutAim'> | null | undefined): { hut_aim?: HutAim } {
  return hasHutAim(o) ? { hut_aim: o!.hutAim! } : {};
}

/** A direction in the save is the same as the plan's within this many degrees (the writer keeps the save's own bytes within 1e-6). */
const SAME_DEG = 1e-4;

/** The direction the save holds for a building (degrees, from its LauncherAimDir vector), null when it holds none ((0, 0)). */
export function savedHutDir(town: Town | null, id: number): number | null {
  const a = town?.buildings.find((b) => b.id === id)?.launcher_aim as unknown;
  const v = Array.isArray(a) ? a : (a as { $items?: unknown } | null | undefined)?.$items;
  if (!Array.isArray(v) || v.length < 2 || typeof v[0] !== 'number' || typeof v[1] !== 'number') return null;
  return v[0] || v[1] ? (Math.atan2(v[1], v[0]) * 180) / Math.PI : null;
}

export interface HutRow { id: number; from: number | null; to: number; changed: boolean }

/** The huts whose direction the plan changes, read from the save as it is now when it is open (so none once written),
 *  else from the search's own choice (`hutChoice`). A hut not in the save yet is not written. */
export function hutChanges(town: Town | null, plan: Pick<StaffPlan, 'hutAim' | 'hutChoice'> | null | undefined): HutRow[] {
  if (!hasHutAim(plan)) return [];
  const rows: HutRow[] = [];
  for (const [k, to] of Object.entries(plan!.hutAim!)) {
    const id = Number(k);
    if (town && !town.buildings.some((b) => b.id === id)) continue;
    const from = town ? savedHutDir(town, id) : plan!.hutChoice?.find((c) => c.id === id)?.from ?? null;
    if (from === null || Math.abs(from - to) > SAME_DEG) rows.push({ id, from, to, changed: true });
  }
  return rows.sort((a, b) => a.id - b.id);
}

const deg1 = (d: number) => `${d.toFixed(1)}\u00b0`;

/** One plain line per hut whose direction changes (null: none does). */
export function hutLine(rows: HutRow[]): string | null {
  if (!rows.length) return null;
  const one = rows.map((r) => (r.from === null ? `to ${deg1(r.to)}` : `from ${deg1(r.from)} to ${deg1(r.to)}`));
  const lead = rows.length === 1 ? "Gatherer's Hut: its direction changes" : `${rows.length} Gatherer's Huts: their directions change`;
  return `${lead} ${rows.length === 1 ? one[0] : one.join(', ')} (the helper writes ${rows.length === 1 ? 'it' : 'them'})`;
}
