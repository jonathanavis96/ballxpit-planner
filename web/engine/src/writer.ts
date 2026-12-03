/**
 * Write a town layout straight into a BALL x PIT save (meta1.yankai) by patching values in place: a port of
 * tools/save_layout.py `build` (write) and `check`, with every safety check and the same refusal wording.
 *
 * What changes (read from the game's code, notes/save-writing.md): Buildings[i].X, .Y (float32 world centre) and
 * .Rotation (int32) of every building, and MetaSaveData.ShouldRecalculateLaunchers = true when anything moved,
 * exactly as the game's Rearrange mode does. With a launch (the plan's launch_exact) also MetaSaveData.LastHarvestX
 * and the two floats of LastHarvestAim, the values the game restores when harvest mode opens. All are fixed-size
 * Odin entries, so the file keeps its size.
 *
 * Every write is verified before it is returned: the output is re-parsed and compared with the input (only the
 * patched value bytes may differ; the parsed trees may differ only in those fields; the decoded positions must equal
 * the plan; no overlapping cells; every cell on a purchased chunk).
 */
import type { Change, GameData, PlanCheck, WriteResult } from "../types.js";
import { CHUNK_H, CHUNK_W, CHUNKS, TILE } from "./decode.js";
import { bdef, defaultGameData, footprintCells } from "./gamedata.js";
import { type OdinValue, itemOffsetsOf, offsetsOf, parseOdin } from "./odin.js";
import { isDict, pyFmtF, pyHypot, pyList, pyMod, pyRound, pyTuple } from "./py.js";

type Any = any; // eslint-disable-line @typescript-eslint/no-explicit-any
type Pos = [number, number, number];

export const GRID_W = CHUNK_W * CHUNKS;
export const GRID_H = CHUNK_H * CHUNKS;

/** A plan the writer will not apply; `message` is the reason as tools/save_layout.py gives it. */
export class PlanRefused extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PlanRefused";
  }
}

function arr(x: Any): Any {
  return isDict(x) && "$array" in x ? x.$array : x;
}

function btype(gd: GameData, b: Any): string {
  const t = gd.enums.building_type[b.Type];
  if (t === undefined) throw new Error(`building ${b.Id}: unknown type index ${b.Type}`);
  return t;
}

function tileSize(gd: GameData, t: string, rot: number): [number, number] {
  const ts = bdef(gd, t)?.tile_size ?? [1, 1];
  return pyMod(rot, 2) ? [ts[1], ts[0]] : [ts[0], ts[1]];
}

/** Bottom-left tile of a raw BuildingInst, the same formula as decode_save.py. */
function gridPos(gd: GameData, b: Any): Pos {
  const t = btype(gd, b);
  const rot = b.Rotation;
  const [w, h] = tileSize(gd, t, rot);
  return [pyRound(b.X / TILE - w / 2 + 0.5), pyRound(b.Y / TILE - h / 2 + 0.5), rot];
}

/** Inverse of gridPos, rounded to float32 the way the game stores it. */
function worldPos(gd: GameData, t: string, x: number, y: number, rot: number): [number, number] {
  const [w, h] = tileSize(gd, t, rot);
  return [Math.fround((x + w / 2 - 0.5) * TILE), Math.fround((y + h / 2 - 0.5) * TILE)];
}

function cellsOf(gd: GameData, t: string, x: number, y: number, rot: number): [number, number][] {
  const info = bdef(gd, t);
  const [w0, h0] = info?.tile_size ?? [1, 1];
  return footprintCells(info?.inner_grid ?? null, w0, h0, rot).map(([dx, dy]) => [x + dx, y + dy]);
}

const key = (x: number, y: number) => `${x},${y}`;

function purchasedTiles(root: Any): Set<string> {
  const out = new Set<string>();
  for (const row of arr(root.BaseChunks)) {
    for (const c of arr(row)) {
      if (!c.IsPurchased) continue;
      for (let i = 0; i < CHUNK_W; i++) for (let j = 0; j < CHUNK_H; j++) out.add(key(c.X * CHUNK_W + i, c.Y * CHUNK_H + j));
    }
  }
  return out;
}

function buildings(root: Any): Any[] {
  return arr(root.Buildings);
}

function currentLayout(gd: GameData, root: Any): Map<number, Pos> {
  const m = new Map<number, Pos>();
  for (const b of buildings(root)) m.set(b.Id, gridPos(gd, b));
  return m;
}

