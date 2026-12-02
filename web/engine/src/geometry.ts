/**
 * Town geometry, ported from tools/layout.py: building roles (data-driven), footprints and rotations, the game's
 * range rule (BuildingUtl.IsInRange), owned tiles, validation, the launch ray (first_hit) and the harvest area
 * (playfield). Scoring is not here: it follows tools/layout.py once its economy model lands.
 *
 * Range rule (read from the IL2CPP disassembly, constants from GameAssembly.dll, cross-checked against the emulated
 * function: 58,500 cases, 0 mismatches): the source covers the square [sx-r, sx+r] x [sy-r, sy+r] around its world
 * centre, r = range in world units (3 tiles = 3.375). A target is in range when (comparisons inclusive):
 *   collider 0 (box):    its centre +- (w*0.5, h*0.5) WORLD units (rotated tile size, not x1.125) overlaps the square;
 *   collider 1 (shaped): any occupied footprint cell, centre +- 0.3125 world units, overlaps it;
 *   collider 2 (point):  its centre lies inside it.
 * Tile (x, y) has its centre at world (x*1.125, y*1.125); a building's centre is that of its rotated bounding box.
 */
import type { BuildingDef, GameData, Layout, Problem, Rot, Town } from "../types.js";
import { TILE } from "./decode.js";
import { footprintCells } from "./gamedata.js";
import { pyHypot, pyMod, pyRound, pyTuple } from "./py.js";

export const CELL_HALF = 0.3125; // shaped-collider cell half extent (float at 0x18288B0F4)
const NOUN_RES: Record<string, string> = { "wheat field": "kWheat", forest: "kWood", boulder: "kStone", "crystal monolith": "kGem" };

export interface Roles {
  cat: string | null;
  /** Resource tile: its resource (present only for resource tiles; may be null). */
  resource?: string | null;
  /** Harvests resource tiles of this resource in range: a workstation or a harvesting house. */
  harvest?: [string, "workstation" | "house"];
  /** Regrowth booster for this resource (present only for boosters; may be null). */
  regrow?: string | null;
  aura?: "house" | "stat" | "any" | "scaffold";
  /** Launch-lane house: workers bounce on it. */
  launch?: true;
  /** Stat building (a stat aura's target). */
  stat: boolean;
}

const ROLE_CACHE = new WeakMap<GameData, Map<string, Roles>>();

function def(gd: GameData, t: string): BuildingDef {
  const d = gd.buildings[t];
  if (!d) throw new Error(`unknown building type ${t}`);
  return d;
}

/** layout.roles(t): what a building does, read from its flags, native values and ability text. */
export function roles(gd: GameData, t: string): Roles {
  let cache = ROLE_CACHE.get(gd);
  if (!cache) ROLE_CACHE.set(gd, (cache = new Map()));
  const hit = cache.get(t);
  if (hit) return hit;
  const rec = def(gd, t);
  const flags = rec.flags ?? [];
  const txt = (rec.ability_text ?? "").toLowerCase();
  const r: Roles = { cat: rec.cat, stat: false };
  if (flags.includes("IsResource")) r.resource = rec.resource;
  const ws = rec.workstation;
  if (flags.includes("IsIdleHarvester") && ws) r.harvest = [ws, "workstation"];
  else if (rec.cat === "kHousing" && ws && /harvest [^\n]*from (adjacent|nearby)/.test(txt)) r.harvest = [ws, "house"];
  const m = /nearby (wheat field|forest|boulder|crystal monolith)s? regrow/.exec(txt);
  if (m) r.regrow = NOUN_RES[m[1]];
  if (flags.includes("IsFertilizer") && rec.fertilizer_tgt) r.regrow = gd.buildings[rec.fertilizer_tgt]?.resource ?? null;
  if (txt.includes("residents of nearby houses")) r.aura = "house";
  else if (txt.includes("nearby stat bonus buildings")) r.aura = "stat";
  else if (txt.includes("for each nearby building")) r.aura = "any";
  else if (txt.includes("nearby scaffolds")) r.aura = "scaffold";
  if (/workers that bounce on this building|harvest clock/.test(txt)) r.launch = true;
  r.stat = !!(rec.stat_bonus || rec.stat_scaling);
  cache.set(t, r);
  return r;
}

/** Wheat tiles do not bounce workers; everything else does. */
export function bounces(gd: GameData, t: string): boolean {
  return roles(gd, t).resource !== "kWheat";
}

