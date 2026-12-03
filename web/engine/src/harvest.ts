/**
 * The harvest simulator of tools/harvest_sim.py: where the launched workers go, what they bounce on, what they collect
 * and build, and the Gold Mine's gold. A port of `Field`, `crew_from_save`, `town_bonuses`, `pack`, `run_py` (the
 * reference loop; tools/harvest_core.c is the same loop in C), `aim_launches`, `jitter_launches`, `sample_stock`,
 * `ensemble_stock`, `stock_from_save`, `raycast_pack` and `first_hits`. The game rules and their code addresses are in
 * harvest_sim.py's docstring and notes/harvest-model.md.
 *
 * Bit-identical with Python for the same layout, launch and seed (tools/parity_check.py `harvest`):
 *   - the loop uses + - * / sqrt floor only, in the Python order;
 *   - launches come from src/fdlibm.ts (Python uses tools/fdlibm.py), never Math.sin/cos/atan2;
 *   - the aim spread and the sampled tile stock use Python's Mersenne Twister (PyRandom below, `random.Random(seed)`);
 *   - Gold Mine rolls use splitmix64, as in Python and C.
 * Not bit-portable: aim spec dist 'normal' (NormalDist.inv_cdf uses log, which differs by an ulp between libms).
 */
import type { GameData, Town } from "../types.js";
import { type EconOpts, bpLeft, charLevels, houseAbility, optsWith } from "./economy.js";
import { atan2, cos, radians, sin } from "./fdlibm.js";
import { type Bld, cellsOf, centre, footprint, inRange, tkey, tx, ty } from "./geometry.js";

export const TILE = 1.125;
const HALF = TILE / 2;
export const BASE_CLOCK = 5.0;
const CLOCK_PER_WORKER = 1.0;
export const LAUNCH_GAP = 0.3;
const BASE_SPEED = 5.0;
const ACCEL = 0.2;
const MAX_SPEED = 100.0;
const PICKUP = 0.125;
export const SKIN = 0.001;
const MAX_SUBSTEPS = 10;
const WHEAT_BOX = 0.9;
const MASTER_SECS = 0.2;
const MASTER_MAX = 20;
/** The Road Keeper's BuildingType (58): CalculateBonuses adds its bonus x 0.01 to WorkerMoveSpeedMult. */
export const ROAD_KEEPER = "kCobbler";
/** BuildingType 57: CalculateBonuses adds its bonus to HarvestLength. */
export const WATCH_TOWER = "kWatchTower";
export const EXCLUDED_WORKSTATIONS = ["kGoldMine", "kIdleLauncher", "kCrystalCavern"];
const RES_OF: Record<string, string> = { kWheatField: "kWheat", kForest: "kWood", kBoulder: "kStone", kCrystalMonolith: "kGem" };
const FASTER: Record<string, string> = { kWheat: "kFasterWheat", kWood: "kFasterWood", kStone: "kFasterStone", kGem: "kFasterCrystal" };
const MASTER: Record<string, string> = { kWheat: "kWheatTime", kWood: "kWoodTime", kStone: "kStoneTime" };
const PIERCE: Record<string, string> = { kWood: "kPierceWood", kStone: "kPierceStone" };
export const WALL = -1;
export const BOTTOM = -2;
/** The scene's BottomCollider top face (box 106.6 x 7 centred at y -4.0): the bottom wall is the plane y = BOTTOM_Y. */
export const BOTTOM_Y = -0.5;
export const EMPTY = -9;
const RCODE: Record<string, number> = { kWheat: 1, kWood: 2, kStone: 3, kGem: 4 };
export const RNAME: Record<number, string> = { 1: "kWheat", 2: "kWood", 3: "kStone", 4: "kGem" };
const EFF: Record<string, number> = { mine: 1, haunt: 2, monk: 3, fort: 4 };

export const HARVEST_DEFAULTS = {
  fps: 230, // frames per second: the game moves the workers by each frame's own delta (harvest_sim.py header)
  frame_jitter: 0.1, // each frame lasts (1 / fps) x (1 + this x u), u uniform in [-1, 1) from the run's seed
  player_y: null as number | null, // default (min row - 1) x 1.125 + 0.28125
  jitter_x: 0.15,
  jitter_deg: 1.0,
};

// ---------------------------------------------------------------- Python's random.Random (MT19937)

/** harvest_sim.FRAME_SALT: the frame-time stream is splitmix64 seeded with (run seed XOR this). */
export const FRAME_SALT = 0xD1B54A32D192ED03n;

/** CPython's random.Random(int seed): random(), shuffle(), uniform() with the same sequence as Python 3. */
export class PyRandom {
  private mt = new Uint32Array(624);
  private mti = 625;

  constructor(seed: number) {
    let n = Math.abs(Math.trunc(seed));
    const key: number[] = [];
    while (n > 0) {
      key.push(n % 4294967296);
      n = Math.floor(n / 4294967296);
    }
    if (!key.length) key.push(0);
    this.initByArray(key);
  }

  private initGenrand(s: number): void {
    const mt = this.mt;
    mt[0] = s >>> 0;
    for (let i = 1; i < 624; i++) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = (Math.imul(1812433253, p) + i) >>> 0;
    }
    this.mti = 624;
  }

  private initByArray(key: number[]): void {
    const mt = this.mt;
    this.initGenrand(19650218);
    let i = 1;
    let j = 0;
    for (let k = Math.max(624, key.length); k; k--) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = ((mt[i] ^ Math.imul(p, 1664525)) + key[j] + j) >>> 0;
      i++;
      j++;
      if (i >= 624) { mt[0] = mt[623]; i = 1; }
      if (j >= key.length) j = 0;
    }
    for (let k = 623; k; k--) {
      const p = mt[i - 1] ^ (mt[i - 1] >>> 30);
      mt[i] = ((mt[i] ^ Math.imul(p, 1566083941)) - i) >>> 0;
      i++;
      if (i >= 624) { mt[0] = mt[623]; i = 1; }
    }
    mt[0] = 0x80000000;
  }

  genrand(): number {
    const mt = this.mt;
    if (this.mti >= 624) {
      let kk = 0;
      for (; kk < 624 - 397; kk++) {
        const y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
        mt[kk] = mt[kk + 397] ^ (y >>> 1) ^ (y & 1 ? 0x9908b0df : 0);
      }
      for (; kk < 623; kk++) {
        const y = (mt[kk] & 0x80000000) | (mt[kk + 1] & 0x7fffffff);
        mt[kk] = mt[kk + (397 - 624)] ^ (y >>> 1) ^ (y & 1 ? 0x9908b0df : 0);
      }
      const y = (mt[623] & 0x80000000) | (mt[0] & 0x7fffffff);
      mt[623] = mt[396] ^ (y >>> 1) ^ (y & 1 ? 0x9908b0df : 0);
      this.mti = 0;
    }
    let y = mt[this.mti++];
    y ^= y >>> 11;
    y ^= (y << 7) & 0x9d2c5680;
    y ^= (y << 15) & 0xefc60000;
    y ^= y >>> 18;
    return y >>> 0;
  }

  random(): number {
    const a = this.genrand() >>> 5;
    const b = this.genrand() >>> 6;
    return (a * 67108864.0 + b) * (1.0 / 9007199254740992.0);
  }

  uniform(a: number, b: number): number {
    return a + (b - a) * this.random();
  }

  /** getrandbits(k) for 1 <= k <= 32. */
  getrandbits(k: number): number {
    return this.genrand() >>> (32 - k);
  }

  randbelow(n: number): number {
    const k = 32 - Math.clz32(n);
    let r = this.getrandbits(k);
    while (r >= n) r = this.getrandbits(k);
    return r;
  }

  shuffle<T>(x: T[]): void {
    for (let i = x.length - 1; i > 0; i--) {
      const j = this.randbelow(i + 1);
      const t = x[i];
      x[i] = x[j];
      x[j] = t;
    }
  }

  /** random.sample(range(n), 2) for small n (the pool algorithm CPython uses when n <= 21 + ...). */
  sample2(n: number): [number, number] {
    // CPython: setsize 21 (+ 4 ** ceil(log(3k, 4)) for k > 5); n <= setsize -> pool selection.
    if (n <= 21) {
      const pool = Array.from({ length: n }, (_, q) => q);
      const out: number[] = [];
      for (let q = 0; q < 2; q++) {
        const j = this.randbelow(n - q);
        out.push(pool[j]);
        pool[j] = pool[n - q - 1];
      }
      return out as [number, number];
    }
    const a = this.randbelow(n);
    let b = this.randbelow(n);
    while (b === a) b = this.randbelow(n);
    return [a, b];
  }
}

// ---------------------------------------------------------------- the field

function at(v: number | number[] | null | undefined, i: number): number | null {
  if (Array.isArray(v)) return v[Math.min(Math.max(i, 0), v.length - 1)];
  return v ?? null;
}

