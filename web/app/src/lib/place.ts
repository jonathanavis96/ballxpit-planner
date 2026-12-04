// Where things are, in a player's words: "the plot left of the Farm (2nd row from the top)", "the Boulder below the
// Spa", never a grid coordinate (4 Dec: "Buy land (3,2)" means nothing to a player). And what a Buy next row
// points at on the town, for the map that lights it up.
import type { BuildingView, BuyRow, Cell, MapInfo, Rot } from '../engine/types';
import { cellsAt } from './scene';

/** A land plot's size in tiles (engine-rs chunk_cells). */
export const PLOT_W = 8, PLOT_H = 6;

interface Box { x0: number; x1: number; y0: number; y1: number }

function boxOf(cells: readonly Cell[]): Box {
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const [x, y] of cells) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y); }
  return { x0, x1, y0, y1 };
}

const plotBox = (cx: number, cy: number): Box => ({ x0: cx * PLOT_W, x1: cx * PLOT_W + PLOT_W - 1, y0: cy * PLOT_H, y1: cy * PLOT_H + PLOT_H - 1 });

/** Cells between two boxes (0: they overlap, 1: side by side). */
function gap(a: Box, b: Box): number {
  const dx = Math.max(0, b.x0 - a.x1, a.x0 - b.x1), dy = Math.max(0, b.y0 - a.y1, a.y0 - b.y1);
  return Math.max(dx, dy);
}

/** Where t is seen from ref, as the map shows it (y up): "left of", "above", "below and left of" (off a corner), or
 *  "on" (overlapping). */
function side(ref: Box, t: Box): string {
  const dx = t.x1 < ref.x0 ? t.x1 - ref.x0 : t.x0 > ref.x1 ? t.x0 - ref.x1 : 0;
  const dy = t.y1 < ref.y0 ? t.y1 - ref.y0 : t.y0 > ref.y1 ? t.y0 - ref.y1 : 0;
  if (dx === 0 && dy === 0) return 'on';
  const h = dx < 0 ? 'left of' : 'right of', v = dy > 0 ? 'above' : 'below';
  if (dx !== 0 && dy !== 0) return `${v} and ${h}`;
  return dx !== 0 ? h : v;
}

/** The buildings a place is named by: built (or being built), not a resource tile; one of a kind first. */
function landmarks(m: MapInfo, skip: ReadonlySet<number>): { b: BuildingView; box: Box; unique: boolean }[] {
  const real = m.buildings.filter((b) => !b.planned && b.role !== 'resource' && b.cells.length > 0);
  const n = new Map<string, number>();
  for (const b of real) n.set(b.type, (n.get(b.type) ?? 0) + 1);
  return real.filter((b) => !skip.has(b.id)).map((b) => ({ b, box: boxOf(b.cells), unique: n.get(b.type) === 1 }));
}

/** "left of the Farm": t by its nearest landmark (one of a kind when one is about as near), or '' without any. */
function nearWords(m: MapInfo, t: Box, skip: ReadonlySet<number> = new Set()): string {
  const ls = landmarks(m, skip);
  if (!ls.length) return '';
  const by = (xs: typeof ls) => xs.reduce((a, c) => (gap(c.box, t) < gap(a.box, t) ? c : a));
  const any = by(ls);
  const uniq = ls.filter((l) => l.unique);
  const u = uniq.length ? by(uniq) : null;
  const pick = u && gap(u.box, t) <= gap(any.box, t) + 3 ? u : any;
  const sd = side(pick.box, t);
  return sd === 'on' ? `on the ${pick.b.name}` : `${sd} the ${pick.b.name}`;
}

const ORD = ['', '1st', '2nd', '3rd'];
const ordinal = (n: number) => ORD[n] ?? `${n}th`;

/** "the plot left of the Farm (2nd row from the top)": a land plot by its neighbour and its row of plots. */
export function plotWords(m: MapInfo, cx: number, cy: number): string {
  const rows = [...new Set([...m.chunks.map((c) => c.cy), cy])].sort((a, b) => b - a); // the top row first (y up)
  const i = rows.indexOf(cy);
  const row = rows.length < 2 ? '' : i === 0 ? 'top row' : i === rows.length - 1 ? 'bottom row' : `${ordinal(i + 1)} row from the top`;
  const near = nearWords(m, plotBox(cx, cy));
  if (near) return `the plot ${near}${row ? ` (${row})` : ''}`;
  const cols = [...new Set([...m.chunks.map((c) => c.cx), cx])].sort((a, b) => a - b);
  return `the ${ordinal(cols.indexOf(cx) + 1)} plot from the left${row ? `, ${row}` : ''}`;
}

/** The land plot a cell is on, when it is not owned yet. */
function newPlotOf(m: MapInfo, x: number, y: number): boolean {
  const cx = Math.floor(x / PLOT_W), cy = Math.floor(y / PLOT_H);
  return m.chunks.some((c) => c.cx === cx && c.cy === cy && !c.owned);
}

/** A spot as a place: "the spot left of the Farm", "the new plot", or "the spot" when nothing names it. */
export function spotWords(m: MapInfo, x: number, y: number, skip: ReadonlySet<number> = new Set()): string {
  if (newPlotOf(m, x, y)) return 'the new plot';
  const near = nearWords(m, { x0: x, x1: x, y0: y, y1: y }, skip);
  if (near.startsWith('on the ')) return `${near.slice(3)}'s spot`;
  return near ? `the spot ${near}` : 'the spot';
}

/** A building by name and, when its name alone does not say which, its neighbour: "the Farm", "the Boulder left of the
 *  Spa". `name` is the text's own name for it (a building the map does not have). */
