// What one Buy next order step means in the game, as steps in the order they can be done: buy the land first (nothing
// can be built on it before), then remove what the purchase replaces (its tiles free the spot), then move the buildings
// it makes room with, then build or upgrade. And the step's own picture: the order's steps are scored on the town after
// the steps before them, so a step may place its building elsewhere than the ranked row of the same purchase.
import type { BuyDetail, BuyOrder, BuyRow, BuyStep, Cell, MapInfo, Rot } from '../engine/types';
import { bdef } from './appdata';
import { cellsAt } from './scene';
import { buildingWords, placeText, plotWords, spotWords } from './place';

export type BuyActionKind = 'land' | 'remove' | 'move' | 'build' | 'upgrade';
export interface BuyAction { kind: BuyActionKind; text: string }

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

/** A purchase's moves in words, in engine-rs's order (order.rs step_order: the purchase's removals gone and its land
 *  bought first, each move onto cells free at that moment, a blocker parked on a free spot and put down later; the
 *  order is replay-checked there). The page orders nothing itself. */
export function orderText(m: MapInfo, o: BuyOrder): BuyAction[] {
  const name = new Map(m.buildings.map((b) => [b.id, b.name]));
  // a spot in words, never by the building that moves (its own old place)
  const at = (x: number, y: number, id: number) => spotWords(m, x, y, new Set([id]));
  const parked = new Set<number>();
  return o.steps.map((st) => {
    const n = name.get(st.id) ?? `building #${st.id}`;
    const q = ((st.turns % 4) + 4) % 4;
    const tail = q ? `, ${turnWords(q)}` : '';
    if (st.parking) {
      parked.add(st.id);
      return { kind: 'move', text: `Move the ${n} from ${at(st.from[0], st.from[1], st.id)} to ${at(st.to[0], st.to[1], st.id)} for now${tail}` };
    }
    const put = parked.delete(st.id);
    return { kind: 'move', text: put ? `Put the ${n} down at ${at(st.to[0], st.to[1], st.id)}${tail}` : `Move the ${n} from ${at(st.from[0], st.from[1], st.id)} to ${at(st.to[0], st.to[1], st.id)}${tail}` };
  });
}

/** The step in the game, in order: land, removals, moves, then the purchase itself. */
export function buyActions(m: MapInfo, s: BuyStep, row: BuyRow | undefined, d: BuyDetail | undefined): BuyAction[] {
  const out: BuyAction[] = [];
  // a spot in words ("the spot left of the Farm", "the new plot"), never by the building that moves there
  const at = (x: number, y: number, id?: number) => spotWords(m, x, y, id != null ? new Set([id]) : undefined);
  const chunk = s.chunk ?? d?.chunk ?? null;
  if (chunk) out.push({ kind: 'land', text: `Buy ${plotWords(m, chunk[0], chunk[1])}, outlined in red` });
  const byId = new Map(m.buildings.map((b) => [b.id, b]));
  for (const r of d?.removed ?? []) {
    const b = byId.get(r.id);
    out.push({ kind: 'remove', text: `Remove ${buildingWords(m, r.id, b?.name ?? typeName(r.type))} (Dismantle)` });
  }
  const order = s.order ?? (s.step === 0 ? d?.order : null) ?? null; // an order step's own, else the ranked row's
  if (order?.steps.length) {
    if (!order.ok) out.push({ kind: 'move', text: 'No order was found where every move lands on free cells: before each move, check its spot is free' });
    out.push(...orderText(m, order));
  }
  else if (s.moves?.length) {
    for (const mv of s.moves) {
      const q = ((mv.to[2] - mv.from[2]) % 4 + 4) % 4;
      out.push({ kind: 'move', text: `Move the ${mv.name} from ${at(mv.from[0], mv.from[1], mv.id)} to ${at(mv.to[0], mv.to[1], mv.id)}${q ? `, ${turnWords(q)}` : ''}` });
    }
  } else {
    for (const mv of d?.moves ?? []) {
      const [fx, fy] = lowest(mv.from), [tx, ty] = lowest(mv.to);
      out.push({ kind: 'move', text: `Move the ${mv.name} from ${at(fx, fy, mv.id)} to ${at(tx, ty, mv.id)}` });
    }
  }
  const kind = row?.kind;
  const type = builtType(row, d);
  const own = spots(s);
  if (kind === 'upgrade' || kind === 'level' || (!type && !own.length)) {
    if (kind !== 'land') out.push({ kind: 'upgrade', text: placeText(m, s.label) });
  } else if (type) {
    const name = typeName(type);
    if (own.length > 1) out.push({ kind: 'build', text: `Build ${own.length} ${name}s at ${own.map((p) => at(p[0], p[1])).join(', ')}` });
    else if (own.length === 1) out.push({ kind: 'build', text: `Build the ${name} at ${at(own[0][0], own[0][1])}` });
    else {
      const a = d?.added ?? [];
      out.push({ kind: 'build', text: a.length ? `Build the ${name} at ${a.map((x) => at(...lowest(x.cells))).join(', ')}` : placeText(m, s.label) });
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