export interface Footprint {
  cells: [number, number][];
  w: number;
  h: number;
}
const FP_CACHE = new WeakMap<GameData, Map<string, Footprint>>();

/** (local cells, w, h) after rotation; bottom-left origin. */
export function footprint(gd: GameData, t: string, rot: number): Footprint {
  let cache = FP_CACHE.get(gd);
  if (!cache) FP_CACHE.set(gd, (cache = new Map()));
  const r = pyMod(rot, 4);
  const k = `${t}|${r}`;
  let f = cache.get(k);
  if (!f) {
    const rec = def(gd, t);
    const [w0, h0] = rec.tile_size ?? [1, 1];
    const cells = footprintCells(rec.inner_grid, w0, h0, r);
    f = r % 2 ? { cells, w: h0, h: w0 } : { cells, w: w0, h: h0 };
    cache.set(k, f);
  }
  return f;
}

/** Where local cell cell0 (rotation-0 frame) ends up after rot clockwise steps. */
export function rotateLocal(gd: GameData, t: string, cell0: [number, number], rot: number): [number, number] {
  let [w, h] = def(gd, t).tile_size ?? [1, 1];
  let [x, y] = cell0;
  for (let k = 0; k < pyMod(rot, 4); k++) {
    [x, y] = [y, w - 1 - x];
    [w, h] = [h, w];
  }
  return [x, y];
}

/** Rotations giving distinct footprints, in order 0..3. */
export function distinctRots(gd: GameData, t: string): Rot[] {
  const seen = new Set<string>();
  const out: Rot[] = [];
  for (let r = 0; r < 4; r++) {
    const k = JSON.stringify(footprint(gd, t, r).cells);
    if (!seen.has(k)) {
      seen.add(k);
      out.push(r as Rot);
    }
  }
  return out;
}

/** A building on the town grid (layout.Bld). */
export interface Bld {
  id: number;
  type: string;
  x: number;
  y: number;
  rot: number;
  lvl: number;
  state: string;
  planned: boolean;
}

export function cellsOf(gd: GameData, b: Bld): [number, number][] {
  return footprint(gd, b.type, b.rot).cells.map(([a, c]) => [b.x + a, b.y + c]);
}

export function sizeOf(gd: GameData, b: Bld): [number, number] {
  const f = footprint(gd, b.type, b.rot);
  return [f.w, f.h];
}

export function centre(gd: GameData, b: Bld): [number, number] {
  const [w, h] = sizeOf(gd, b);
  return [(b.x + (w - 1) / 2) * TILE, (b.y + (h - 1) / 2) * TILE];
}

/** The building's range in world units at its level. */
export function rangeWorld(gd: GameData, b: Bld): number {
  let r = def(gd, b.type).range;
  if (Array.isArray(r)) r = r[Math.min(b.lvl, r.length - 1)];
  return r as number;
}

/** BuildingUtl.IsInRange(src centre, src range, tgt). */
export function inRange(gd: GameData, src: Bld, tgt: Bld, r?: number): boolean {
  const rr = r ?? rangeWorld(gd, src);
  const [sx, sy] = centre(gd, src);
  const x0 = sx - rr;
  const x1 = sx + rr;
  const y0 = sy - rr;
  const y1 = sy + rr;
  const ct = def(gd, tgt.type).collider;
  if (ct === 0) {
    const [tx, ty] = centre(gd, tgt);
    const [w, h] = sizeOf(gd, tgt);
    return x1 >= tx - w * 0.5 && tx + w * 0.5 >= x0 && y1 >= ty - h * 0.5 && ty + h * 0.5 >= y0;
  }
  if (ct === 1) {
    for (const [cx, cy] of cellsOf(gd, tgt)) {
      const wx = cx * TILE;
      const wy = cy * TILE;
      if (x1 >= wx - CELL_HALF && wx + CELL_HALF >= x0 && y1 >= wy - CELL_HALF && wy + CELL_HALF >= y0) return true;
    }
    return false;
  }
  const [tx, ty] = centre(gd, tgt);
  return Math.abs(tx - sx) <= rr && Math.abs(ty - sy) <= rr;
}

// ------------------------------------------------------------------ tiles

/** Numeric key of tile (x, y), valid for -1024 <= x, y < 3072. */
export const tkey = (x: number, y: number): number => (x + 1024) * 4096 + (y + 1024);
export const tx = (k: number): number => Math.floor(k / 4096) - 1024;
export const ty = (k: number): number => (k % 4096) - 1024;

