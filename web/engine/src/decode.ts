/**
 * Decode a BALL x PIT save (meta1.yankai) into the JSON tools/decode_save.py writes to data/save.json.
 *
 * Grid: the base is 5x5 chunks of 8x6 tiles (40 x 30 tiles), tile = 1.125 world units. A building's bottom-left
 * tile = (X/1.125 - w/2 + 0.5, Y/1.125 - h/2 + 0.5), with (w, h) = TileSize, swapped when Rotation is odd.
 * Chunk (cx, cy) covers tiles x in [8cx, 8cx+8), y in [6cy, 6cy+6).
 */
import type { GameData, Launch, Town } from "../types.js";
import { bdef, defaultGameData, footprintCells } from "./gamedata.js";
import { type OdinNode, type OdinValue, parseOdin } from "./odin.js";
import { isDict, pyMod, pyRound, truthy } from "./py.js";

export const TILE = 1.125;
export const CHUNK_W = 8;
export const CHUNK_H = 6;
export const CHUNKS = 5;

type Any = any; // eslint-disable-line @typescript-eslint/no-explicit-any

/** Python dict.get(k): the value, or null when missing. */
function get(d: Any, k: string): Any {
  return isDict(d) && Object.prototype.hasOwnProperty.call(d, k) ? d[k] : null;
}

function getOr(d: Any, k: string, dflt: Any): Any {
  return isDict(d) && Object.prototype.hasOwnProperty.call(d, k) ? d[k] : dflt;
}

export function arr(x: Any): Any {
  if (x === null || x === undefined) return null;
  if (isDict(x) && "$array" in x) return x.$array;
  return x;
}

/** Python `table[i] if isinstance(i, int) and 0 <= i < len(table) else i` (bool counts as int there). */
export function enumName(table: string[], i: Any): Any {
  const v = typeof i === "boolean" ? (i ? 1 : 0) : i;
  if (typeof v === "number" && Number.isInteger(v) && v >= 0 && v < table.length) return table[v];
  return i;
}

/** Python iteration order of `arr(x) or []` (a dict iterates its keys). */
function iterOf(x: Any): Any[] {
  const a = arr(x);
  if (!truthy(a)) return [];
  if (Array.isArray(a)) return a;
  if (isDict(a)) return Object.keys(a);
  if (typeof a === "string") return [...a];
  throw new TypeError("not iterable");
}

function res(gd: GameData, x: Any): Record<string, Any> {
  const out: Record<string, Any> = {};
  iterOf(x).forEach((v, i) => {
    if (i < gd.enums.resources.length) out[gd.enums.resources[i]] = v;
  });
  return out;
}

function cost(gd: GameData, c: Any): Any {
  return isDict(c) ? res(gd, get(c, "Num")) : null;
}

/** Python `v in (None, {}, [])`. */
function isEmptyish(v: Any): boolean {
  if (v === null || v === undefined) return true;
  if (Array.isArray(v)) return v.length === 0;
  if (isDict(v)) return Object.keys(v).length === 0;
  return false;
}

/** Python `a >= 0` for the save's int fields (None would raise there; here it is false). */
function ge0(v: Any): boolean {
  return typeof v === "number" ? v >= 0 : typeof v === "boolean" ? true : false;
}

const UNPARSED_KNOWN = new Set([
  "VersionNum", "NumResources", "TotalResources", "NumIdleResources", "MarketResources", "CurDay",
  "ElevatorLvl", "ElevatorDLCLvl", "WarRoomLevel", "LastLevel", "LastChar", "CharUnlockOrder",
  "CharWorkerOrder", "DidHarvestToday", "NumHarvests", "BaseChunks", "Buildings", "Chars", "Blueprints",
  "LvlData", "NumBuildingsBuilt", "NumBuildingsConstructed", "NumResourcesConstructed",
  "NumBuildingsUpgraded", "NumResourcesUpgraded", "NumBattlesPlayed", "NumKills", "NumBossWavesCompleted",
  "NumBossBlueprintsDropped", "PlayTime", "WorldTime", "EggDropRate",
]);
const STAT_KEYS = ["NumBuildingsBuilt", "NumBuildingsConstructed", "NumResourcesConstructed",
  "NumBuildingsUpgraded", "NumResourcesUpgraded", "NumBattlesPlayed", "NumKills", "NumBossWavesCompleted",
  "NumBossBlueprintsDropped", "PlayTime", "WorldTime", "EggDropRate"];