export function buildingWords(m: MapInfo, id: number, name?: string): string {
  const b = m.buildings.find((x) => x.id === id);
  if (!b) return name ? `the ${name}` : 'the building';
  const one = b.role !== 'resource' && m.buildings.filter((x) => x.type === b.type && !x.planned).length === 1;
  if (one || !b.cells.length) return `the ${b.name}`;
  const near = nearWords(m, boxOf(b.cells), new Set([b.id]));
  return near ? `the ${b.name} ${near}` : `the ${b.name}`;
}

/** A move as the player makes it: "2 tiles right and 1 down" (y up, as the map), "where it is" for none. */
export function shiftWords(dx: number, dy: number): string {
  const n = (k: number, w: string) => `${Math.abs(k)} tile${Math.abs(k) === 1 ? '' : 's'} ${w}`;
  const h = dx ? n(dx, dx < 0 ? 'left' : 'right') : '', v = dy ? (dx ? `${Math.abs(dy)} ${dy > 0 ? 'up' : 'down'}` : n(dy, dy > 0 ? 'up' : 'down')) : '';
  return h && v ? `${h} and ${v}` : h || v || 'where it is';
}

/** "the Granite Slab below the Spa 2 tiles down": a building moved from where it stands. */
export function moveWords(m: MapInfo, id: number, name: string | undefined, from: readonly number[], to: readonly number[]): string {
  return `${buildingWords(m, id, name)} ${shiftWords(to[0] - from[0], to[1] - from[1])}`;
}

/** Where cells t are seen from cells ref ("left of", "above", "on"), as the map shows it (y up). */
export function sideOf(ref: readonly Cell[], t: readonly Cell[]): string {
  return side(boxOf(ref), boxOf(t));
}

/** "left of the Farm": cells by their nearest landmark (skip: buildings not to name them by), or ''. */
export function nearCells(m: MapInfo, cells: readonly Cell[], skip: ReadonlySet<number> = new Set()): string {
  return cells.length ? nearWords(m, boxOf(cells), skip) : '';
}

/** Cells between two sets of cells (0: they overlap, 1: side by side). */
export function cellGap(a: readonly Cell[], b: readonly Cell[]): number {
  return gap(boxOf(a), boxOf(b));
}

/** Building names, longest first (a text's name before "#id"). */
function namesOf(m: MapInfo): string[] {
  const s = new Set<string>();
  for (const d of Object.values(m.defs)) if (d.name) s.add(d.name);
  for (const b of m.buildings) s.add(b.name);
  return [...s].sort((a, b) => b.length - a.length);
}

/** An engine row's text (its label, why, where) with every grid coordinate and #id put in words: "Buy land (3,2)" ->
 *  "Buy the plot left of the Farm (2nd row from the top)", "Boulder #111 at (22,23)" -> "the Boulder left of the Farm",
 *  "to (4,5)" -> "to the spot below the Spa". Text without coordinates is returned as it is. */
export function placeText(m: MapInfo | null | undefined, text: string | undefined | null): string {
  if (!text) return '';
  if (!m) return text;
  const names = namesOf(m);
  let s = text.replace(/\bland \((-?\d+), ?(-?\d+)\)/g, (_, cx: string, cy: string) => plotWords(m, Number(cx), Number(cy)));
  // "Boulder #111 at (22,23)": the name before "#id" (a known one) goes into the words, which carry their own "the"
  let out = '', last = 0;
  for (const mt of s.matchAll(/#(\d+)(?: at \((-?\d+), ?(-?\d+)\))?/g)) {
    const before = s.slice(last, mt.index);
    const n = names.find((x) => before.endsWith(`${x} `));
    const pre = (n ? before.slice(0, before.length - n.length - 1) : before).replace(/\bthe $/, '');
    out += pre + buildingWords(m, Number(mt[1]), n);
    last = mt.index! + mt[0].length;
  }
  s = out + s.slice(last);
  s = s.replace(/ (at|to|from) \((-?\d+), ?(-?\d+)\)/g, (_, w: string, x: string, y: string) => {
    const at = spotWords(m, Number(x), Number(y));
    if (w !== 'at') return ` ${w} ${at}`;
    if (at === 'the new plot') return ' on the new plot';
    if (at === 'the spot') return '';
    return at.startsWith('the spot ') ? ` ${at.slice('the spot '.length)}` : ` at ${at}`;
  });
  return s;
}

/** What a row points at on the town: the plot it buys, the buildings it upgrades or removes, the cells it builds on. */
export interface RowTargets { chunk: [number, number] | null; ids: number[]; cells: Cell[] }

export function rowTargets(m: MapInfo, r: Pick<BuyRow, 'chunk' | 'id' | 'ids' | 'dismantles' | 'place' | 'places' | 'type' | 'tile_type' | 'kind' | 'dismantled'>): RowTargets {
  const have = new Set(m.buildings.map((b) => b.id));
  const ids = [...new Set([...(r.id != null ? [r.id] : []), ...(r.ids ?? []), ...(r.dismantles ?? []), ...(r.dismantled ? [r.dismantled.id] : [])])]
    .filter((i) => have.has(i));
  const type = r.kind === 'bundle' ? r.tile_type ?? r.type : r.type ?? r.tile_type;
  const spots: number[][] = r.places?.length ? r.places.map((p) => [p[1], p[2], p[3]]) : r.place ? [r.place] : [];
  const cells: Cell[] = type
    ? spots.flatMap((p) => { const c = cellsAt(m, { type, cells: [] }, p[0], p[1], ((((p[2] ?? 0) % 4) + 4) % 4) as Rot); return c.length ? c : [[p[0], p[1]] as Cell]; })
    : [];
  return { chunk: r.chunk ?? null, ids, cells };
}