/** Owned tiles: every tile of a purchased chunk, plus `extraChunks` (planned purchases). */
export function ownedTiles(town: Town, extraChunks: [number, number][] = []): Set<number> {
  const tiles = new Set<number>();
  const chunks: [number, number][] = town.chunks.filter((c) => c.purchased).map((c) => [c.cx, c.cy]);
  for (const [cx, cy] of [...chunks, ...extraChunks]) {
    for (let x = cx * 8; x < cx * 8 + 8; x++) for (let y = cy * 6; y < cy * 6 + 6; y++) tiles.add(tkey(x, y));
  }
  return tiles;
}

/** The save's buildings as Bld (layout.town_from_save); ids in scaffoldIds count as scaffolds. */
export function townFromSave(town: Town, scaffoldIds: Iterable<number> = []): Bld[] {
  const sc = new Set(scaffoldIds);
  return town.buildings.map((b) => ({
    id: b.id,
    type: String(b.type),
    x: b.x,
    y: b.y,
    rot: b.rotation,
    lvl: b.upgrade_lvl as number,
    state: sc.has(b.id) ? "kScaffold" : String(b.state),
    planned: false,
  }));
}

/** layoutOf(town): the save's own positions. */
export function layoutOf(town: Town): Layout {
  const out: Layout = {};
  for (const b of town.buildings) out[b.id] = { x: b.x, y: b.y, rot: pyMod(b.rotation, 4) as Rot };
  return out;
}

/** The town's buildings placed as `layout` says (buildings it does not list keep the save's position). */
export function applyLayout(town: Town, layout: Layout, scaffoldIds: Iterable<number> = []): Bld[] {
  return townFromSave(town, scaffoldIds).map((b) => {
    const p = layout[b.id];
    return p ? { ...b, x: p.x, y: p.y, rot: p.rot } : b;
  });
}

function nameOf(gd: GameData, t: string): string {
  return gd.buildings[t]?.name ?? t;
}

/** layout.validate: cells outside the owned tiles and overlapping cells, worded as layout.py words them. */
export function validateBlds(gd: GameData, layout: Bld[], tiles: Set<number>): Problem[] {
  const probs: Problem[] = [];
  const occ = new Map<number, Bld>();
  for (const b of layout) {
    for (const c of cellsOf(gd, b)) {
      const k = tkey(c[0], c[1]);
      if (!tiles.has(k)) {
        probs.push({ id: b.id, kind: "off-land", message: `${nameOf(gd, b.type)} #${b.id} cell ${pyTuple(c)} outside owned tiles` });
      }
      const o = occ.get(k);
      if (o) {
        probs.push({ id: b.id, kind: "overlap",
          message: `${nameOf(gd, b.type)} #${b.id} overlaps ${nameOf(gd, o.type)} #${o.id} at ${pyTuple(c)}` });
      }
      occ.set(k, b);
    }
  }
  return probs;
}

/** validate(gd, town, layout): bad rotations, unknown types, cells off the owned land, overlaps. */
export function validate(gd: GameData, town: Town, layout: Layout, extraChunks: [number, number][] = []): Problem[] {
  const probs: Problem[] = [];
  for (const [id, p] of Object.entries(layout)) {
    if (!(Number.isInteger(p.rot) && p.rot >= 0 && p.rot <= 3)) {
      probs.push({ id: Number(id), kind: "rotation", message: `building ${id}: rotation ${p.rot} not in 0..3` });
    }
  }
  const blds = applyLayout(town, layout);
  const ok: Bld[] = [];
  for (const b of blds) {
    if (!gd.buildings[b.type]) probs.push({ id: b.id, kind: "unknown-type", message: `building ${b.id}: unknown type ${b.type}` });
    else ok.push(b);
  }
  const seen = new Set<number>();
  for (const b of blds) {
    if (seen.has(b.id)) probs.push({ id: b.id, kind: "duplicate-id", message: `building id ${b.id} appears twice` });
    seen.add(b.id);
  }
  if (probs.some((p) => p.kind === "rotation")) return probs;
  return probs.concat(validateBlds(gd, ok, ownedTiles(town, extraChunks)));
}

// ------------------------------------------------------------------ harvest-area geometry