/** Decode an already-parsed Odin tree (see `parseOdin`). `source` is the file name decode_save.py records. */
export function decodeTree(raw: OdinValue, gd: GameData, source = "meta1.yankai"): Town {
  const R = raw as Any;
  const E = gd.enums;
  const out: Any = {
    source,
    version: get(R, "VersionNum"),
    cur_day: get(R, "CurDay"),
    resources: res(gd, get(R, "NumResources")),
    total_resources_ever: res(gd, get(R, "TotalResources")),
    idle_resources_pending: res(gd, get(R, "NumIdleResources")),
    market_resources: res(gd, get(R, "MarketResources")),
    elevator_lvl: get(R, "ElevatorLvl"),
    elevator_dlc_lvl: get(R, "ElevatorDLCLvl"),
    war_room_level: enumName(E.level_type, get(R, "WarRoomLevel")),
    last_level: enumName(E.level_type, get(R, "LastLevel")),
    last_char: enumName(E.char_type, get(R, "LastChar")),
    char_unlock_order: iterOf(get(R, "CharUnlockOrder")).map((c) => enumName(E.char_type, c)),
    char_worker_order: iterOf(get(R, "CharWorkerOrder")).map((c) => enumName(E.char_type, c)),
    did_harvest_today: get(R, "DidHarvestToday"),
    num_harvests: get(R, "NumHarvests"),
    stats: Object.fromEntries(STAT_KEYS.map((k) => [k, get(R, k)])),
  };

  // Chunks
  const chunks: Any[] = [];
  for (const row of arr(R.BaseChunks)) {
    for (const c of arr(row)) {
      const t = iterOf(get(c, "Tiles")).map((col: Any) => arr(col));
      let stone = 0;
      for (const col of t) for (const v of col) if (v === 1 || v === true) stone++;
      chunks.push({ cx: c.X, cy: c.Y, purchased: c.IsPurchased, stone_road_tiles: stone });
    }
  }
  out.chunks = chunks;

  // Buildings
  const blds: Any[] = [];
  const occ = new Map<string, number[]>();
  for (const b of arr(R.Buildings)) {
    const t = enumName(E.building_type, b.Type);
    const info = bdef(gd, t);
    const ts = info ? info.tile_size : [1, 1];
    if (!ts) throw new TypeError(`building type ${t} has no tile size`);
    const [w0, h0] = ts;
    const rot = getOr(b, "Rotation", 0);
    let w = w0;
    let h = h0;
    if (pyMod(rot, 2)) [w, h] = [h, w];
    const gx = pyRound(b.X / TILE - w / 2 + 0.5);
    const gy = pyRound(b.Y / TILE - h / 2 + 0.5);
    const cells = footprintCells(info ? info.inner_grid : null, w0, h0, rot).map(([dx, dy]) => [gx + dx, gy + dy]);
    const la = get(b, "LauncherAimDir");
    const laArr = arr(la);
    const wc = getOr(b, "WorkerChar", -1);
    const rec: Any = {
      id: b.Id,
      type: t,
      name: info ? info.name : null,
      cat: info ? info.cat : null,
      x: gx, y: gy, w, h,
      world: [b.X, b.Y],
      rotation: rot,
      upgrade_lvl: get(b, "UpgradeLvl"),
      upgrade_pts: get(b, "UpgradePts"),
      state: enumName(E.building_state, get(b, "CurState")),
      scaffold_bounces_needed: info ? info.scaffold_bounces : null,
      resources_spent: cost(gd, get(b, "ResourcesSpent")),
      held_resources: cost(gd, get(b, "HeldResources")),
      worker_char: ge0(wc) ? enumName(E.char_type, get(b, "WorkerChar")) : null,
      cur_task_secs: get(b, "CurTaskSecs"),
      num_bounces_this_harvest: get(b, "NumBouncesThisHarvest"),
      launcher_aim: truthy(laArr) ? laArr : get(truthy(la) ? la : {}, "$items"),
      launcher_hit_buildings: arr(get(b, "LauncherHitBuildings")),
      cells,
    };
    for (const k of Object.keys(rec)) if (isEmptyish(rec[k]) && k !== "worker_char") delete rec[k];
    blds.push(rec);
    for (const [cx, cy] of cells) {
      const key = `${cx},${cy}`;
      const l = occ.get(key);
      if (l) l.push(b.Id);
      else occ.set(key, [b.Id]);
    }
  }
  out.buildings = blds.map((r, i) => [r, i] as const).sort((a, b) => a[0].id - b[0].id || a[1] - b[1]).map((p) => p[0]);
  const overlaps: Record<string, number[]> = {};
  for (const [k, v] of occ) if (v.length > 1) overlaps[k] = v;
  out.cell_overlaps = overlaps;

  // Characters
  out.chars = arr(R.Chars).map((c: Any) => {
    const t = enumName(E.char_type, c.Type);
    const wb = getOr(c, "WorkerBuildingId", -1);
    const hu: Record<string, Any> = {};
    for (const h of iterOf(get(c, "HarvestUpgrades"))) hu[enumName(E.harvest_upgrade, h.Type)] = h.Lvl;
    const bs: Record<string, Any> = {};
    const stats = iterOf(get(c, "BonusStats"));
    for (let i = 0; i < Math.min(E.stat.length, stats.length); i++) bs[E.stat[i]] = stats[i];
    const cd = typeof t === "string" ? gd.characters[t] : undefined;
    return {
      type: t,
      name: cd ? cd.name : null,
      unlocked: get(c, "IsUnlocked"),
      lvl: get(c, "Lvl"),
      cur_xp: get(c, "CurXP"),
      num_battles: get(c, "NumBattles"),
      state: enumName(E.char_state, get(c, "CurState")),
      worker_building_id: ge0(wb) ? get(c, "WorkerBuildingId") : null,
      worker_building_type: ge0(wb) ? enumName(E.building_type, get(c, "WorkerBuildingType")) : null,
      harvest_upgrades: hu,
      bonus_stats: bs,
      num_times_rerolled: get(c, "NumTimesRerolled"),
    };
  });

  // Blueprints
  const bps: Any[] = [];
  arr(R.Blueprints).forEach((bp: Any, i: number) => {
    if (bp === null) return;
    const t = enumName(E.building_type, getOr(bp, "TgtBuilding", i));
    const info = bdef(gd, t);
    bps.push({ type: t, name: info ? info.name : null, has: get(bp, "HasBlueprint"),
      seen_in_build_menu: get(bp, "SeenInBuildMenu") });
  });
  out.blueprints = bps;

  // Level progress (raw, lightly named)
  const lv: Any[] = [];
  iterOf(get(R, "LvlData")).forEach((d: Any, i: number) => {
    if (!isDict(d)) return;
    const dd: Any = {};
    for (const [k, v] of Object.entries(d)) if (!k.startsWith("$")) dd[k] = isDict(v) ? arr(v) : v;
    lv.push({ level: enumName(E.level_type, i), ...dd });
  });
  out.level_data = lv;
  out.unparsed_top_level_keys = Object.keys(R).filter((k) => !k.startsWith("$") && !UNPARSED_KNOWN.has(k)).sort();
  return out as Town;
}