/** HarvestUpgradeInfo.GetBonusAmt(lvl). */
export function huBonus(name: string, lvl: number | undefined): number {
  if (!lvl) return 0;
  if (name === "kFasterWheat" || name === "kFasterWood" || name === "kFasterStone" || name === "kFasterCrystal") return lvl + 1;
  if (name === "kExtraHarvestLength") return 2 * lvl;
  if (name === "kHarvestSpeed" || name === "kFarmSpeed" || name === "kLumberyardSpeed" || name === "kStoneMineSpeed") return 20 * lvl;
  if (["kWheatTime", "kWoodTime", "kStoneTime", "kMoreBuildPts", "kExtraGoldMined", "kExtraCrystalMined"].includes(name)) return lvl;
  return 0;
}

export type Kind = "sq" | "circ" | "wheat" | null;
export type Effect =
  | ["mine", number, string, number, number]
  | ["haunt", number, number]
  | ["monk", number, number]
  | ["fort", number, number[]];

/**
 * harvest_sim.circle_overlay_cells: cells outside b's footprint its circle collider reaches into (the Guild Hall's and
 * the Ball House's empty corner cells; another building may stand there, and both colliders count).
 */
export function circleOverlayCells(gd: GameData, b: Bld, circ: [number, number, number]): [number, number][] {
  const [cx, cy, r] = circ;
  const own = new Set(cellsOf(gd, b).map(([x, y]) => tkey(x, y)));
  const out: [number, number][] = [];
  for (let x = Math.floor((cx - r) / TILE + 0.5); x <= Math.floor((cx + r) / TILE + 0.5); x++) {
    for (let y = Math.floor((cy - r) / TILE + 0.5); y <= Math.floor((cy + r) / TILE + 0.5); y++) {
      if (own.has(tkey(x, y))) continue;
      const qx = Math.min(Math.max(cx, (x - 0.5) * TILE), (x + 0.5) * TILE);
      const qy = Math.min(Math.max(cy, (y - 0.5) * TILE), (y + 0.5) * TILE);
      if ((qx - cx) ** 2 + (qy - cy) ** 2 < r * r - 1e-9) out.push([x, y]);
    }
  }
  return out;
}

/** harvest_sim.partial_circle: a circle building whose footprint does not fill its tile_size box. */
export function partialCircle(gd: GameData, type: string): boolean {
  const rec = gd.buildings[type];
  const ts = rec.tile_size ?? [1, 1];
  return rec.collider === 2 && footprint(gd, type, 0).cells.length < ts[0] * ts[1];
}

export interface FieldOpts {
  staff?: Record<number, string> | null;
  fps?: number;
  frame_jitter?: number;
  player_y?: number | null;
  open_bottom?: boolean;
}

/** Static geometry and per-building rules of one stage of a layout (harvest_sim.Field). */
export class Field {
  readonly L: Bld[];
  readonly n: number;
  readonly stage: boolean[];
  readonly fps: number;
  readonly frame_jitter: number;
  minx: number; maxx: number; miny: number; maxy: number;
  player_y: number;
  oob_top: number; oob_left: number; oob_right: number;
  bottom_top: number;
  /** tile key -> shape (layout index or WALL; the bottom wall is the plane y = bottom_top). */
  cells = new Map<number, number>();
  /** tile key -> a circle building whose circle reaches into the cell from outside its footprint. */
  ov = new Map<number, number>();
  kind: Kind[];
  circ: ([number, number, number] | null)[];
  box: ([number, number, number, number] | null)[];
  res: (string | null)[];
  cap: number[];
  name: string[];
  wheat: number[] = [];
  /** tile key -> wheat indices whose pickup box is within reach of the cell. */
  wheatCells = new Map<number, number[]>();
  effect: (Effect | null)[];
  /** The effect once the scaffold / upgrade in progress completes during a harvest (harvest_sim.Field.effect1). */
  effect1: (Effect | null)[];
  /** Change of the town's worker speed multiplier when it completes (a Road Keeper). */
  rk1: number[];
  bpNeed: number[];
  bpState: number[];

  constructor(gd: GameData, layout: Bld[], tiles: Set<number>, town: Town, stage: boolean[] | null = null, opts: FieldOpts = {}) {
    this.fps = opts.fps ?? HARVEST_DEFAULTS.fps;
    this.frame_jitter = opts.frame_jitter ?? HARVEST_DEFAULTS.frame_jitter;
    this.L = layout;
    const n = layout.length;
    this.n = n;
    this.stage = stage ?? layout.map((b) => !b.planned);
    let minx = Infinity, maxx = -Infinity, miny = Infinity, maxy = -Infinity;
    for (const k of tiles) {
      minx = Math.min(minx, tx(k)); maxx = Math.max(maxx, tx(k));
      miny = Math.min(miny, ty(k)); maxy = Math.max(maxy, ty(k));
    }
    this.minx = minx; this.maxx = maxx; this.miny = miny; this.maxy = maxy;
    const py = opts.player_y ?? null;
    this.player_y = py === null ? (miny - 1) * TILE + 0.28125 : py;
    this.oob_top = maxy * TILE + 1.0;
    this.oob_left = (minx - 1) * TILE - 1.0;
    this.oob_right = maxx * TILE + 1.0;
    for (let x = minx - 1; x < maxx + 2; x++) {
      for (let y = miny - 1; y < maxy + 2; y++) if (!tiles.has(tkey(x, y))) this.cells.set(tkey(x, y), WALL);
    }
    // the bottom wall is the BottomCollider's face y = -0.5, tested as a plane (harvest_sim.Field)
    this.bottom_top = opts.open_bottom ? -1e300 : BOTTOM_Y;
    for (let x = minx - 1; x < maxx + 2; x++) if (tiles.has(tkey(x, miny))) this.cells.delete(tkey(x, miny - 1));
    this.kind = new Array(n).fill(null);
    this.circ = new Array(n).fill(null);
    this.box = new Array(n).fill(null);
    this.res = new Array(n).fill(null);
    this.cap = new Array(n).fill(0);
    this.name = layout.map((b) => `${b.type}#${b.id}`);
    this.effect = new Array(n).fill(null);
    this.effect1 = new Array(n).fill(null);
    this.rk1 = new Array(n).fill(0);
    this.bpNeed = new Array(n).fill(0);
    this.bpState = new Array(n).fill(0);
    const workers = new Map(town.buildings.map((sb) => [sb.id, sb.worker_char]));
    const staff = opts.staff ?? {};
    const houseOn = new Map<string, number>();
    const eopts: EconOpts = optsWith({ lookahead_levels: 0 });
    const levels = charLevels(town);
    const byId = new Map(town.buildings.map((sb) => [sb.id, sb]));
    /** The bounce effect of b as a built building at level lvl (null when it has none). */
    const effectAt = (b: Bld, lvl: number): Effect | null => {
      const rec = gd.buildings[b.type];
      if (b.type === "kGoldMine") {
        const who = workers.get(b.id) || staff[b.id];
        if (!who) return null;
        const ch = town.chars.find((c) => String(c.type) === String(who));
        const gdig = huBonus("kExtraGoldMined", (ch?.harvest_upgrades ?? {}).kExtraGoldMined ?? 0);
        return ["mine", at(rec.bonus_amt, lvl) as number, String(who), at(rec.bounce_limit, lvl) || 100, gdig];
      }
      if (rec.houses_char) {
        if (!houseOn.has(b.type)) {
          const { w: w_, tier } = houseAbility(gd, b.type, levels, eopts);
          houseOn.set(b.type, w_ >= 1 ? tier : 0);
        }
        const tier = houseOn.get(b.type)!;
        if (!tier) return null;
        const bonus = at(rec.bonus_amt, tier - 1) as number;
        const limit = at(rec.bounce_limit, tier - 1) as number;
        if (b.type === "kHauntedHouse") return ["haunt", bonus, limit];
        if (b.type === "kMonastery") return ["monk", bonus / 100.0, limit];
        if (b.type === "kBrickHouse") return ["fort", bonus, []];
      }
      return null;
    };
    layout.forEach((b, i) => {
      if (!this.stage[i]) return;
      const rec = gd.buildings[b.type];
      const res = RES_OF[b.type] ?? (rec.flags.includes("IsResource") ? rec.resource : null) ?? null;
      if (res) {
        this.res[i] = res;
        this.cap[i] = at(rec.capacity, b.lvl) || 0;
      }
      const [cx, cy] = centre(gd, b);
      const { w, h } = footprint(gd, b.type, b.rot);
      if (res === "kWheat") {
        this.kind[i] = "wheat";
        const hx = (w * WHEAT_BOX) / 2;
        const hy = (h * WHEAT_BOX) / 2;
        this.box[i] = [cx - hx, cy - hy, cx + hx, cy + hy];
        this.wheat.push(i);
        return;
      }
      if (rec.collider === 2) {
        this.kind[i] = "circ";
        this.circ[i] = [cx, cy, (rec.tile_size ?? [1, 1])[0] * HALF];
        for (const [x, y] of circleOverlayCells(gd, b, this.circ[i]!)) if (!this.ov.has(tkey(x, y))) this.ov.set(tkey(x, y), i);
      } else {
        this.kind[i] = "sq";
      }
      for (const [x, y] of cellsOf(gd, b)) this.cells.set(tkey(x, y), i);
      const st = b.state;
      if (st === "kScaffold" || st === "kUpgrading") {
        this.bpNeed[i] = bpLeft(gd, b, byId.get(b.id));
        this.bpState[i] = st === "kScaffold" ? 1 : 2;
        // BuildingInst.AddUpgradePts: on completion the state becomes kNormal (an upgrade also gains a level) and
        // CalculateBonuses runs at once (a Road Keeper speeds up the workers launched after it)
        const lvl1 = b.lvl + (st === "kUpgrading" ? 1 : 0);
        this.effect1[i] = effectAt(b, lvl1);
        if (b.type === ROAD_KEEPER) {
          const b0 = st === "kScaffold" ? 0 : (at(rec.bonus_amt, b.lvl) as number);
          this.rk1[i] = ((at(rec.bonus_amt, lvl1) as number) - b0) / 100.0;
        }
      }
      if (st === "kScaffold") return;
      this.effect[i] = effectAt(b, b.lvl);
    });
    for (const eff of [this.effect, this.effect1]) {
      eff.forEach((e, i) => {
        if (e && e[0] === "fort") {
          const tg: number[] = [];
          for (let j = 0; j < n; j++) if (j !== i && this.bpState[j] && inRange(gd, layout[i], layout[j])) tg.push(j);
          eff[i] = ["fort", e[1], tg];
        }
      });
    }
    for (const i of this.wheat) {
      const [x0, y0, x1, y1] = this.box[i]!;
      const r = 0.125 + 2.0;
      for (let x = Math.floor((x0 - r) / TILE + 0.5); x <= Math.floor((x1 + r) / TILE + 0.5); x++) {
        for (let y = Math.floor((y0 - r) / TILE + 0.5); y <= Math.floor((y1 + r) / TILE + 0.5); y++) {
          const k = tkey(x, y);
          let a = this.wheatCells.get(k);
          if (!a) this.wheatCells.set(k, (a = []));
          a.push(i);
        }
      }
    }
  }
}