/** Cell -> building; planned buildings left out unless buildAll. */
export function occupancy(gd: GameData, layout: Bld[], buildAll = false): Map<number, Bld> {
  const occ = new Map<number, Bld>();
  for (const b of layout) {
    if (b.planned && !buildAll) continue;
    for (const [x, y] of cellsOf(gd, b)) occ.set(tkey(x, y), b);
  }
  return occ;
}

export interface RayHit {
  /** The first bouncing building, "edge" when the ray leaves the owned tiles first, null when it runs out. */
  hit: Bld | "edge" | null;
  /** Cells passed before the hit, in order. */
  path: [number, number][];
}

/**
 * layout.first_hit: march a ray (ball radius 0) from just below row 0 along aim. Tile (x, y) spans
 * x*1.125 +- 0.5625. Uses Python's hypot and round-half-even so every step lands on the same tile as layout.py.
 */
export function firstHit(gd: GameData, occ: Map<number, Bld>, tiles: Set<number>, x0: number, aim: [number, number],
  step = 0.1, maxLen = 40.0): RayHit {
  let x = x0;
  let y = -0.5 * TILE - 0.01;
  const n = pyHypot(aim[0], aim[1]);
  const dx = (aim[0] / n) * step;
  const dy = (aim[1] / n) * step;
  const path: [number, number][] = [];
  const steps = Math.trunc(maxLen / step);
  for (let i = 0; i < steps; i++) {
    x += dx;
    y += dy;
    const cx = pyRound(x / TILE);
    const cy = pyRound(y / TILE);
    if (cy < 0) continue;
    const k = tkey(cx, cy);
    if (!tiles.has(k)) return { hit: "edge", path };
    const b = occ.get(k);
    if (b !== undefined && bounces(gd, b.type)) return { hit: b, path };
    const last = path[path.length - 1];
    if (!last || last[0] !== cx || last[1] !== cy) path.push([cx, cy]);
  }
  return { hit: null, path };
}

/** layout.playfield: cells a launched worker can reach (non-bouncing cells connected to row 0), and the entry row. */
export function playfield(gd: GameData, occ: Map<number, Bld>, tiles: Set<number>): { field: Set<number>; entry: Set<number> } {
  let y0 = Infinity;
  for (const k of tiles) y0 = Math.min(y0, ty(k));
  const free = new Set<number>();
  for (const k of tiles) {
    const b = occ.get(k);
    if (b === undefined || !bounces(gd, b.type)) free.add(k);
  }
  const entry = new Set<number>();
  for (const k of free) if (ty(k) === y0) entry.add(k);
  const seen = new Set(entry);
  const stack = [...entry];
  while (stack.length) {
    const k = stack.pop()!;
    const cx = tx(k);
    const cy = ty(k);
    for (const nk of [tkey(cx + 1, cy), tkey(cx - 1, cy), tkey(cx, cy + 1), tkey(cx, cy - 1)]) {
      if (free.has(nk) && !seen.has(nk)) {
        seen.add(nk);
        stack.push(nk);
      }
    }
  }
  return { field: seen, entry };
}

/** layout.exposed: how many of b's cells have a side on the field. */
export function exposed(gd: GameData, b: Bld, field: Set<number>): number {
  let n = 0;
  for (const [cx, cy] of cellsOf(gd, b)) {
    if (field.has(tkey(cx + 1, cy)) || field.has(tkey(cx - 1, cy)) || field.has(tkey(cx, cy + 1)) || field.has(tkey(cx, cy - 1))) n++;
  }
  return n;
}

/** layout.place_free: a planned building of type t at the first free spot (top row first, then left), or null. */
export function placeFree(gd: GameData, layout: Bld[], tiles: Set<number>, t: string, id: number): Bld | null {
  const occ = new Set<number>();
  for (const b of layout) for (const [x, y] of cellsOf(gd, b)) occ.add(tkey(x, y));
  const order = [...tiles].sort((a, b) => ty(b) - ty(a) || tx(a) - tx(b));
  for (const k of order) {
    for (const r of distinctRots(gd, t)) {
      const b: Bld = { id, type: t, x: tx(k), y: ty(k), rot: r, lvl: 0, state: "kNormal", planned: true };
      if (cellsOf(gd, b).every(([x, y]) => tiles.has(tkey(x, y)) && !occ.has(tkey(x, y)))) return b;
    }
  }
  return null;
}

/** For callers that need the save's buildings with their rotation as a Python-style tuple position. */
export function posOf(b: Bld): [number, number, number] {
  return [b.x, b.y, b.rot];
}