const posEq = (a: Pos | undefined, b: Pos | undefined) => !!a && !!b && a[0] === b[0] && a[1] === b[1] && a[2] === b[2];

/** Python int() of a plan value. */
function toInt(v: Any): number {
  const n = typeof v === "string" ? Number(v.trim()) : Number(v);
  if (!Number.isFinite(n)) throw new PlanRefused(`invalid literal for int(): ${JSON.stringify(v)}`);
  return Math.trunc(n);
}

export interface PlanTargets {
  target: Map<number, Pos>;
  types: Map<number, string>;
}

/**
 * {id: [x, y, rot]} from a layout.py / planner plan (save_layout.load_plan): its "final" list (entries with
 * planned: true are skipped), else the last "to" of each of its "moves", else a decoded save.json's own positions.
 */
export function loadPlan(d: Any): PlanTargets {
  const target = new Map<number, Pos>();
  const types = new Map<number, string>();
  if (isDict(d) && "final" in d) {
    for (const e of d.final as Any[]) {
      if (e.planned) continue;
      const bid = e.id;
      if (target.has(bid)) throw new PlanRefused(`plan lists building ${bid} twice`);
      target.set(bid, (e.pos as Any[]).map(toInt) as Pos);
      if (e.type) types.set(bid, e.type);
    }
  } else if (isDict(d) && "moves" in d) {
    for (const m of d.moves as Any[]) target.set(m.id, (m.to as Any[]).map(toInt) as Pos);
  } else if (isDict(d) && "buildings" in d) {
    for (const b of d.buildings as Any[]) {
      target.set(b.id, [b.x, b.y, b.rotation ?? 0]);
      types.set(b.id, b.type);
    }
  } else if (isDict(d) && "launch_exact" in d) {
    // a launch-only plan: no building moves
  } else {
    throw new PlanRefused("plan has neither 'final' nor 'moves'");
  }
  return { target, types };
}

/** A harvest launch: x in world units and the aim as a unit vector (MetaSaveData.LastHarvestX / LastHarvestAim). */
export interface Launch {
  x: number;
  aim: [number, number];
}

/** save_layout.load_launch: the plan's "launch_exact" (tools/layout.py). */
export function loadLaunch(d: Any): Launch {
  const le = isDict(d) ? (d as Any).launch_exact : undefined;
  if (!isDict(le)) throw new PlanRefused("plan has no 'launch_exact' to write (tools/layout.py writes it with every plan)");
  const L = le as Any;
  const bad = () => new PlanRefused("bad launch_exact: it needs a number x_world and aim [ax, ay]");
  const num = (v: Any): number => {
    if (typeof v === "number") return v;
    if (typeof v === "string" && v.trim() !== "" && !Number.isNaN(Number(v))) return Number(v);
    throw bad();
  };
  if (!("x_world" in L) || !Array.isArray(L.aim) || L.aim.length !== 2) throw bad();
  return { x: num(L.x_world), aim: [num(L.aim[0]), num(L.aim[1])] };
}

/** World x range of the launcher: over the bottom purchased row's columns (save_layout.launch_range). */
function launchRange(root: Any): [number, number] {
  const cols = new Map<number, number[]>();
  for (const k of purchasedTiles(root)) {
    const [x, y] = k.split(",").map(Number);
    if (!cols.has(y)) cols.set(y, []);
    cols.get(y)!.push(x);
  }
  const y0 = Math.min(...cols.keys());
  const c = cols.get(y0)!;
  return [(Math.min(...c) - 0.45) * TILE, (Math.max(...c) + 0.45) * TILE];
}

const degrees = (r: number) => (r * 180) / Math.PI;

/** save_layout.check_launch: the float32 [x, ax, ay] the writer stores, or PlanRefused. */
function checkLaunch(root: Any, launch: Launch): [number, number, number] {
  const x = launch.x;
  let [ax, ay] = launch.aim;
  if (![x, ax, ay].every(Number.isFinite)) throw new PlanRefused("launch x or aim is not a finite number");
  const n = pyHypot(ax, ay);
  if (Math.abs(n - 1) > 1e-3) {
    throw new PlanRefused(`launch aim (${pyFmtF(ax, 6)}, ${pyFmtF(ay, 6)}) is not a unit vector (length ${pyFmtF(n, 6)})`);
  }
  if (Math.abs(n - 1) > 1e-6) {
    ax /= n;
    ay /= n;
  }
  const ang = degrees(Math.atan2(ay, ax));
  if (!(ang >= 20 - 1e-3 && ang <= 160 + 1e-3)) {
    throw new PlanRefused(`launch angle ${pyFmtF(ang, 3)} degrees is outside the game's 20-160 degree range`);
  }
  const [lo, hi] = launchRange(root);
  if (!(x >= lo && x <= hi)) {
    throw new PlanRefused(`launch x ${pyFmtF(x, 4)} is outside the launcher's range ${pyFmtF(lo, 3)}..${pyFmtF(hi, 3)} (bottom purchased row)`);
  }
  return [Math.fround(x), Math.fround(ax), Math.fround(ay)];
}