// ---------------------------------------------------------------- crew

export interface Worker {
  char: string;
  speed_mult: number;
  pickup: number;
  upg: Record<string, number>;
  clock_bonus: number;
}

/** harvest_sim.crew_from_save: the workers a harvest sends, in launch order. */
export function crewFromSave(town: Town, exclude: Iterable<string> = [], order: readonly string[] | null = null): Worker[] {
  const chars = new Map(town.chars.map((c) => [String(c.type), c]));
  const bl = new Map(town.buildings.map((b) => [b.id, b]));
  const excl = new Set(exclude);
  const out: Worker[] = [];
  const seq = order && order.length ? order : (town.char_worker_order ?? []).map(String);
  for (const ct of seq) {
    const c = chars.get(ct);
    if (!c || !c.unlocked || excl.has(ct)) continue;
    const wb = c.state === "kWorking" && c.worker_building_id !== null ? bl.get(c.worker_building_id) : undefined;
    if (wb && EXCLUDED_WORKSTATIONS.includes(String(wb.type))) continue;
    const up = c.harvest_upgrades ?? {};
    out.push({
      char: ct,
      speed_mult: 1 + huBonus("kHarvestSpeed", up.kHarvestSpeed ?? 0) / 100.0,
      pickup: PICKUP + 0.5 * (up.kWheatRange ?? 0),
      upg: { ...up },
      clock_bonus: huBonus("kExtraHarvestLength", up.kExtraHarvestLength ?? 0),
    });
  }
  return out;
}

/**
 * (Watch Tower clock seconds, Road Keeper speed multiplier) of the buildings in the stage that are not scaffolds
 * (harvest_sim.town_bonuses; the Road Keeper's type is kCobbler).
 */
export function townBonuses(gd: GameData, layout: Bld[], stage: boolean[] | null = null): [number, number] {
  let clock = 0.0;
  let mult = 1.0;
  layout.forEach((b, i) => {
    if (stage && !stage[i]) return;
    if (b.state === "kScaffold") return;
    if (b.type === WATCH_TOWER) clock += at(gd.buildings[b.type].bonus_amt, b.lvl) as number;
    else if (b.type === ROAD_KEEPER) mult += (at(gd.buildings[b.type].bonus_amt, b.lvl) as number) / 100.0;
  });
  return [clock, mult];
}

// ---------------------------------------------------------------- packed harvest

export interface Pack {
  gx0: number; gy0: number; gw: number; gh: number;
  grid: Int32Array;
  n: number;
  kind: Int32Array;
  cx: Float64Array; cy: Float64Array; cr: Float64Array;
  bx0: Float64Array; by0: Float64Array; bx1: Float64Array; by1: Float64Array;
  res: Int32Array; held: Int32Array; bps: Int32Array; need: Int32Array;
  eff: Int32Array; ea: Float64Array; el: Int32Array; ex: Int32Array;
  eff1: Int32Array; ea1: Float64Array; el1: Int32Array; ex1: Int32Array; rk1: Float64Array;
  f_off: Int32Array; f_tg: Int32Array;
  /** per grid cell: a circle reaching into it from outside its footprint, or -1. */
  ov: Int32Array;
  w_off: Int32Array; w_idx: Int32Array;
  nw: number;
  w_speed: Float64Array; w_mult: Float64Array; town_mult: number; w_pick: Float64Array; w_fast: Int32Array; w_mast: Int32Array; w_build: Int32Array; w_pierce: Int32Array;
  clock0: number; dt: number; jit: number;
  bottom_top: number; player_y: number; top: number; left: number; right: number;
  chars: string[];
}

/** One effect into a pack's effect arrays (harvest_sim.pack put); returns an Iron Fortress's targets, else null. */
function putEffect(e: Effect, eff: Int32Array, ea: Float64Array, el: Int32Array, ex: Int32Array, i: number): number[] | null {
  eff[i] = EFF[e[0]];
  if (e[0] === "mine") {
    ea[i] = e[1]; el[i] = Math.trunc(e[3]); ex[i] = Math.trunc(e[4]);
  } else if (e[0] === "haunt") {
    ea[i] = 1 + e[1] / 100.0; el[i] = Math.trunc(e[2]);
  } else if (e[0] === "monk") {
    ea[i] = e[1]; el[i] = Math.trunc(e[2]);
  } else {
    ea[i] = e[1];
    return [...e[2]];
  }
  return null;
}

/** harvest_sim.pack. stock: layout index -> units (default: full). */
export function pack(field: Field, crew: Worker[], stock: Map<number, number> | null = null, clockExtra = 0.0, speedMult = 1.0): Pack {
  const gx0 = field.minx - 1;
  const gy0 = field.miny - 1;
  const gw = field.maxx - field.minx + 3;
  const gh = field.maxy - field.miny + 3;
  const grid = new Int32Array(gw * gh).fill(EMPTY);
  for (const [k, s] of field.cells) {
    const gx = tx(k) - gx0;
    const gy = ty(k) - gy0;
    if (gx >= 0 && gx < gw && gy >= 0 && gy < gh) grid[gy * gw + gx] = s;
  }
  const n = field.n;
  const P: Pack = {
    gx0, gy0, gw, gh, grid, n,
    kind: new Int32Array(n), cx: new Float64Array(n), cy: new Float64Array(n), cr: new Float64Array(n),
    bx0: new Float64Array(n), by0: new Float64Array(n), bx1: new Float64Array(n), by1: new Float64Array(n),
    res: new Int32Array(n), held: new Int32Array(n), bps: new Int32Array(n), need: new Int32Array(n),
    eff: new Int32Array(n), ea: new Float64Array(n), el: new Int32Array(n), ex: new Int32Array(n),
    eff1: new Int32Array(n), ea1: new Float64Array(n), el1: new Int32Array(n), ex1: new Int32Array(n),
    rk1: Float64Array.from(field.rk1),
    f_off: new Int32Array(n + 1), f_tg: new Int32Array(0), ov: new Int32Array(gw * gh).fill(-1), w_off: new Int32Array(gw * gh + 1), w_idx: new Int32Array(0),
    nw: crew.length, w_speed: new Float64Array(crew.length), w_mult: new Float64Array(crew.length),
    town_mult: speedMult, w_pick: new Float64Array(crew.length),
    w_fast: new Int32Array(crew.length * 5), w_mast: new Int32Array(crew.length * 5), w_build: new Int32Array(crew.length),
    w_pierce: new Int32Array(crew.length * 5),
    clock0: 0, dt: 1.0 / field.fps, jit: field.frame_jitter || 0, bottom_top: field.bottom_top, player_y: field.player_y,
    top: field.oob_top, left: field.oob_left, right: field.oob_right, chars: crew.map((w) => w.char),
  };
  for (const [k, i] of field.ov) {
    const gx = tx(k) - gx0, gy = ty(k) - gy0;
    if (gx >= 0 && gx < gw && gy >= 0 && gy < gh) P.ov[gy * gw + gx] = i;
  }
  const ftg: number[] = [];
  for (let i = 0; i < n; i++) {
    const k = field.kind[i];
    P.kind[i] = k === null ? 0 : k === "sq" ? 1 : k === "circ" ? 2 : 3;
    if (k === "circ") [P.cx[i], P.cy[i], P.cr[i]] = field.circ[i]!;
    if (k === "wheat") [P.bx0[i], P.by0[i], P.bx1[i], P.by1[i]] = field.box[i]!;
    const r = field.res[i];
    if (r) {
      P.res[i] = RCODE[r] ?? 0;
      P.held[i] = stock === null || !stock.has(i) ? field.cap[i] : Math.max(0, Math.trunc(stock.get(i)!));
    }
    P.bps[i] = field.bpState[i];
    P.need[i] = field.bpNeed[i];
    let tg: number[] | null = null;
    const e = field.effect[i];
    if (e) tg = putEffect(e, P.eff, P.ea, P.el, P.ex, i);
    const e1 = field.effect1[i];
    if (e1) {
      const tg1 = putEffect(e1, P.eff1, P.ea1, P.el1, P.ex1, i);
      if (tg === null) tg = tg1; // a fort's targets do not depend on its level
    }
    if (tg) ftg.push(...tg);
    P.f_off[i + 1] = ftg.length;
  }
  P.f_tg = Int32Array.from(ftg);
  const widx: number[] = [];
  for (let gy = 0; gy < gh; gy++) {
    for (let gx = 0; gx < gw; gx++) {
      const a = field.wheatCells.get(tkey(gx + gx0, gy + gy0));
      if (a) widx.push(...[...a].sort((p, q) => p - q));
      P.w_off[gy * gw + gx + 1] = widx.length;
    }
  }
  P.w_idx = Int32Array.from(widx);
  let clockSum = 0;
  crew.forEach((w, q) => {
    const up = w.upg;
    P.w_speed[q] = BASE_SPEED * speedMult * w.speed_mult;
    P.w_mult[q] = w.speed_mult;
    P.w_pick[q] = w.pickup;
    for (let c = 1; c <= 4; c++) {
      const f = FASTER[RNAME[c]];
      P.w_fast[q * 5 + c] = huBonus(f, up[f] ?? 0) || 1;
      const m = MASTER[RNAME[c]];
      P.w_mast[q * 5 + c] = m ? (up[m] ?? 0) : 0;
    }
    P.w_build[q] = 1 + (up.kMoreBuildPts ?? 0);
    P.w_pierce[q * 5 + 2] = up[PIERCE.kWood] ? 1 : 0;
    P.w_pierce[q * 5 + 3] = up[PIERCE.kStone] ? 1 : 0;
    clockSum += CLOCK_PER_WORKER + w.clock_bonus;
  });
  P.clock0 = BASE_CLOCK + clockExtra + clockSum;
  return P;
}

