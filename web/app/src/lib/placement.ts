// Where the town editor lets a building go: every cell on an owned tile and none on another building, planned ones
// included (core.evaluate's validation counts them too, and their cells are kept free for building them later).
import type { Cell, Rot, TypeDef } from '../engine/types';

const key = (x: number, y: number) => `${x},${y}`;

export function fitsAt(id: number, cells: Cell[], others: { id: number; cells: Cell[] }[], owned: Set<string>): boolean {
  const occ = new Set<string>();
  for (const o of others) if (o.id !== id) o.cells.forEach(([x, y]) => occ.add(key(x, y)));
  return cells.every(([x, y]) => owned.has(key(x, y)) && !occ.has(key(x, y)));
}

/** Where Turn / R puts a building: the next rotation on the same anchor, or null when the turned footprint is
 *  missing, leaves the owned land or lands on another building (planned ones included). */
export function turnedPos(
  b: { id: number; type: string; x: number; y: number; rot: Rot },
  defs: Record<string, TypeDef>, others: { id: number; cells: Cell[] }[], owned: Set<string>,
): { x: number; y: number; rot: Rot } | null {
  const rot = ((b.rot + 1) % 4) as Rot;
  const fp = defs[b.type]?.fp[rot];
  if (!fp) return null;
  const cells = fp.cells.map(([cx, cy]) => [b.x + cx, b.y + cy] as Cell);
  return fitsAt(b.id, cells, others, owned) ? { x: b.x, y: b.y, rot } : null;
}
