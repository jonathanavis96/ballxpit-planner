// What one Buy next order step means in the game, as steps in the order they can be done: buy the land first (nothing
// can be built on it before), then remove what the purchase replaces (its tiles free the spot), then move the buildings
// it makes room with, then build or upgrade. And the step's own picture: the order's steps are scored on the town after
// the steps before them, so a step may place its building elsewhere than the ranked row of the same purchase.
import type { BuyDetail, BuyRow, BuyStep, Cell, MapInfo, Rot } from '../engine/types';
import { bdef } from './appdata';
import { cellsAt } from './scene';

export type BuyActionKind = 'land' | 'remove' | 'move' | 'build' | 'upgrade';
export interface BuyAction { kind: BuyActionKind; text: string }

const at = (x: number, y: number) => `(${x},${y})`;
const typeName = (t: string) => bdef(t)?.name ?? t.replace(/^k/, '').replace(/([a-z])([A-Z])/g, '$1 $2');
const lowest = (cells: Cell[]): Cell => cells.reduce((a, c) => (c[1] < a[1] || (c[1] === a[1] && c[0] < a[0]) ? c : a), cells[0] ?? [0, 0]);
const turnWords = (n: number) => (n === 1 ? 'a quarter turn' : n === 2 ? 'a half turn' : 'three quarter turns');

function cellsOf(m: MapInfo, type: string, p: readonly number[]): Cell[] {
  const c = cellsAt(m, { type, cells: [] }, p[0], p[1], (((p[2] ?? 0) % 4 + 4) % 4) as Rot);
  return c.length ? c : [[p[0], p[1]]];
}

/** Where the step builds, as [x, y, rot]: its own spots (a bundle or a replacement has several, each [id, x, y, rot]),
 *  else its one spot. */
function spots(s: BuyStep): number[][] {
  if (s.places?.length) return s.places.map((p) => [p[1], p[2], p[3]]);
  return s.place ? [s.place] : [];
}

/** The type the step builds: the ranked row's, else a new building of the row's detail. */
function builtType(row: BuyRow | undefined, d: BuyDetail | undefined): string | null {
  return row?.type ?? row?.tile_type ?? d?.added[0]?.type ?? null;
}

/** The step's picture: its own land, moves and new buildings (the ranked row's detail for what the step does not say). */
export function stepDetail(m: MapInfo, s: BuyStep, row: BuyRow | undefined, d: BuyDetail | undefined): BuyDetail | null {
  if (!d) return null;
  const type = builtType(row, d);
  const own = spots(s);
  const added = type && own.length ? own.map((p, i) => ({ id: -1 - i, type, cells: cellsOf(m, type, p) })) : d.added;
  const moves = s.moves
    ? s.moves.map((mv) => ({ id: mv.id, type: mv.type, name: mv.name, from: cellsOf(m, mv.type, mv.from), to: cellsOf(m, mv.type, mv.to) }))
    : d.moves;
  return { ...d, chunk: s.chunk ?? d.chunk, added, moves };
}

type StepMove = NonNullable<BuyStep['moves']>[number];

/** The moves in an order the game can follow: each goes when its new cells are free (the removed buildings are gone by
 *  then); when none can (two buildings want each other's spot), one is lifted to a free spot for now and put down at
 *  its place once that is free. */