/** readSave(bytes): the save as data/save.json (decode_save.py). Uses the last loaded game data when gd is omitted. */
export function readSave(bytes: Uint8Array, gd?: GameData, source = "meta1.yankai"): Town {
  return decodeTree(parseOdin(bytes), gd ?? defaultGameData(), source);
}

/** The 2026-12-02 launch tools/layout.py falls back to when a save has none. */
export const DEFAULT_LAUNCH: Launch = { x: 18.98130226135254, aim: [0.9053872227668762, 0.42458686232566833] };

/**
 * The save's last launch (LastHarvestX, LastHarvestAim), as tools/layout.py launch_params() reads it from the raw
 * save; null when the save has none (x = 0 counts as none there).
 */
export function launchOf(raw: OdinValue): Launch | null {
  try {
    const R = raw as OdinNode as Any;
    const x = Number(R.LastHarvestX);
    const aim = R.LastHarvestAim.$items;
    if (x && Array.isArray(aim) && aim.length === 2) return { x, aim: [Number(aim[0]), Number(aim[1])] };
  } catch {
    // fall through
  }
  return null;
}

/** Decode and read the launch in one pass: the town plus `last_harvest` (which layout.py prefers when present). */
export function readSaveWithLaunch(bytes: Uint8Array, gd?: GameData, source = "meta1.yankai"): { town: Town; launch: Launch | null } {
  const raw = parseOdin(bytes);
  return { town: decodeTree(raw, gd ?? defaultGameData(), source), launch: launchOf(raw) };
}