/** Every cell on the 40x30 grid and on a purchased chunk; no two buildings share a cell. */
function checkLayout(gd: GameData, root: Any, final: Map<number, Pos>): void {
  const owned = purchasedTiles(root);
  const occ = new Map<string, number>();
  for (const b of buildings(root)) {
    const t = btype(gd, b);
    const [x, y, rot] = final.get(b.Id)!;
    if (!bdef(gd, t)?.tile_size) {
      throw new PlanRefused(`building ${b.Id} type ${t} has no footprint in data/buildings.json`);
    }
    for (const c of cellsOf(gd, t, x, y, rot)) {
      const k = key(c[0], c[1]);
      if (!(c[0] >= 0 && c[0] < GRID_W && c[1] >= 0 && c[1] < GRID_H)) {
        throw new PlanRefused(`building ${b.Id} (${t}) at ${x},${y} r${rot}: cell ${pyTuple(c)} is off the grid`);
      }
      if (!owned.has(k)) {
        throw new PlanRefused(`building ${b.Id} (${t}) at ${x},${y} r${rot}: cell ${pyTuple(c)} is not on a purchased chunk`);
      }
      if (occ.has(k)) {
        throw new PlanRefused(`building ${b.Id} (${t}) at ${x},${y} r${rot} overlaps building ${occ.get(k)} at ${pyTuple(c)}`);
      }
      occ.set(k, b.Id);
    }
  }
}

/** Full {id: [x, y, rot]} for every building in the save after applying the plan, validated (save_layout.resolve). */
function resolve(gd: GameData, root: Any, target: Map<number, Pos>, types: Map<number, string>, strictIds = true): Map<number, Pos> {
  const byId = new Map<number, Any>();
  for (const b of buildings(root)) byId.set(b.Id, b);
  if (byId.size !== buildings(root).length) throw new PlanRefused("save has duplicate building ids");
  const unknown = [...target.keys()].filter((k) => !byId.has(k)).sort((a, b) => a - b);
  if (unknown.length && strictIds) throw new PlanRefused(`plan moves buildings that are not in the save: ${pyList(unknown)}`);
  const final = currentLayout(gd, root);
  for (const [bid, pos] of target) {
    if (!byId.has(bid)) continue;
    const t = btype(gd, byId.get(bid));
    if (types.has(bid) && types.get(bid) !== t) {
      throw new PlanRefused(`building ${bid} is ${t} in the save but ${types.get(bid)} in the plan`);
    }
    if (!(pos[2] >= 0 && pos[2] <= 3)) throw new PlanRefused(`building ${bid}: rotation ${pos[2]} not in 0..3`);
    final.set(bid, pos);
  }
  checkLayout(gd, root, final);
  return final;
}

type DiffEntry = [string, unknown, unknown];

function kindOf(v: unknown): string {
  if (v === null || v === undefined) return "none";
  if (Array.isArray(v)) return "list";
  if (typeof v === "object") return "dict";
  if (typeof v === "number") return Number.isInteger(v) ? "num" : "num"; // the reader gives one JS type for both
  return typeof v;
}

function treeDiff(a: unknown, b: unknown, path = "", out: DiffEntry[] = []): DiffEntry[] {
  if (kindOf(a) !== kindOf(b)) {
    out.push([path, a, b]);
  } else if (isDict(a)) {
    const bb = b as Record<string, unknown>;
    const keys = [...new Set([...Object.keys(a), ...Object.keys(bb)])].sort();
    for (const k of keys) {
      if (!(k in a) || !(k in bb)) out.push([`${path}.${k}`, k in a ? a[k] : "<missing>", k in bb ? bb[k] : "<missing>"]);
      else treeDiff(a[k], bb[k], `${path}.${k}`, out);
    }
  } else if (Array.isArray(a)) {
    const bl = b as unknown[];
    if (a.length !== bl.length) out.push([path + ".len", a.length, bl.length]);
    for (let i = 0; i < Math.min(a.length, bl.length); i++) treeDiff(a[i], bl[i], `${path}[${i}]`, out);
  } else if (a !== b && !(typeof a === "number" && Number.isNaN(a) && Number.isNaN(b))) {
    out.push([path, a, b]);
  }
  return out;
}