export function orderMoves(m: MapInfo, moves: StepMove[], removed: Set<number>): BuyAction[] {
  const key = (c: Cell) => `${c[0]},${c[1]}`;
  const occ = new Map<string, number>();
  const moving = new Map(moves.map((mv) => [mv.id, mv]));
  for (const b of m.buildings) if (!removed.has(b.id) && !moving.has(b.id)) for (const c of b.cells) occ.set(key(c), b.id);
  for (const mv of moves) for (const c of cellsOf(m, mv.type, mv.from)) occ.set(key(c), mv.id);
  const out: BuyAction[] = [];
  const lifted = new Set<number>();
  const pending = [...moves];
  const free = (mv: StepMove) => cellsOf(m, mv.type, mv.to).every((c) => { const o = occ.get(key(c)); return o === undefined || o === mv.id; });
  const clear = (id: number) => { for (const [k, v] of occ) if (v === id) occ.delete(k); };
  while (pending.length) {
    const i = pending.findIndex(free);
    if (i < 0) {
      // a cycle: lift one whose cells another move wants, once (each lift frees cells, so this ends)
      const wanted = new Set(pending.flatMap((q) => cellsOf(m, q.type, q.to).map(key)));
      const mv = pending.find((q) => !lifted.has(q.id) && [...occ].some(([k, v]) => v === q.id && wanted.has(k)));
      if (!mv) {
        // blocked by something that does not move (the picture's town may differ from the save): the engine's order as it is
        for (const q of pending) out.push({ kind: 'move', text: `Move the ${q.name} from ${at(q.from[0], q.from[1])} to ${at(q.to[0], q.to[1])}` });
        break;
      }
      clear(mv.id); lifted.add(mv.id);
      out.push({ kind: 'move', text: `Move the ${mv.name} at ${at(mv.from[0], mv.from[1])} to any free spot for now` });
      continue;
    }
    const [mv] = pending.splice(i, 1);
    clear(mv.id);
    for (const c of cellsOf(m, mv.type, mv.to)) occ.set(key(c), mv.id);
    const turns = ((mv.to[2] - mv.from[2]) % 4 + 4) % 4;
    const tail = turns ? `, ${turnWords(turns)}` : '';
    out.push({ kind: 'move', text: lifted.has(mv.id)
      ? `Put the ${mv.name} down at ${at(mv.to[0], mv.to[1])}${tail}`
      : `Move the ${mv.name} from ${at(mv.from[0], mv.from[1])} to ${at(mv.to[0], mv.to[1])}${tail}` });
  }
  return out;
}

/** The step in the game, in order: land, removals, moves, then the purchase itself. */
export function buyActions(m: MapInfo, s: BuyStep, row: BuyRow | undefined, d: BuyDetail | undefined): BuyAction[] {
  const out: BuyAction[] = [];
  const chunk = s.chunk ?? d?.chunk ?? null;
  if (chunk) out.push({ kind: 'land', text: `Buy the land plot ${at(chunk[0], chunk[1])}, outlined in red` });
  const byId = new Map(m.buildings.map((b) => [b.id, b]));
  for (const r of d?.removed ?? []) {
    const b = byId.get(r.id);
    const [x, y] = b ? [b.x, b.y] : lowest(r.cells);
    out.push({ kind: 'remove', text: `Remove the ${b?.name ?? typeName(r.type)} at ${at(x, y)} (Dismantle)` });
  }
  const moves = s.moves ?? null;
  if (moves) out.push(...orderMoves(m, moves, new Set((d?.removed ?? []).map((r) => r.id))));
  else {
    for (const mv of d?.moves ?? []) {
      const [fx, fy] = lowest(mv.from), [tx, ty] = lowest(mv.to);
      out.push({ kind: 'move', text: `Move the ${mv.name} from ${at(fx, fy)} to ${at(tx, ty)}` });
    }
  }
  const kind = row?.kind;
  const type = builtType(row, d);
  const own = spots(s);
  if (kind === 'upgrade' || kind === 'level' || (!type && !own.length)) {
    if (kind !== 'land') out.push({ kind: 'upgrade', text: s.label });
  } else if (type) {
    const name = typeName(type);
    if (own.length > 1) out.push({ kind: 'build', text: `Build ${own.length} ${name}s at ${own.map((p) => at(p[0], p[1])).join(', ')}` });
    else if (own.length === 1) out.push({ kind: 'build', text: `Build the ${name} at ${at(own[0][0], own[0][1])}` });
    else {
      const a = d?.added ?? [];
      out.push({ kind: 'build', text: a.length ? `Build the ${name} at ${a.map((x) => at(...lowest(x.cells))).join(', ')}` : s.label });
    }
  }
  return out;
}

/** A ranked row as an order step (its own land, spot, spots and moves), for its in-game steps. */
export function rowStep(r: BuyRow): BuyStep {
  return {
    step: 0, key: r.key, label: r.label ?? r.name, cost: r.cost, gain_h: r.gain_h ?? 0, payback_h: null, wait_h: 0, harvests: null, at_h: 0,
    why: r.why ?? '', stock_after: {}, value_after: 0, place: r.place ?? null, places: r.places ?? null, moves: r.moves ?? null,
    staff: r.staff ?? null, chunk: r.chunk ?? null, also: [],
  };
}