/** harvest_sim.wheat_region: grid indices (pack frame) whose pickup lookup lists a wheat field with this pickup box. */
export function wheatRegion(box: [number, number, number, number], gx0: number, gy0: number, gw: number, gh: number): number[] {
  const [x0, y0, x1, y1] = box;
  const r = 0.125 + 2.0;
  const out: number[] = [];
  for (let x = Math.floor((x0 - r) / TILE + 0.5); x <= Math.floor((x1 + r) / TILE + 0.5); x++) {
    for (let y = Math.floor((y0 - r) / TILE + 0.5); y <= Math.floor((y1 + r) / TILE + 0.5); y++) {
      const gx = x - gx0, gy = y - gy0;
      if (gx >= 0 && gx < gw && gy >= 0 && gy < gh) out.push(gy * gw + gx);
    }
  }
  return out;
}

const wheatBox = (gd: GameData, b: Bld): [number, number, number, number] => {
  const [cx, cy] = centre(gd, b);
  const { w, h } = footprint(gd, b.type, b.rot);
  const hx = (w * WHEAT_BOX) / 2;
  const hy = (h * WHEAT_BOX) / 2;
  return [cx - hx, cy - hy, cx + hx, cy + hy];
};

/**
 * harvest_sim.PackBuilder: pack(new Field(L, ...), crew, null, clockExtra, speedMult) for the same buildings at other
 * positions without a new Field: the grid, circle centres, wheat boxes and lists and Iron Fortress targets are redone,
 * everything else is shared with the first pack.
 */
export class PackBuilder {
  readonly P0: Pack;
  private readonly baseGrid: Int32Array;
  private readonly solid: number[];
  private readonly circ: number[];
  /** circle buildings whose circle reaches other cells (partialCircle). */
  readonly ovb: number[];
  private readonly ovMemo = new Map<string, number[]>();
  private readonly wheat: number[];
  private readonly forts: number[];
  private readonly bpTargets: number[];
  private readonly cellMemo = new Map<string, Int32Array>();
  private readonly wregMemo = new Map<string, number[]>();

  constructor(private readonly gd: GameData, readonly field: Field, crew: Worker[], clockExtra = 0.0, speedMult = 1.0) {
    const P0 = pack(field, crew, null, clockExtra, speedMult);
    this.P0 = P0;
    this.baseGrid = new Int32Array(P0.gw * P0.gh).fill(EMPTY);
    for (const [k, sh] of field.cells) {
      const gx = tx(k) - P0.gx0, gy = ty(k) - P0.gy0;
      if (sh < 0 && gx >= 0 && gx < P0.gw && gy >= 0 && gy < P0.gh) this.baseGrid[gy * P0.gw + gx] = sh;
    }
    const idx = [...Array(field.n).keys()];
    this.solid = idx.filter((i) => field.kind[i] === "sq" || field.kind[i] === "circ");
    this.circ = idx.filter((i) => field.kind[i] === "circ");
    this.ovb = this.circ.filter((i) => partialCircle(gd, field.L[i].type));
    this.wheat = [...field.wheat];
    this.forts = idx.filter((i) => field.effect[i]?.[0] === "fort" || field.effect1[i]?.[0] === "fort");
    this.bpTargets = idx.filter((j) => field.bpState[j]);
  }

  private cells(b: Bld): Int32Array {
    const key = `${b.type}|${b.x}|${b.y}|${b.rot}`;
    let r = this.cellMemo.get(key);
    if (!r) {
      const P0 = this.P0;
      const out: number[] = [];
      for (const [x, y] of cellsOf(this.gd, b)) {
        const gx = x - P0.gx0, gy = y - P0.gy0;
        if (gx >= 0 && gx < P0.gw && gy >= 0 && gy < P0.gh) out.push(gy * P0.gw + gx);
      }
      r = Int32Array.from(out);
      this.cellMemo.set(key, r);
    }
    return r;
  }

  /** Pack grid indices of circleOverlayCells(b). */
  overlayOf(b: Bld): number[] {
    const key = `${b.type}|${b.x}|${b.y}|${b.rot}`;
    let r = this.ovMemo.get(key);
    if (!r) {
      const P0 = this.P0;
      const [cx, cy] = centre(this.gd, b);
      r = [];
      for (const [x, y] of circleOverlayCells(this.gd, b, [cx, cy, (this.gd.buildings[b.type].tile_size ?? [1, 1])[0] * HALF])) {
        const gx = x - P0.gx0, gy = y - P0.gy0;
        if (gx >= 0 && gx < P0.gw && gy >= 0 && gy < P0.gh) r.push(gy * P0.gw + gx);
      }
      this.ovMemo.set(key, r);
    }
    return r;
  }

  /** Pack grid indices whose pickup lookup lists wheat field b. */
  wheatCellsOf(b: Bld): number[] {
    const key = `${b.type}|${b.x}|${b.y}|${b.rot}`;
    let r = this.wregMemo.get(key);
    if (!r) {
      const P0 = this.P0;
      r = wheatRegion(wheatBox(this.gd, b), P0.gx0, P0.gy0, P0.gw, P0.gh);
      this.wregMemo.set(key, r);
    }
    return r;
  }

  build(L: Bld[]): Pack {
    const P0 = this.P0;
    const P: Pack = { ...P0 };
    const grid = Int32Array.from(this.baseGrid);
    for (const i of this.solid) for (const c of this.cells(L[i])) grid[c] = i;
    P.grid = grid;
    if (this.ovb.length) {
      const ov = new Int32Array(P0.gw * P0.gh).fill(-1);
      for (const i of this.ovb) for (const q of this.overlayOf(L[i])) if (ov[q] < 0) ov[q] = i;
      P.ov = ov;
    }
    if (this.circ.length) {
      P.cx = Float64Array.from(P0.cx);
      P.cy = Float64Array.from(P0.cy);
      for (const i of this.circ) [P.cx[i], P.cy[i]] = centre(this.gd, L[i]);
    }
    if (this.wheat.length) {
      P.bx0 = Float64Array.from(P0.bx0); P.by0 = Float64Array.from(P0.by0);
      P.bx1 = Float64Array.from(P0.bx1); P.by1 = Float64Array.from(P0.by1);
      const lists = new Map<number, number[]>();
      for (const i of this.wheat) {
        [P.bx0[i], P.by0[i], P.bx1[i], P.by1[i]] = wheatBox(this.gd, L[i]);
        for (const c of this.wheatCellsOf(L[i])) {
          let a = lists.get(c);
          if (!a) lists.set(c, (a = []));
          a.push(i);
        }
      }
      const N = P0.gw * P0.gh;
      const wOff = new Int32Array(N + 1);
      const widx: number[] = [];
      for (let c = 0; c < N; c++) {
        const a = lists.get(c);
        if (a) widx.push(...a);
        wOff[c + 1] = widx.length;
      }
      P.w_off = wOff;
      P.w_idx = Int32Array.from(widx);
    }
    if (this.forts.length) {
      const fOff = new Int32Array(P0.n + 1);
      const ftg: number[] = [];
      for (let i = 0; i < P0.n; i++) {
        if (this.forts.includes(i)) for (const j of this.bpTargets) if (j !== i && inRange(this.gd, L[i], L[j])) ftg.push(j);
        fOff[i + 1] = ftg.length;
      }
      P.f_off = fOff;
      P.f_tg = Int32Array.from(ftg);
    }
    return P;
  }
}