/** Independent re-read of the output with the plain reader (save_layout.verify). */
function verify(gd: GameData, old: Uint8Array, neu: Uint8Array, final: Map<number, Pos>, patched: [number, number][], moved: boolean,
  launch: [number, number, number] | null = null): void {
  if (old.length !== neu.length) throw new PlanRefused("size changed");
  const allowed = new Uint8Array(old.length);
  for (const [p, n] of patched) allowed.fill(1, p, p + n);
  let nStray = 0;
  let first = -1;
  for (let i = 0; i < old.length; i++) {
    if (old[i] !== neu[i] && !allowed[i]) {
      if (first < 0) first = i;
      nStray++;
    }
  }
  if (nStray) throw new PlanRefused(`${nStray} bytes changed outside the patched values, first at ${first}`);
  let a: Any;
  let b: Any;
  try {
    a = parseOdin(old);
    b = parseOdin(neu);
  } catch (e) {
    throw new PlanRefused(`output does not parse: ${(e as Error).message}`);
  }
  const okPaths = new Set<string>(moved ? [".ShouldRecalculateLaunchers"] : []);
  arr(a.Buildings).forEach((_: Any, i: number) => {
    for (const k of ["X", "Y", "Rotation"]) okPaths.add(`.Buildings.$array[${i}].${k}`);
  });
  if (launch) for (const k of [".LastHarvestX", ".LastHarvestAim.$items[0]", ".LastHarvestAim.$items[1]"]) okPaths.add(k);
  const bad = treeDiff(a, b).filter((d) => !okPaths.has(d[0]));
  if (bad.length) {
    throw new PlanRefused(`unexpected changes in the parsed tree: ${JSON.stringify(bad.slice(0, 5))}`);
  }
  if (moved && b.ShouldRecalculateLaunchers !== true) throw new PlanRefused("ShouldRecalculateLaunchers not set");
  if (launch) {
    const got = [b.LastHarvestX, ...b.LastHarvestAim.$items];
    if (got.length !== 3 || got.some((v: number, i: number) => v !== launch[i])) throw new PlanRefused("launch read back differs from the plan's");
  }
  const got = new Map<number, Pos>();
  for (const x of arr(b.Buildings)) got.set(x.Id, gridPos(gd, x));
  const diff: string[] = [];
  for (const k of new Set([...got.keys(), ...final.keys()])) {
    if (!posEq(got.get(k), final.get(k))) diff.push(`${k}: (${JSON.stringify(got.get(k) ?? null)}, ${JSON.stringify(final.get(k) ?? null)})`);
  }
  if (diff.length) throw new PlanRefused(`decoded positions differ from the plan: {${diff.join(", ")}}`);
  checkLayout(gd, b, got);
}

export interface LaunchChange {
  from: { x_world: number; aim: [number, number]; angle_deg: number };
  to: { x_world: number; aim: [number, number]; angle_deg: number };
}

export interface BuildResult {
  bytes: Uint8Array;
  moved: { id: number; type: string; from: Pos; to: Pos }[];
  nBuildings: number;
  /** the launch written (LastHarvestX / LastHarvestAim), or null when none was asked for */
  launch: LaunchChange | null;
}

