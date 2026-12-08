// What the Map and the 3D view both draw: buildings (with an animation pose), and layers on top of them.
// Coordinates are tile units with y up; tile (x, y) spans [x, x + 1] x [y, y + 1].
import type { BuildingView, Cell, MapInfo, Rot } from '../engine';

/** An animation offset applied to a building drawn at its own cells: slide by (dx, dy), turn by angle degrees
 *  clockwise about its centre, lift (0..1: picked up off the ground), opacity. */
export interface Pose { dx: number; dy: number; angle: number; lift: number; opacity?: number }

export interface Ghost { id: number; cells: Cell[]; kind: 'future' | 'was' | 'parking' }
export interface Arrow { from: [number, number]; to: [number, number]; lift?: boolean; label?: string }
export interface Ball { x: number; y: number; c: string; r?: number; /** opacity (a worker leaving the field fades) */ a?: number }
export interface Trail { pts: [number, number][]; c: string }
export interface Callout { id: number; x: number; y: number; text: string; tone?: 'up' | 'down' }
export interface Pop { x: number; y: number; text: string; age: number; c?: string }
export interface AimLine { from: [number, number]; to: [number, number]; window?: [number, number]; angleDeg: number }
/** The aiming guide: where to stand, the aim (degrees from +x, anticlockwise, y up), where the preview line first
 *  touches a building, the window that still touches the same face, and words for both. The cursor target is placed
 *  by each view as far along the aim as it can show (a far cursor makes a hand error smaller). */
export interface AimGuide {
  stand: [number, number]; angleDeg: number; hit: [number, number] | null; hitId: number | null;
  window: [number, number] | null; target: string; standText: string;
  /** the stand in world units, as the game and the save count it */
  xWorld: number;
}

export interface Layers {
  poses?: Map<number, Pose>;
  ghosts?: Ghost[];
  arrow?: Arrow | null;
  /** building ids to light up (the current step, a hovered list row) */
  focus?: number[];
  balls?: Ball[];
  trails?: Trail[];
  /** resource tiles: share of their stock left (0 = empty, the workers fly through); scaffolds: share built */
  stock?: Map<number, number>;
  built?: Map<number, number>;
  pops?: Pop[];
  callouts?: Callout[];
  aim?: AimLine | null;
  guide?: AimGuide | null;
  /** the launch spot (tile units) */
  launchX?: number | null;
  /** the launch's own aim vector (world units, as the launch card reads it): the map's "launch, aim" label uses it
   *  rather than the drawn ray (8 Dec demo: the ray read 74.5 degrees where the plan's launch is 76.0) */
  launchAim?: [number, number] | null;
}

export const key = (x: number, y: number) => `${x},${y}`;

export function cellsAt(map: MapInfo, b: { type: string; cells: Cell[] }, x: number, y: number, rot: Rot): Cell[] {
  const fp = map.defs[b.type]?.fp[rot];
  return fp ? fp.cells.map(([cx, cy]) => [x + cx, y + cy] as Cell) : b.cells;
}

/** A building drawn at another position and turn. */
export function viewAt(map: MapInfo, b: BuildingView, x: number, y: number, rot: Rot): BuildingView {
  const fp = map.defs[b.type]?.fp[rot];
  return { ...b, x, y, rot, cells: cellsAt(map, b, x, y, rot), w: fp?.w ?? b.w, h: fp?.h ?? b.h };
}

/** Centre of a set of cells' bounding box. */
export function centre(cells: Cell[]): [number, number] {
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const [x, y] of cells) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
  return [(x0 + x1 + 1) / 2, (y0 + y1 + 1) / 2];
}

export function bbox(cells: Cell[]): [number, number, number, number] {
  let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
  for (const [x, y] of cells) { if (x < x0) x0 = x; if (x > x1) x1 = x; if (y < y0) y0 = y; if (y > y1) y1 = y; }
  return [x0, y0, x1 + 1, y1 + 1];
}

/** Outline of a set of cells as SVG path segments along edges not shared with another cell of the set. */
export function outline(cells: Cell[], X: (x: number) => number, Y: (y: number) => number): string {
  const set = new Set(cells.map(([x, y]) => key(x, y)));
  let d = '';
  for (const [x, y] of cells) {
    if (!set.has(key(x, y - 1))) d += `M${X(x)} ${Y(y)}H${X(x + 1)}`;
    if (!set.has(key(x, y + 1))) d += `M${X(x)} ${Y(y + 1)}H${X(x + 1)}`;
    if (!set.has(key(x - 1, y))) d += `M${X(x)} ${Y(y)}V${Y(y + 1)}`;
    if (!set.has(key(x + 1, y))) d += `M${X(x + 1)} ${Y(y)}V${Y(y + 1)}`;
  }
  return d;
}