/**
 * harvest_sim.StockDraws: sampleStock(params, new PyRandom(seed * 1000 + k + 1)) for run k with the draws kept, and the
 * stock as ensembleStock sets it (held(params, k, base): base = the pack's own held).
 */
export class StockDraws {
  private readonly u = new Map<number, number[]>();
  constructor(readonly seed = 0) {}

  private draws(k: number, need: number): number[] {
    let u = this.u.get(k);
    if (!u || u.length < need) {
      const rnd = new PyRandom(this.seed * 1000 + k + 1);
      u = Array.from({ length: Math.max(need, 64) }, () => rnd.random());
      this.u.set(k, u);
    }
    return u;
  }

  held(params: StockParams, k: number, base: Int32Array): Int32Array {
    const out = Int32Array.from(base);
    const u = this.draws(k, params.length);
    let j = 0;
    for (const [i, cap, g, f] of params) {
      let v: number;
      if (!f) v = Math.trunc(cap) === cap ? cap : Math.trunc(cap + u[j++]);
      else v = Math.min(cap, Math.trunc((g * u[j++]) / f));
      out[i] = Math.max(0, Math.trunc(v));
    }
    return out;
  }
}

const M64 = (1n << 64n) - 1n;

/** One harvest's raw result (run_py's tuple). */
export interface RunResult {
  bounces: Int32Array;
  took: Int32Array;
  bp: Int32Array;
  gold: number;
  wallBounces: number;
  duration: number;
  ends: Float64Array;
  /** Per worker [x, y, t] points (bounces, launch, end) when traced. */
  paths: [number, number, number][][] | null;
  wb: Int32Array;
  wt: Int32Array;
}

/**
 * What one harvest read (harvest_sim run_py/run_c `seen`): grid cells its raycasts examined, grid cells its wheat pickup
 * looked up, and layout indices whose state it read. Flags, one byte per cell / building (src/fastscore.ts reuses a
 * run when a layout change touches none of them).
 */
export interface Seen {
  ray: Uint8Array;
  pick: Uint8Array;
  shape: Uint8Array;
}

export const newSeen = (P: Pack): Seen => ({
  ray: new Uint8Array(P.gw * P.gh), pick: new Uint8Array(P.gw * P.gh), shape: new Uint8Array(Math.max(P.n, 1)),
});

/** One timed event of a traced harvest, for the replay: [t, worker, shape index (walls < 0), kind, amount]. Kind 0 is a
 *  bounce (amount: speed after it), 1 units taken, 2 build points, 3 Gold Mine gold. Recorded only when `events` is
 *  passed; the loop itself is unchanged. */
export type RunEvent = [number, number, number, 0 | 1 | 2 | 3, number];

/** How many single harvests `run` has simulated in this thread (for the search's live progress; never reset, so read
 *  it as a difference). */
export const simCount = { harvests: 0 };

