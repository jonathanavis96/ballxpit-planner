// Numbered pins for the biggest gains on the proposal map (Optimise, Before / after). The map carries only a small
// numbered marker on each building; the words go in a key under the map, where they stay readable on a phone and
// never cover a building or another pin.
import type { BuildingView } from '../engine';
import type { Callout } from './scene';

export interface Pin {
  id: number;
  /** 1, 2, 3 ... the number on the map and in the key */
  n: number;
  /** marker centre, world tiles (y up) */
  x: number;
  y: number;
  text: string;
  tone: 'up' | 'down';
  /** the building's name and position, for the key ('Boulder at 17,6') */
  where: string;
  /** set when the pin had to leave its own building (crowded map): the building's centre, world tiles. The map draws a
   *  leader line from the pin to a dot there, so a pin never points at the building it happens to sit on. null while
   *  the pin sits on its own building. */
  leader: { x: number; y: number } | null;
}

/** Marker radius in tiles at the least: a phone draws a tile at about 15 px, so the map passes a bigger radius there
 *  (pinRadius) to keep the number readable. */
export const PIN_R = 0.3;
/** at least 10 px on screen */
export const pinRadius = (pxPerTile: number | null) => (pxPerTile && pxPerTile > 0 ? Math.max(PIN_R, 10 / pxPerTile) : PIN_R);

/** Screen pixels per tile the map is actually drawn at, from its SVG's box (getBoundingClientRect) and viewBox size in
 *  tiles. The SVG keeps its aspect ratio (xMidYMid meet), so when app.css caps its height on a short or landscape screen
 *  the map fits the height and the box's width alone overstates the scale: the smaller of the two ratios is the real
 *  one. null until the box is laid out. */
export const renderedPxPerTile = (box: { width: number; height: number }, vw: number, vh: number) => {
  const s = Math.min(box.width / vw, box.height / vh);
  return s > 0 && Number.isFinite(s) ? s : null;
};

/** The tile window the map shows (MapView's viewBox): x0 <= x <= x1, y0 <= y <= y1, world tiles. */
export interface PinBounds { x0: number; y0: number; x1: number; y1: number }

/** true when the point lies in one of the cells (each cell spans [cx, cx+1) x [cy, cy+1)) */
export const inCells = (cells: readonly (readonly [number, number])[], x: number, y: number) =>
  cells.some(([cx, cy]) => x >= cx && x < cx + 1 && y >= cy && y < cy + 1);

/** The middle of a building: the mean of its cell centres, or the nearest cell centre when that falls outside it. */
function centre(cells: readonly (readonly [number, number])[]): [number, number] {
  const mx = cells.reduce((s, c) => s + c[0] + 0.5, 0) / cells.length;
  const my = cells.reduce((s, c) => s + c[1] + 0.5, 0) / cells.length;
  if (inCells(cells, mx, my)) return [mx, my];
  let best: [number, number] = [cells[0][0] + 0.5, cells[0][1] + 0.5];
  for (const [cx, cy] of cells) {
    if (Math.hypot(cx + 0.5 - mx, cy + 0.5 - my) < Math.hypot(best[0] - mx, best[1] - my)) best = [cx + 0.5, cy + 0.5];
  }
  return best;
}

// where to look for room once the building is full: up first (the key reads top down), then the sides, then below
const DIRS: [number, number][] = [[0, 1], [1, 1], [-1, 1], [1, 0], [-1, 0], [1, -1], [-1, -1], [0, -1]].map(([dx, dy]) => {
  const l = Math.hypot(dx, dy);
  return [dx / l, dy / l];
});

/** Where each callout's pin goes: the top-left corner of its building's top-left cell (names sit in the middle, the
 *  level badge top right); when another pin is too close there, the same corner of the next cell (top row first), then
 *  anywhere else inside the building. Only when the building has no room left does the pin move off it, to the nearest
 *  clear spot, and then it carries a leader back to its building's centre. With `bounds` (the tile window the map
 *  shows) every pin's whole circle stays inside it: a spot whose circle would cross an edge is pulled in, and the
 *  search for room off a crowded building skips directions that leave the map (up first, unless the building is on
 *  the top row). */
