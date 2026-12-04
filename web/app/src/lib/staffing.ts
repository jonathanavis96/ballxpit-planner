// Who works where and the launch order, as the layout search chose them: what a search result carries, what the plan sent
// to the helper says (layout.py's keys), and the rows the page shows. The helper writes both into the save.
import type { PlannedBuilding, StaffingChange, StaffPlan, Town, WorldLaunch } from '../engine/types';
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