/** harvest_sim.run_py: the harvest loop on a Pack (bit-identical with Python and harvest_core.c). */
export function run(P: Pack, lx: number, ax: number, ay: number, seed = 0, trace = false, held0: Int32Array | null = null,
  seen: Seen | null = null, events: RunEvent[] | null = null, at: [number, number, number, number, number][] | null = null): RunResult {
  simCount.harvests++;
  const n = P.n;
  const sRay = seen?.ray, sPick = seen?.pick, sShape = seen?.shape;
  const { gx0, gy0, gw, gh, grid, kind, res } = P;
  const ovl = P.ov;
  const held = Int32Array.from(held0 ?? P.held);
  const alive = new Uint8Array(n);
  for (let i = 0; i < n; i++) alive[i] = (kind[i] === 1 || kind[i] === 2) && (res[i] === 0 || held[i] > 0) ? 1 : 0;
  const need = Int32Array.from(P.need);
  const bst = Int32Array.from(P.bps); // scaffold / upgrade state now (0 once complete)
  const done = new Uint8Array(n); // completed during this harvest: its effect is now eff1 / ea1 / el1 / ex1
  let townMult = P.town_mult;
  let rkOn = false; // a Road Keeper completed: later launches use BASE_SPEED x townMult x w_mult
  /** BuildingInst.AddUpgradePts reached the target: kNormal (same collider), level up, CalculateBonuses. */
  const complete = (j: number): void => {
    bst[j] = 0;
    done[j] = 1;
    if (P.rk1[j] !== 0.0) {
      townMult = townMult + P.rk1[j];
      rkOn = true;
    }
  };
  const bounces = new Int32Array(n);
  const took = new Int32Array(n);
  const bp = new Int32Array(n);
  let gold = 0;
  let wallb = 0;
  let rng = BigInt.asUintN(64, BigInt(seed));
  let frs = BigInt.asUintN(64, BigInt(seed) ^ FRAME_SALT); // frame-time stream (P.jit > 0)
  const jit = P.jit;
  let clock = P.clock0;
  const dt0 = P.dt;
  const an = Math.sqrt(ax * ax + ay * ay);
  ax = ax / an;
  ay = ay / an;
  const nw = P.nw;
  const mastN = new Int32Array(nw * 5);
  // balls (in launch order; a removed ball is spliced out, keeping the order)
  const bx: number[] = [], by: number[] = [], bdx: number[] = [], bdy: number[] = [], bsp: number[] = [];
  const bflag: number[] = [], bw: number[] = [];
  const btouch: number[][] = [];
  const ends = new Float64Array(nw);
  const wb = new Int32Array(nw);
  const wt = new Int32Array(nw * 5);
  const paths: [number, number, number][][] | null = trace ? Array.from({ length: nw }, () => []) : null;
  let t = 0.0;
  let nxt = 0;
  let last = -999.0;
  const bt = P.bottom_top;
  const { cx: Pcx, cy: Pcy, cr: Pcr, w_off, w_idx, bx0, by0, bx1, by1 } = P;
  for (;;) {
    // TimeMgr.MyUpdate: a frame faster than 60 fps runs one fixed update with that frame's own delta
    let dt = dt0;
    if (jit > 0) {
      frs = (frs + 0x9E3779B97F4A7C15n) & M64;
      let z = frs;
      z = ((z ^ (z >> 30n)) * 0xBF58476D1CE4E5B9n) & M64;
      z = ((z ^ (z >> 27n)) * 0x94D049BB133111EBn) & M64;
      z = z ^ (z >> 31n);
      dt = dt0 * (1.0 + jit * (Number(z >> 11n) * 1.1102230246251565e-16 * 2.0 - 1.0));
    }
    if (nxt < nw && t - last >= LAUNCH_GAP) {
      bx.push(lx); by.push(P.player_y); bdx.push(ax); bdy.push(ay); bsp.push(rkOn ? BASE_SPEED * townMult * P.w_mult[nxt] : P.w_speed[nxt]);
      bflag.push(0); btouch.push([]); bw.push(nxt);
      if (paths) paths[nxt].push([lx, P.player_y, t]);
      last = t;
      nxt++;
    }
    let k = 0;
    while (k < bx.length) {
      const wi = bw[k];
      let dist = bsp[k] * dt;
      let sub = 0;
      let removed = false;
      while (dist > 0 && sub < MAX_SUBSTEPS) {
        const x = bx[k], y = by[k], dx = bdx[k], dy = bdy[k];
        const tx_ = x + dx * dist;
        const ty_ = y + dy * dist;
        // ---- raycast (grid DDA)
        let hitS = EMPTY;
        let th = 0.0, hnx = 0.0, hny = 0.0;
        let cx = Math.floor(x / TILE + 0.5);
        let cy = Math.floor(y / TILE + 0.5);
        let sx: number, tmx: number, tdx: number, sy: number, tmy: number, tdy: number;
        if (dx > 0) { sx = 1; tmx = ((cx + 0.5) * TILE - x) / dx; tdx = TILE / dx; }
        else if (dx < 0) { sx = -1; tmx = ((cx - 0.5) * TILE - x) / dx; tdx = -TILE / dx; }
        else { sx = 0; tmx = 1e300; tdx = 1e300; }
        if (dy > 0) { sy = 1; tmy = ((cy + 0.5) * TILE - y) / dy; tdy = TILE / dy; }
        else if (dy < 0) { sy = -1; tmy = ((cy - 0.5) * TILE - y) / dy; tdy = -TILE / dy; }
        else { sy = 0; tmy = 1e300; tdy = 1e300; }
        let tIn = 0.0;
        let axis = 0;
        let first = true;
        const skipb = y < bt;
        while (tIn <= dist) {
          const gx = cx - gx0, gy = cy - gy0;
          let s: number;
          let o = -1;
          if (gx >= 0 && gx < gw && gy >= 0 && gy < gh) {
            s = grid[gy * gw + gx];
            o = ovl[gy * gw + gx];
            if (sRay) {
              sRay[gy * gw + gx] = 1;
              if (s >= 0) sShape![s] = 1;
              if (o >= 0) sShape![o] = 1;
            }
          } else s = WALL;
          let found = false;
          const tOut = tmx < tmy ? tmx : tmy;
          if (s !== EMPTY && (s < 0 || alive[s])) {
            if (s >= 0 && kind[s] === 2) {
              const ox = x - Pcx[s];
              const oy = y - Pcy[s];
              const r = Pcr[s];
              const bq = ox * dx + oy * dy;
              const cq = ox * ox + oy * oy - r * r;
              const disc = bq * bq - cq;
              if (disc >= 0) {
                const tt = -bq - Math.sqrt(disc);
                if (tt >= 0 && tt >= tIn - 1e-9 && tt <= tOut && tt <= dist) {
                  hitS = s; th = tt;
                  hnx = (x + dx * tt - Pcx[s]) / r;
                  hny = (y + dy * tt - Pcy[s]) / r;
                  found = true;
                }
              }
            } else if (!first) {
              hitS = s; th = tIn;
              if (axis === 1) { hnx = -sx; hny = 0.0; } else { hnx = 0.0; hny = -sy; }
              found = true;
            }
          }
          if (o >= 0 && o !== s && alive[o]) {
            // a circle reaching into this cell from outside its footprint
            const ox = x - Pcx[o];
            const oy = y - Pcy[o];
            const r = Pcr[o];
            const bq = ox * dx + oy * dy;
            const cq = ox * ox + oy * oy - r * r;
            const disc = bq * bq - cq;
            if (disc >= 0) {
              const tt = -bq - Math.sqrt(disc);
              if (tt >= 0 && tt >= tIn - 1e-9 && tt <= tOut && tt <= dist && (!found || tt < th)) {
                hitS = o; th = tt;
                hnx = (x + dx * tt - Pcx[o]) / r;
                hny = (y + dy * tt - Pcy[o]) / r;
                found = true;
              }
            }
          }
          if (found) break;
          first = false;
          if (tmx < tmy) { tIn = tmx; tmx += tdx; cx += sx; axis = 1; }
          else { tIn = tmy; tmy += tdy; cy += sy; axis = 2; }
        }
        // ---- the bottom wall: the plane y = bt, unless the ray starts below it (inside the collider)
        if (!skipb && dy < 0) {
          const tb = (bt - y) / dy;
          if (tb <= dist && (hitS === EMPTY || tb < th)) { hitS = BOTTOM; th = tb; hnx = 0.0; hny = 1.0; }
        }
        // ---- hit handling
        let nx_: number, ny_: number;
        if (hitS === EMPTY) {
          nx_ = tx_; ny_ = ty_;
          dist = 0.0;
        } else {
          const s = hitS;
          let bounce = true;
          wb[wi]++;
          if (s < 0) {
            wallb++;
          } else {
            const rc = res[s];
            if (rc) {
              if (held[s] > 0) {
                let amt = P.w_fast[wi * 5 + rc];
                if (amt > held[s]) amt = held[s];
                held[s] -= amt;
                took[s] += amt;
                if (events) events.push([t, wi, s, 1, amt]);
                wt[wi * 5 + rc] += amt;
                const ml = P.w_mast[wi * 5 + rc];
                if (ml && mastN[wi * 5 + rc] < MASTER_MAX) {
                  mastN[wi * 5 + rc]++;
                  clock += MASTER_SECS * ml;
                }
                if (held[s] <= 0) alive[s] = 0;
              }
              if (P.w_pierce[wi * 5 + rc]) bounce = false;
            } else {
              // GetHitByWorker: an upgrade takes its points, then its effect (at the new level once complete); a
              // scaffold only takes its points and is an ordinary building from the next hit on
              const st = bst[s];
              if (st) {
                let add = P.w_build[wi];
                if (add > need[s]) add = need[s];
                need[s] -= add;
                bp[s] += add;
                if (events) events.push([t, wi, s, 2, add]);
                if (need[s] <= 0) complete(s);
              }
              const d = done[s];
              const e = d ? P.eff1[s] : P.eff[s];
              const ea_ = d ? P.ea1[s] : P.ea[s];
              const el_ = d ? P.el1[s] : P.el[s];
              const ex_ = d ? P.ex1[s] : P.ex[s];
              if (e && st !== 1) {
                if (e === 1) {
                  if (bounces[s] < el_) {
                    rng = (rng + 0x9E3779B97F4A7C15n) & M64;
                    let z = rng;
                    z = ((z ^ (z >> 30n)) * 0xBF58476D1CE4E5B9n) & M64;
                    z = ((z ^ (z >> 27n)) * 0x94D049BB133111EBn) & M64;
                    z = z ^ (z >> 31n);
                    const g = 1 + Number(z % BigInt(Math.trunc(ea_))) + ex_;
                    gold += g;
                    if (events) events.push([t, wi, s, 3, g]);
                  }
                } else if (e === 2) {
                  if (bounces[s] < el_) bsp[k] = bsp[k] * ea_;
                } else if (e === 3) {
                  if (bounces[s] < el_) clock += ea_;
                } else {
                  const a_ = Math.trunc(ea_);
                  for (let q = P.f_off[s]; q < P.f_off[s + 1]; q++) {
                    const j = P.f_tg[q];
                    if (bst[j]) {
                      const add = a_ < need[j] ? a_ : need[j];
                      need[j] -= add;
                      bp[j] += add;
                      if (events) events.push([t, wi, j, 2, add]);
                      if (need[j] <= 0) complete(j);
                    }
                  }
                }
              }
            }
            bounces[s]++;
          }
          if (!bounce) {
            nx_ = tx_; ny_ = ty_;
            dist = 0.0;
          } else {
            const hx = x + dx * th;
            const hy = y + dy * th;
            const d2 = dx * hnx + dy * hny;
            let rx = dx - 2 * d2 * hnx;
            let ry = dy - 2 * d2 * hny;
            const rn = Math.sqrt(rx * rx + ry * ry);
            rx = rx / rn;
            ry = ry / rn;
            bdx[k] = rx;
            bdy[k] = ry;
            nx_ = hx + rx * SKIN;
            ny_ = hy + ry * SKIN;
            const ex_ = nx_ - x, ey_ = ny_ - y;
            dist -= Math.sqrt(ex_ * ex_ + ey_ * ey_);
            const sp = bsp[k] + ACCEL;
            bsp[k] = sp < MAX_SPEED ? sp : MAX_SPEED;
            bflag[k] = 1;
          }
        }
        // ---- bounds (only while moving down)
        if (bdy[k] < 0 && (ny_ < P.player_y || ny_ > P.top || nx_ < P.left || nx_ > P.right)) {
          removed = true;
          ends[wi] = -t - 1e-9;
          if (paths) paths[wi].push([nx_, ny_, t]);
          break;
        }
        // ---- wheat pickup at the position before this sub-step
        const gx = Math.floor(x / TILE + 0.5) - gx0;
        const gy = Math.floor(y / TILE + 0.5) - gy0;
        const ci = gx >= 0 && gx < gw && gy >= 0 && gy < gh ? gy * gw + gx : -1;
        const lo = ci >= 0 ? w_off[ci] : 0;
        const hi = ci >= 0 ? w_off[ci + 1] : 0;
        if (sPick && ci >= 0) {
          sPick[ci] = 1;
          for (let q = lo; q < hi; q++) sShape![w_idx[q]] = 1;
        }
        if (lo < hi || btouch[k].length) {
          const pr = P.w_pick[wi];
          const now: number[] = [];
          for (let q = lo; q < hi; q++) {
            const i = w_idx[q];
            const qx = x < bx0[i] ? bx0[i] : x > bx1[i] ? bx1[i] : x;
            const qy = y < by0[i] ? by0[i] : y > by1[i] ? by1[i] : y;
            if ((x - qx) * (x - qx) + (y - qy) * (y - qy) <= pr * pr) now.push(i);
          }
          const old = btouch[k];
          for (const i of now) {
            if (!old.includes(i) || bflag[k]) {
              bounces[i]++;
              if (held[i] > 0) {
                let amt = P.w_fast[wi * 5 + 1];
                if (amt > held[i]) amt = held[i];
                held[i] -= amt;
                took[i] += amt;
                if (events) events.push([t, wi, i, 1, amt]);
                wt[wi * 5 + 1] += amt;
                const ml = P.w_mast[wi * 5 + 1];
                if (ml && mastN[wi * 5 + 1] < MASTER_MAX) {
                  mastN[wi * 5 + 1]++;
                  clock += MASTER_SECS * ml;
                }
              }
              bflag[k] = 0;
            }
          }
          btouch[k] = now;
        }
        bx[k] = nx_;
        by[k] = ny_;
        if (paths && hitS !== EMPTY) paths[wi].push([nx_, ny_, t]);
        if (events && hitS !== EMPTY) events.push([t, wi, hitS, 0, bsp[k]]);
        if (at && hitS !== EMPTY) at.push([t, wi, hitS, nx_, ny_]); // run_py's log ("at", t, wi, hit_s, nx_, ny_): the pocket check
        sub++;
      }
      if (removed) {
        for (const arr of [bx, by, bdx, bdy, bsp, bflag, bw] as number[][]) arr.splice(k, 1);
        btouch.splice(k, 1);
      } else {
        k++;
      }
    }
    t += dt;
    clock -= dt;
    if (clock <= 0) {
      for (let q = 0; q < bx.length; q++) {
        ends[bw[q]] = t;
        if (paths) paths[bw[q]].push([bx[q], by[q], t]);
      }
      break;
    }
    if (nxt >= nw && !bx.length) break;
  }
  return { bounces, took, bp, gold, wallBounces: wallb, duration: t, ends, paths, wb, wt };
}