export function placePins(callouts: Callout[], buildings: BuildingView[], r = PIN_R, bounds?: PinBounds): Pin[] {
  const byId = new Map(buildings.map((b) => [b.id, b]));
  const out: Pin[] = [];
  const gap = 2 * r + 0.12;
  const clear = (x: number, y: number) => out.every((p) => Math.hypot(p.x - x, p.y - y) >= gap);
  // a pin pushed off its building keeps clear of every pinned building's centre, where a leader's dot may go
  const targets = callouts.flatMap((c) => { const cs = byId.get(c.id)?.cells; return cs?.length ? [centre(cs)] : []; });
  const open = (x: number, y: number) => clear(x, y) && targets.every(([tx, ty]) => Math.hypot(tx - x, ty - y) >= r + 0.25);
  // keep the circle inside the map: pull a centre in from each edge (to the middle when the map is narrower than a pin)
  const pull = (v: number, lo: number, hi: number) => (hi - lo < 2 * r ? (lo + hi) / 2 : Math.min(Math.max(v, lo + r), hi - r));
  const clamp = ([x, y]: [number, number]): [number, number] =>
    bounds ? [pull(x, bounds.x0, bounds.x1), pull(y, bounds.y0, bounds.y1)] : [x, y];
  const EPS = 1e-9;
  const inside = (x: number, y: number) => !bounds
    || (x - r >= bounds.x0 - EPS && x + r <= bounds.x1 + EPS && y - r >= bounds.y0 - EPS && y + r <= bounds.y1 + EPS);
  callouts.forEach((c, i) => {
    const b = byId.get(c.id);
    const where = b ? `${b.name} at ${b.x},${b.y}` : '';
    const cells = b?.cells ?? [];
    const spots: [number, number][] = [];
    if (cells.length) {
      // cells top row first, left to right
      const sorted = [...cells].sort((p, q) => q[1] - p[1] || p[0] - q[0]);
      const inset = Math.min(r, 0.4);
      for (const [cx, cy] of sorted) spots.push([cx + 0.1 + inset, cy + 0.9 - inset]);
      // then elsewhere in the building, the circle kept off the cell's edges as far as it fits, so the pin still reads
      // as sitting on its own building rather than mostly on a neighbour
      const e = Math.min(r, 0.5);
      const steps = [...new Set([e, 0.5, 1 - e])];
      for (const [cx, cy] of sorted) for (const fy of [...steps].reverse()) for (const fx of steps) spots.push([cx + fx, cy + fy]);
    } else {
      spots.push([c.x, c.y]);
    }
    // a building on the map's edge keeps its pin as close to the corner as the edge allows
    const pulled = spots.map(clamp);
    let at = pulled.find(([x, y]) => clear(x, y));
    const onOwn = !!at && (!cells.length || inCells(cells, at[0], at[1]));
    // no room left on the building (a one-cell building between two pinned ones): the nearest clear spot around it,
    // with a leader back to the building so the pin cannot be read as belonging to whatever it now sits on
    if (!at) {
      // (a direction that would take the circle off the map is skipped, so a top-row building looks sideways first)
      const [x0, y0] = pulled[0];
      for (let k = 1; k <= 40 && !at; k++) {
        const d = (k * gap) / 2;
        at = DIRS.map(([dx, dy]): [number, number] => [x0 + dx * d, y0 + dy * d]).find(([x, y]) => inside(x, y) && open(x, y));
      }
      // nowhere clear on the map: the spot pulled in from where the search ended, still on the map
      at ??= clamp([x0, y0 + 21 * gap]);
    }
    let leader: Pin['leader'] = null;
    if (!onOwn && cells.length) {
      const [tx, ty] = centre(cells);
      leader = { x: tx, y: ty };
    }
    out.push({ id: c.id, n: i + 1, x: at[0], y: at[1], text: c.text, tone: c.tone ?? 'up', where, leader });
  });
  return out;
}
