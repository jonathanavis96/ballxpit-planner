// Who works each Gold Mine in the score: a planned mine's worker comes from the search (tuned.staff), a built mine's
// from the save. The save writer moves buildings only, so the player assigns these workers in the game.
import type { PlannedBuilding, Town } from '../engine/types';
import { AD } from './appdata';

/**
 * A character the game lets the player send to work: unlocked and in the harvest order, or levelled, or played
 * (layout.available_char). The save marks kInfluencer (the False Messiah) unlocked at level 0, but the game never
 * offers it.
 */
export function selectableChar(town: Town | null, type: string): boolean {
  const c = town?.chars.find((x) => x.type === type);
  if (!c?.unlocked) return false;
  return (town!.char_worker_order ?? []).includes(type) || (c.lvl ?? 0) > 0 || (c.num_battles ?? 0) > 0;
}

export const charName = (town: Town | null, c: string) =>
  AD.characters[c]?.name ?? town?.chars.find((x) => x.type === c)?.name ?? c.replace(/^k/, '');

export interface MineStaff {
  id: number;
  planned: boolean;
  x: number; y: number;
  /** the character the score assumes works it, or null for none (or one the game does not offer) */
  char: string | null;
  name: string | null;
  /** the save already has this character working this mine */
  inSave: boolean;
  /** the score's worker is one the game does not offer (never named to the player) */
  unselectable: boolean;
}

/** Every Gold Mine, built (not a scaffold) or planned, with the worker the score assumes for it. */
export function goldMineStaff(town: Town | null, planned: PlannedBuilding[], staff: Record<number, string> | undefined): MineStaff[] {
  const rows: MineStaff[] = [];
  const add = (id: number, isPlanned: boolean, x: number, y: number, saveWorker: string | null) => {
    const assumed = staff?.[id] ?? (isPlanned ? null : saveWorker);
    const ok = !!assumed && selectableChar(town, assumed);
    rows.push({
      id, planned: isPlanned, x, y,
      char: ok ? assumed : null, name: ok ? charName(town, assumed!) : null,
      inSave: ok && !isPlanned && saveWorker === assumed, unselectable: !!assumed && !ok,
    });
  };
  for (const b of town?.buildings ?? []) {
    if (b.type === 'kGoldMine' && b.state !== 'kScaffold') add(b.id, false, b.x, b.y, b.worker_char);
  }
  for (const p of planned) if (p.type === 'kGoldMine') add(p.id, true, p.x, p.y, null);
  return rows;
}

/** One Gold Mine line: who the score assumes works it, and what the player does about it. */
export function mineLine(m: MineStaff): string {
  const what = m.planned ? `Planned Gold Mine at tile ${m.x}, ${m.y}` : `Gold Mine #${m.id}`;
  if (m.unselectable) return `${what}: the score assumes a worker the game does not offer, so its gold is not reachable. Assign any idle character to it in the game.`;
  if (!m.name) return `${what}: no worker, so the score counts no gold from it.`;
  if (m.inSave) return `${what}: ${m.name}, who already works it in your save.`;
  return `${what}: ${m.name}. Assign ${m.name} to it in the game; moving buildings does not.`;
}