// ---------------------------------------------------------------- launches

/** A launch: world x and aim vector (x right, y up); the worker order is carried separately. */
export type LaunchXY = [number, [number, number]];

export interface AimSpec {
  deg: number;
  x: number;
  dist: "uniform" | "normal";
}

/** harvest_sim.AIM_MODES: scripted (the helper aims) and human (a player aiming by eye). */
export const AIM_MODES: Record<"human" | "scripted", AimSpec> = {
  // the helper's measured error: the first live scripted harvest (2 Dec) landed 0.000 tile and 0.24 degrees off
  scripted: { deg: 0.3, x: 0.03 * TILE, dist: "uniform" },
  human: { deg: 6.0, x: 0.5 * TILE, dist: "uniform" },
};

export function aimSpec(aim: "human" | "scripted" | Partial<AimSpec> | null | undefined): AimSpec {
  if (typeof aim === "string") return { ...AIM_MODES[aim] };
  return { ...AIM_MODES.human, ...(aim ?? {}) };
}

/** harvest_sim.jitter_launches: the launch itself, then uniform within +-jx units and +-jdeg degrees. */
export function jitterLaunches(launch: LaunchXY, runs: number, seed = 0, jx: number | null = null, jdeg: number | null = null): LaunchXY[] {
  const jx_ = jx ?? HARVEST_DEFAULTS.jitter_x;
  const jd = jdeg ?? HARVEST_DEFAULTS.jitter_deg;
  const rnd = new PyRandom(seed * 7919 + 17);
  const [x, [ax, ay]] = launch;
  const a0 = atan2(ay, ax);
  const out: LaunchXY[] = [launch];
  for (let q = 0; q < runs - 1; q++) {
    const a = a0 + radians(rnd.uniform(-jd, jd));
    out.push([x + rnd.uniform(-jx_, jx_), [cos(a), sin(a)]]);
  }
  return out;
}

/** statistics.NormalDist().inv_cdf (Wichura AS241, as CPython). */
export function normInvCdf(p: number): number {
  const q = p - 0.5;
  let num: number, den: number, r: number;
  if (Math.abs(q) <= 0.425) {
    r = 0.180625 - q * q;
    num = (((((((2.5090809287301226727e+3 * r + 3.3430575583588128105e+4) * r + 6.7265770927008700853e+4) * r
      + 4.5921953931549871457e+4) * r + 1.3731693765509461125e+4) * r + 1.9715909503065514427e+3) * r
      + 1.3314166789178437745e+2) * r + 3.3871328727963666080e+0) * q;
    den = (((((((5.2264952788528545610e+3 * r + 2.8729085735721942674e+4) * r + 3.9307895800092710610e+4) * r
      + 2.1213794301586595867e+4) * r + 5.3941960214247511077e+3) * r + 6.8718700749205790830e+2) * r
      + 4.2313330701600911252e+1) * r + 1.0);
    return 0 + (num / den) * 1;
  }
  r = q <= 0.0 ? p : 1.0 - p;
  r = Math.sqrt(-Math.log(r));
  if (r <= 5.0) {
    r = r - 1.6;
    num = (((((((7.74545014278341407640e-4 * r + 2.27238449892691845833e-2) * r + 2.41780725177450611770e-1) * r
      + 1.27045825245236838258e+0) * r + 3.64784832476320460504e+0) * r + 5.76949722146069140550e+0) * r
      + 4.63033784615654529590e+0) * r + 1.42343711074968357734e+0);
    den = (((((((1.05075007164441684324e-9 * r + 5.47593808499534494600e-4) * r + 1.51986665636164571966e-2) * r
      + 1.48103976427480074590e-1) * r + 6.89767334985100004550e-1) * r + 1.67638483018380384940e+0) * r
      + 2.05319162663775882187e+0) * r + 1.0);
  } else {
    r = r - 5.0;
    num = (((((((2.01033439929228813265e-7 * r + 2.71155556874348757815e-5) * r + 1.24266094738807843860e-3) * r
      + 2.65321895265761230930e-2) * r + 2.96560571828504891230e-1) * r + 1.78482653991729133580e+0) * r
      + 5.46378491116411436990e+0) * r + 6.65790464350110377720e+0);
    den = (((((((2.04426310338993978564e-15 * r + 1.42151175831644588870e-7) * r + 1.84631831751005468180e-5) * r
      + 7.86869131145613259100e-4) * r + 1.48753612908506148525e-2) * r + 1.36929880922735805310e-1) * r
      + 5.99832206555887937690e-1) * r + 1.0);
  }
  let x = num / den;
  if (q < 0.0) x = -x;
  return 0 + x * 1;
}

/**
 * harvest_sim.aim_launches: `runs` launches around `launch` as the aim spec says. stratified (the search): angle
 * offsets at the mid-points of equal strata, x offsets in seeded shuffled strata; else independent draws.
 */
export function aimLaunches(launch: LaunchXY, runs: number, aim: "human" | "scripted" | Partial<AimSpec> = "human", seed = 0,
  stratified = true): LaunchXY[] {
  const s = aimSpec(aim);
  const rnd = new PyRandom(seed * 7919 + 29);
  const [x, [ax, ay]] = launch;
  const a0 = atan2(ay, ax);
  let us: number[], vs: number[];
  if (stratified) {
    us = Array.from({ length: runs }, (_, k) => (k + 0.5) / runs);
    vs = us.slice();
    rnd.shuffle(vs);
  } else {
    us = Array.from({ length: runs }, () => rnd.random());
    vs = Array.from({ length: runs }, () => rnd.random());
  }
  const out: LaunchXY[] = [];
  for (let k = 0; k < runs; k++) {
    const u = us[k], v = vs[k];
    const off = s.dist === "normal" ? s.deg * normInvCdf(Math.min(Math.max(u, 1e-9), 1 - 1e-9)) : s.deg * (2 * u - 1);
    const a = a0 + radians(off);
    out.push([x + s.x * (2 * v - 1), [cos(a), sin(a)]]);
  }
  return out;
}

// ---------------------------------------------------------------- stock

/** economy.evaluate's stock parameters per resource tile, in its tile order: [index, cap, regrowth/h, takes/h or 0]. */
export type StockParams = [number, number, number, number][];

/**
 * harvest_sim.sample_stock: units each tile holds at a harvest start (rnd null: the mean phase). A fractional stock cap
 * c of an undrained tile is rounded stochastically, trunc(c + u), so its mean over runs stays c.
 */
export function sampleStock(model: StockParams, rnd: PyRandom | null = null): Map<number, number> {
  const out = new Map<number, number>();
  for (const [i, cap, g, f] of model) {
    if (!f) out.set(i, Math.trunc(cap) === cap ? cap : Math.trunc(cap + (rnd === null ? 0.5 : rnd.random())));
    else {
      const u = rnd === null ? 0.5 : rnd.random();
      out.set(i, Math.min(cap, Math.trunc((g * u) / f)));
    }
  }
  return out;
}

/** harvest_sim.stock_from_save: what the tiles hold according to the save. */
export function stockFromSave(layout: Bld[], town: Town): Map<number, number> {
  const held = new Map(town.buildings.map((b) => [b.id, b.held_resources ?? {}]));
  const out = new Map<number, number>();
  layout.forEach((b, i) => {
    const r = RES_OF[b.type];
    if (r && held.has(b.id)) out.set(i, held.get(b.id)![r] ?? 0);
  });
  return out;
}

export interface Ensemble {
  /** Mean units per harvest by resource (insertion order as Python: first tile index that yielded it). */
  collected: Record<string, number>;
  bp: number;
  gold: number;
  bounces: number[];
  took: number[];
  bp_by: number[];
  runs: number;
  /** Per building, the share of the runs that bounced on it (wheat: touched it) at least once. */
  hit: number[];
}

/**
 * harvest_sim.ensemble_stock: packs once, then each run samples the tiles' stock (PyRandom(seed * 1000 + k + 1)) and
 * runs launch k (seed seed * 1000 + k). Means over the runs.
 */
export function ensembleStock(field: Field, crew: Worker[], launch: LaunchXY, stockParams: StockParams, runs = 8, seed = 0,
  clockExtra = 0.0, speedMult = 1.0, launches: LaunchXY[] | null = null, P0: Pack | null = null): Ensemble {
  const ls = launches ?? jitterLaunches(launch, runs, seed);
  const P = P0 ?? pack(field, crew, null, clockExtra, speedMult);
  const n = field.n;
  const results: RunCore[] = [];
  const held = new Int32Array(n);
  ls.forEach(([lx, [ax, ay]], k) => {
    const stock = sampleStock(stockParams, new PyRandom(seed * 1000 + k + 1));
    for (let i = 0; i < n; i++) held[i] = stock.has(i) ? Math.max(0, Math.trunc(stock.get(i)!)) : P.held[i];
    results.push(run(P, lx, ax, ay, seed * 1000 + k, false, held));
  });
  return aggregateRuns(field.res, n, results);
}