/** One filled path for a set of cells (union of unit squares). */
export function fillPath(cells: Cell[], X: (x: number) => number, Y: (y: number) => number): string {
  return cells.map(([x, y]) => `M${X(x)} ${Y(y + 1)}h1v1h-1z`).join('');
}

/** Largest solid rectangle of a building's cells (irregular footprints): where its icon and name go. */
export function labelBox(cells: Cell[]): { cx: number; cy: number; w: number; h: number } {
  const set = new Set(cells.map(([x, y]) => key(x, y)));
  const [x0, y0, x1e, y1e] = bbox(cells);
  const x1 = x1e - 1, y1 = y1e - 1;
  let best = { cx: (x0 + x1 + 1) / 2, cy: (y0 + y1 + 1) / 2, w: 1, h: 1, score: -1 };
  for (let ax = x0; ax <= x1; ax++) for (let ay = y0; ay <= y1; ay++) {
    for (let bx = ax; bx <= x1; bx++) for (let by = ay; by <= y1; by++) {
      let solid = true;
      for (let x = ax; x <= bx && solid; x++) for (let y = ay; y <= by; y++) if (!set.has(key(x, y))) { solid = false; break; }
      if (!solid) continue;
      const w = bx - ax + 1, h = by - ay + 1;
      const score = w * h * 10 + w;
      if (score > best.score) best = { cx: (ax + bx + 1) / 2, cy: (ay + by + 1) / 2, w, h, score };
    }
  }
  return best;
}

/** The tile window the town needs: every owned tile plus a margin (or the whole grid). */
export function viewBox(map: MapInfo, whole = false) {
  const [W, H] = map.grid;
  if (whole) return { x0: 0, y0: 0, x1: W, y1: H };
  const xs = map.tiles.map((t) => t[0]), ys = map.tiles.map((t) => t[1]);
  return { x0: Math.max(0, Math.min(...xs) - 1), y0: 0, x1: Math.min(W, Math.max(...xs) + 2), y1: Math.min(H, Math.max(...ys) + 2) };
}

/** Role colour (CSS variable) of a building: resource tiles by what they hold. */
export function roleColour(b: BuildingView, resource: string | null | undefined): string {
  if (b.role === 'resource') {
    return resource === 'kWheat' ? 'var(--r-wheat)' : resource === 'kWood' ? 'var(--r-forest)' : resource === 'kGem' ? 'var(--r-gem)' : 'var(--r-stone)';
  }
  return ({ workstation: 'var(--r-work)', house: 'var(--r-house)', aura: 'var(--r-aura)', wall: 'var(--r-other)', scaffold: 'var(--r-other)' } as Record<string, string>)[b.role] ?? 'var(--r-other)';
}

/** The same colours as hex, for the 3D materials. */
export const ROLE_HEX: Record<string, number> = {
  kWheat: 0xcfa53d, kWood: 0x4f8d46, kStone: 0x8d887f, kGem: 0x4fb4c2,
  workstation: 0xbb7639, house: 0x7e62b0, aura: 0x3f9096, wall: 0x6f5442, scaffold: 0x6f5442,
};

/** Worker colours for trails and balls: distinct, readable on dirt, never the ember used for moves. */
export const WORKER_COLOURS = ['#ffe08a', '#8ec5ff', '#b6f09c', '#f5a8ff', '#ffc38a', '#9ff0e6', '#ffffff', '#d7c4ff', '#ffd1d1', '#c8ff8a'];

/** Where a ray from `from` at `angleDeg` leaves the box [x0, x1] x [y0, y1], pulled back by `inset`. */
export function farPoint(from: [number, number], angleDeg: number, box: { x0: number; x1: number; y0: number; y1: number }, inset = 0.45): [number, number] {
  const a = (angleDeg * Math.PI) / 180, dx = Math.cos(a), dy = Math.sin(a);
  let t = Infinity;
  if (dx > 1e-9) t = Math.min(t, (box.x1 - from[0]) / dx);
  if (dx < -1e-9) t = Math.min(t, (box.x0 - from[0]) / dx);
  if (dy > 1e-9) t = Math.min(t, (box.y1 - from[1]) / dy);
  if (dy < -1e-9) t = Math.min(t, (box.y0 - from[1]) / dy);
  if (!isFinite(t)) t = 5;
  t = Math.max(1, t - inset);
  return [from[0] + dx * t, from[1] + dy * t];
}

/** The level the game shows for a building (the save keeps it one lower). Resource tiles have growth stages
 *  instead (Building_Wheat_00 harvested .. _03 full): drawn full, as the planner counts them. */
export const FULL_STAGE = 3;
export const shownLevel = (b: BuildingView) => (b.role === 'resource' ? FULL_STAGE : Math.max(1, Math.min(5, (b.lvl ?? 0) + 1)));