/** save_layout.build(data, target, types, launch): the patched, verified file. Throws PlanRefused. */
export function buildSave(data: Uint8Array, target: Map<number, Pos>, types: Map<number, string> = new Map(), gd?: GameData,
  launch: Launch | null = null): BuildResult {
  const g = gd ?? defaultGameData();
  let root: Any;
  try {
    root = parseOdin(data, true);
  } catch (e) {
    throw new PlanRefused(`save does not parse: ${(e as Error).message}`);
  }
  const final = resolve(g, root, target, types);
  const wantLaunch = launch ? checkLaunch(root, launch) : null;
  const cur = currentLayout(g, root);
  const out = new Uint8Array(data);
  const dv = new DataView(out.buffer, out.byteOffset, out.byteLength);
  const patched: [number, number][] = [];
  const moved: BuildResult["moved"] = [];
  for (const b of buildings(root)) {
    const bid = b.Id;
    const t = btype(g, b);
    const [x, y, rot] = final.get(bid)!;
    const [wx, wy] = worldPos(g, t, x, y, rot);
    const off = offsetsOf(b);
    for (const k of ["X", "Y", "Rotation"]) {
      if (!off.has(k)) throw new PlanRefused(`building ${bid}: no fixed-size ${k} entry in the save`);
    }
    for (const [k, fmt, val] of [["X", "<f", wx], ["Y", "<f", wy], ["Rotation", "<i", rot]] as const) {
      const { offset, entry } = off.get(k)!;
      const ok = (entry === 31 && fmt === "<f") || (entry === 23 && fmt === "<i");
      if (!ok) throw new PlanRefused(`building ${bid}: ${k} is entry type ${entry}, expected ${fmt}`);
      if (fmt === "<f") dv.setFloat32(offset, val, true);
      else dv.setInt32(offset, val, true);
      patched.push([offset, 4]);
    }
    if (!posEq(cur.get(bid), final.get(bid))) moved.push({ id: bid, type: t, from: cur.get(bid)!, to: final.get(bid)! });
  }
  if (moved.length) {
    const f = offsetsOf(root).get("ShouldRecalculateLaunchers");
    if (!f || f.entry !== 43) throw new PlanRefused("ShouldRecalculateLaunchers is not a boolean entry");
    out[f.offset] = 1;
    patched.push([f.offset, 1]);
  }
  let launchRep: LaunchChange | null = null;
  if (wantLaunch) {
    const [x, ax, ay] = wantLaunch;
    const fx = offsetsOf(root).get("LastHarvestX");
    if (!fx || fx.entry !== 31) throw new PlanRefused("LastHarvestX is not a float entry");
    const aim = root.LastHarvestAim;
    const io = isDict(aim) ? itemOffsetsOf(aim) : new Map();
    if (!(isDict(aim) && String(aim.$type ?? "").startsWith("UnityEngine.Vector2") && Array.isArray(aim.$items)
      && aim.$items.length === 2 && io.size === 2 && io.has(0) && io.has(1) && [...io.values()].every((e) => e.entry === 32))) {
      throw new PlanRefused("LastHarvestAim is not a Vector2 of two float entries");
    }
    dv.setFloat32(fx.offset, x, true);
    patched.push([fx.offset, 4]);
    for (const [i, v] of [[0, ax], [1, ay]] as const) {
      dv.setFloat32(io.get(i)!.offset, v, true);
      patched.push([io.get(i)!.offset, 4]);
    }
    const oa = aim.$items as number[];
    launchRep = {
      from: { x_world: root.LastHarvestX, aim: [oa[0], oa[1]], angle_deg: degrees(Math.atan2(oa[1], oa[0])) },
      to: { x_world: x, aim: [ax, ay], angle_deg: degrees(Math.atan2(ay, ax)) },
    };
  }
  verify(g, data, out, final, patched, moved.length > 0, wantLaunch);
  return { bytes: out, moved, nBuildings: final.size, launch: launchRep };
}

function changesOf(r: BuildResult): Change[] {
  return r.moved.map((m) => ({ id: m.id, type: m.type, from: m.from, to: m.to }));
}

/** writeSave(original, plan): the new save, byte-identical to `save_layout.py write`. Throws PlanRefused. */
export function writeSave(original: Uint8Array, plan: unknown, gd?: GameData): WriteResult {
  const { target, types } = loadPlan(plan);
  const r = buildSave(original, target, types, gd);
  return { bytes: r.bytes, changes: changesOf(r), nBuildings: r.nBuildings };
}

/** checkPlan(original, plan): `save_layout.py check`: validate and list the changes, write nothing. */
export function checkPlan(original: Uint8Array, plan: unknown, gd?: GameData): PlanCheck {
  try {
    const { target, types } = loadPlan(plan);
    const r = buildSave(original, target, types, gd);
    return { ok: true, changes: changesOf(r), nBuildings: r.nBuildings };
  } catch (e) {
    if (e instanceof PlanRefused) return { ok: false, changes: [], nBuildings: 0, reason: e.message };
    throw e;
  }
}

/** For tests: the save's own layout as a target map. */
export function saveLayoutOf(data: Uint8Array, gd?: GameData): Map<number, Pos> {
  return currentLayout(gd ?? defaultGameData(), parseOdin(data) as OdinValue);
}