/** The parts of a run the ensemble means use. */
export interface RunCore {
  bounces: Int32Array;
  took: Int32Array;
  bp: Int32Array;
  gold: number;
}

/** harvest_sim.aggregate_runs: ensembleStock's means over runs, in the order given (bit-identical to a fresh ensemble). */
export function aggregateRuns(resOf: (string | null)[], n: number, results: RunCore[]): Ensemble {
  const accB = new Float64Array(n), accT = new Float64Array(n), accP = new Float64Array(n), accH = new Float64Array(n);
  let gold = 0.0;
  for (const r of results) {
    for (let i = 0; i < n; i++) {
      accB[i] += r.bounces[i];
      accT[i] += r.took[i];
      accP[i] += r.bp[i];
      if (r.bounces[i] > 0) accH[i] += 1;
    }
    gold += r.gold;
  }
  const m = results.length;
  const coll: Record<string, number> = {};
  for (let i = 0; i < n; i++) {
    if (accT[i]) {
      const res = resOf[i]!;
      coll[res] = (coll[res] ?? 0.0) + accT[i] / m;
    }
  }
  let bpSum = 0;
  for (let i = 0; i < n; i++) bpSum += accP[i];
  return {
    collected: coll, bp: bpSum / m, gold: gold / m, bounces: Array.from(accB, (v) => v / m),
    took: Array.from(accT, (v) => v / m), bp_by: Array.from(accP, (v) => v / m), runs: m,
    hit: Array.from(accH, (v) => v / m),
  };
}

// ---------------------------------------------------------------- first hits

/** harvest_sim.raycast_pack: (t, nx, ny, shape) of the first thing a ray from (x, y) hits, or null. */
export function raycastPack(P: Pick<Pack, "gx0" | "gy0" | "gw" | "gh" | "grid" | "ov" | "kind" | "cx" | "cy" | "cr" | "bottom_top">,
  alive: Uint8Array, x: number, y: number, dx: number, dy: number, dist: number): [number, number, number, number] | null {
  const h = dda(P, alive, x, y, dx, dy, dist);
  if (!(y < P.bottom_top) && dy < 0) {
    const tb = (P.bottom_top - y) / dy;
    if (tb <= dist && (h === null || tb < h[0])) return [tb, 0.0, 1.0, BOTTOM];
  }
  return h;
}

/** The grid part of raycastPack (buildings, circles reaching into other cells, walls): harvest_sim._dda. */
function dda(P: Pick<Pack, "gx0" | "gy0" | "gw" | "gh" | "grid" | "ov" | "kind" | "cx" | "cy" | "cr">, alive: Uint8Array,
  x: number, y: number, dx: number, dy: number, dist: number): [number, number, number, number] | null {
  let cx = Math.floor(x / TILE + 0.5);
  let cy = Math.floor(y / TILE + 0.5);
  const sx = dx > 0 ? 1 : dx < 0 ? -1 : 0;
  const sy = dy > 0 ? 1 : dy < 0 ? -1 : 0;
  let tmx = sx ? ((cx + 0.5 * sx) * TILE - x) / dx : 1e300;
  let tmy = sy ? ((cy + 0.5 * sy) * TILE - y) / dy : 1e300;
  const tdx = sx ? TILE / Math.abs(dx) : 1e300;
  const tdy = sy ? TILE / Math.abs(dy) : 1e300;
  let tIn = 0.0, axis = 0, first = true;
  const circ = (s: number, tOut: number): [number, number, number, number] | null => {
    const ox = x - P.cx[s], oy = y - P.cy[s], r = P.cr[s];
    const bq = ox * dx + oy * dy;
    const disc = bq * bq - (ox * ox + oy * oy - r * r);
    if (disc >= 0) {
      const tt = -bq - Math.sqrt(disc);
      if (tt >= 0 && tIn - 1e-9 <= tt && tt <= Math.min(tOut, dist)) {
        return [tt, (x + dx * tt - P.cx[s]) / r, (y + dy * tt - P.cy[s]) / r, s];
      }
    }
    return null;
  };
  while (tIn <= dist) {
    const gx = cx - P.gx0, gy = cy - P.gy0;
    const inside = gx >= 0 && gx < P.gw && gy >= 0 && gy < P.gh;
    const s = inside ? P.grid[gy * P.gw + gx] : WALL;
    const o = inside ? P.ov[gy * P.gw + gx] : -1;
    const tOut = Math.min(tmx, tmy);
    let h: [number, number, number, number] | null = null;
    if (s !== EMPTY && (s < 0 || alive[s])) {
      if (s >= 0 && P.kind[s] === 2) h = circ(s, tOut);
      else if (!first) h = axis === 1 ? [tIn, -sx, 0.0, s] : [tIn, 0.0, -sy, s];
    }
    if (o >= 0 && o !== s && alive[o]) {
      const h2 = circ(o, tOut);
      if (h2 !== null && (h === null || h2[0] < h[0])) h = h2;
    }
    if (h !== null) return h;
    first = false;
    if (tmx < tmy) { tIn = tmx; tmx += tdx; cx += sx; axis = 1; } else { tIn = tmy; tmy += tdy; cy += sy; axis = 2; }
  }
  return null;
}

/** Alive flags of a Pack at its stock (resource tiles that hold something, every other bouncing building). */
export function aliveOf(P: Pack): Uint8Array {
  const a = new Uint8Array(P.n);
  for (let i = 0; i < P.n; i++) a[i] = (P.kind[i] === 1 || P.kind[i] === 2) && (P.res[i] === 0 || P.held[i] > 0) ? 1 : 0;
  return a;
}

/** harvest_sim.first_hits: names ('wall', 'bottom', or `type#id`) of the first `count` things the first worker hits. */
export function firstHits(field: Field, crew: Worker[], launch: LaunchXY, stock: Map<number, number> | null = null, count = 3): string[] {
  const P = pack(field, crew.slice(0, 1), stock);
  const alive = aliveOf(P);
  let x = launch[0];
  let y = P.player_y;
  const an = Math.sqrt(launch[1][0] ** 2 + launch[1][1] ** 2);
  let dx = launch[1][0] / an, dy = launch[1][1] / an;
  const out: string[] = [];
  for (let q = 0; q < count; q++) {
    const h = raycastPack(P, alive, x, y, dx, dy, 1e9);
    if (h === null) break;
    const [th, nx, ny, s] = h;
    out.push(s === BOTTOM ? "bottom" : s < 0 ? "wall" : field.name[s]);
    if (s >= 0 && P.res[s] && P.held[s] <= 1) alive[s] = 0;
    const hx = x + dx * th, hy = y + dy * th;
    const d2 = dx * nx + dy * ny;
    dx = dx - 2 * d2 * nx;
    dy = dy - 2 * d2 * ny;
    const rn = Math.sqrt(dx * dx + dy * dy);
    dx = dx / rn;
    dy = dy / rn;
    x = hx + dx * SKIN;
    y = hy + dy * SKIN;
  }
  return out;
}

/** harvest_sim.simulate's dict for one traced harvest (paths for the overlay). */
export interface HarvestRun {
  bounces: number[];
  took: number[];
  bp: number[];
  gold: number;
  wallBounces: number;
  clockStart: number;
  duration: number;
  collected: Record<string, number>;
  workers: { char: string; end: "returned" | "clock"; tEnd: number; bounces: number; took: Record<string, number>; path: [number, number, number][] | null }[];
  /** units each tile held at launch, build points each scaffold still needed, each worker's starting speed */
  held: number[]; need: number[]; speed: number[];
}

export function simulate(field: Field, crew: Worker[], launch: LaunchXY, stock: Map<number, number> | null = null, seed = 0,
  trace = false, clockExtra = 0.0, speedMult = 1.0, events: RunEvent[] | null = null): HarvestRun {
  const P = pack(field, crew, stock, clockExtra, speedMult);
  const r = run(P, launch[0], launch[1][0], launch[1][1], seed, trace, null, null, events);
  const collected: Record<string, number> = {};
  for (let i = 0; i < field.n; i++) {
    if (r.took[i]) collected[field.res[i]!] = (collected[field.res[i]!] ?? 0) + r.took[i];
  }
  return {
    bounces: Array.from(r.bounces), took: Array.from(r.took), bp: Array.from(r.bp), gold: r.gold, wallBounces: r.wallBounces,
    clockStart: P.clock0, duration: r.duration, collected,
    held: Array.from(P.held), need: Array.from(P.need), speed: Array.from(P.w_speed),
    workers: crew.map((w, k) => {
      const e = r.ends[k];
      const tk: Record<string, number> = {};
      for (let c = 1; c <= 4; c++) if (r.wt[k * 5 + c]) tk[RNAME[c]] = r.wt[k * 5 + c];
      return { char: w.char, end: e < 0 ? "returned" : "clock", tEnd: Math.abs(e), bounces: r.wb[k], took: tk, path: r.paths ? r.paths[k] : null };
    }),
  };
}
