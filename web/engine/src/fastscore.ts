/**
 * layout.FastScore: total_score kept up to date move by move, for the search (it implements src/search.ts's
 * Scorer). Equal to `totalScore` after every move (test/score.test.ts and tools/parity_check.py check it), because
 * it feeds the same per-source hit sets, reached set and built set to the same `evaluate` and `structureValue`.
 *
 *   in-range pairs   one bit set of building indices per source (sources(L)); a move recomputes only the pairs
 *                    involving the moved buildings, through a memo of inRange keyed by (source kind, rotation,
 *                    target kind, rotation, offset): every coordinate is a dyadic float (tiles 1.125, ranges
 *                    multiples of 1/64), so the rule is exactly translation-invariant
 *   harvest area     per stage, cell counts of occupied, bouncing and launch-lane cells on a padded grid; the area
 *                    is a flood fill from the entry row over free cells, its neighbour cells stamped alongside
 *   launch rays      each ray's cell order does not depend on the layout (first_hit with nothing placed), so the
 *                    first hit is the first ray cell that bounces
 *   moved            per-building flag against the base's cell set, refreshed for moved buildings only
 * `supported` is false (use totalScore) when the layout has overlapping cells, cells off the owned tiles or repeated
 * ids, as in Python.
 */
import type { Launch } from "../types.js";
import type { Values } from "./economy.js";
import { type Model, type PreparedValues, deadPenalty, evaluate, prepareValues, sitePenalty } from "./economy.js";
import { andInto, nwords, setBit, clearBit } from "./bits.js";
import { TILE } from "./decode.js";
import { type Bld, bounces, firstHit, footprint, inRange, rangeWorld, roles, tkey, tx, ty } from "./geometry.js";
import { pyRoundTo } from "./py.js";
import {
  MOVE_COST, STAGE2_WEIGHT, type ScoreCtx, type Src, laneWeight, model, sources, structureValue, values,
} from "./score.js";
import type { Scorer } from "./search.js";
import { harvestFn, simMode, wheatPenalty } from "./sim.js";
import { type HarvestStats, StageHarvest } from "./reuse.js";

interface CellSet {
  /** Grid indices, footprint order. */
  grid: Int32Array;
  /** Tile keys, sorted (the cell set, for the moved test). */
  keys: Int32Array;
}

export class FastScore implements Scorer {
  readonly supported: boolean;
  readonly L: Bld[];
  private readonly ctx: ScoreCtx;
  private readonly NW: number;
  private gx0 = 0;
  private gy0 = 0;
  private Wd = 0;
  private isTile!: Uint8Array;
  private cellY!: Int32Array;
  private entryRow!: Int32Array;
  private entryX!: Int32Array;
  private rayLx!: Int32Array;
  private colRays = new Map<number, Int32Array[]>();
  private cellCache = new Map<string, CellSet | null>();
  private planned!: boolean[];
  private has2 = false;
  private bounce!: boolean[];
  private lane!: boolean[];
  private built!: [Uint32Array, Uint32Array];
  private src!: Src[];
  private M!: Model;
  private V!: PreparedValues;
  private laneW!: [number, number];
  private ownSrc!: number[][];
  private depSrc!: number[][];
  private dyadic = false;
  private kind!: Int32Array;
  private nKinds = 0;
  private pair = new Map<number, boolean>();
  private baseKeys = new Map<number, Int32Array>();
  private stagesOf!: number[][];
  private wallsOf!: [number[], number[]];
  private reachOf!: [number[], number[]];
  private laneOf!: [number[], number[]];
  private srcK!: [Int32Array, Int32Array];
  private srcFilt!: [Uint8Array, Uint8Array];
  // dynamic state
  private cm!: Int32Array[];
  private mv!: boolean[];
  nMoved = 0;
  private om!: [Uint8Array, Uint8Array];
  private bm!: [Uint8Array, Uint8Array];
  private lm!: [Uint8Array, Uint8Array];
  private laneCells: [number, number] = [0, 0];
  private hit!: Uint32Array[];
  // scratch
  private fieldSt!: Int32Array;
  private dilSt!: Int32Array;
  private stamp = 0;
  private queue!: Int32Array;
  private hk!: Uint32Array[];
  private reached!: Uint32Array;
  private sim = false;
  /** The launch the simulated harvest uses (the search moves it; layout.FastScore.launch). */
  launch: Launch;

  constructor(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, base: Bld[], launch: Launch = ctx.launch) {
    this.ctx = ctx;
    this.L = L;
    this.launch = launch;
    this.sim = simMode(ctx);
    const gd = ctx.gd;
    const n = L.length;
    this.NW = nwords(n);
    const ids = new Set(L.map((b) => b.id));
    const seen = new Set<number>();
    let ok = ids.size === n;
    for (const b of L) {
      for (const [a, c] of footprint(gd, b.type, b.rot).cells) {
        const k = tkey(b.x + a, b.y + c);
        if (seen.has(k) || !tiles.has(k)) ok = false;
        seen.add(k);
      }
    }
    this.supported = ok;
    if (!ok) return;
    let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
    for (const k of tiles) {
      minx = Math.min(minx, tx(k)); maxx = Math.max(maxx, tx(k));
      miny = Math.min(miny, ty(k)); maxy = Math.max(maxy, ty(k));
    }
    this.gx0 = minx - 1;
    this.gy0 = miny - 1;
    this.Wd = maxx - this.gx0 + 2;
    const Hd = maxy - this.gy0 + 2;
    const size = this.Wd * Hd;
    this.isTile = new Uint8Array(size);
    for (const k of tiles) this.isTile[this.idx(tx(k), ty(k))] = 1;
    this.cellY = new Int32Array(size);
    for (let p = 0; p < size; p++) this.cellY[p] = Math.floor(p / this.Wd) + this.gy0;
    const er: number[] = [];
    const ex: number[] = [];
    for (let x = minx; x <= maxx; x++) {
      if (tiles.has(tkey(x, miny))) {
        er.push(this.idx(x, miny));
        ex.push(x);
      }
    }
    this.entryRow = Int32Array.from(er);
    this.entryX = Int32Array.from(ex);
    this.tilesSet = tiles;
    this.rayLx = this.ray(ctx.launch.x);
    // static per-building facts
    const ro = L.map((b) => roles(gd, b.type));
    this.planned = L.map((b) => b.planned);
    this.has2 = this.planned.some((p) => p);
    this.bounce = L.map((b) => bounces(gd, b.type));
    this.lane = ro.map((r) => !!r.launch);
    const wall = ro.map((r, i) => "resource" in r && this.bounce[i]);
    const b0 = new Uint32Array(this.NW);
    const b1 = new Uint32Array(this.NW);
    for (let i = 0; i < n; i++) {
      if (!this.planned[i]) setBit(b0, i);
      setBit(b1, i);
    }
    this.built = [b0, b1];
    this.src = sources(gd, L);
    this.M = model(ctx, L, this.src);
    this.V = prepareValues(values(ctx).V as Values);
    this.laneW = [laneWeight(ctx, L, b0), laneWeight(ctx, L, b1)];
    this.ownSrc = L.map(() => []);
    this.depSrc = L.map(() => []);
    this.src.forEach(({ i, cand }, k) => {
      this.ownSrc[i].push(k);
      for (let j = 0; j < n; j++) if (j !== i && (cand[j >>> 5] >>> (j & 31)) & 1) this.depSrc[j].push(k);
    });
    this.dyadic = L.every((b) => {
      const r = gd.buildings[b.type].range;
      return r === null || Number.isInteger(rangeWorld(gd, b) * 64);
    });
    const kindOf = new Map<string, number>();
    this.kind = Int32Array.from(L.map((b) => {
      const key = `${b.type}|${b.lvl}`;
      if (!kindOf.has(key)) kindOf.set(key, kindOf.size);
      return kindOf.get(key)!;
    }));
    this.nKinds = kindOf.size;
    for (const b of base) this.baseKeys.set(b.id, this.sortedKeys(b.type, b.x, b.y, b.rot));
    const bit = (m: Uint32Array, i: number) => (m[i >>> 5] >>> (i & 31)) & 1;
    this.stagesOf = L.map((_, i) => [0, 1].filter((st) => bit(this.built[st], i)));
    const per = (pred: (i: number, st: number) => boolean): [number[], number[]] =>
      [0, 1].map((st) => L.map((_, i) => i).filter((i) => bit(this.built[st], i) && pred(i, st))) as [number[], number[]];
    this.wallsOf = per((i) => wall[i]);
    this.reachOf = per((i) => this.M.b[i].tile !== undefined || !!bit(this.M.bp_mask, i));
    this.laneOf = per((i) => this.lane[i]);
    const ks: [number[], number[]] = [[], []];
    const fl: [number[], number[]] = [[], []];
    for (const st of [0, 1]) {
      this.src.forEach(({ i, filt }, k) => {
        if (bit(this.built[st], i)) {
          ks[st].push(k);
          fl[st].push(filt ? 1 : 0);
        }
      });
    }
    this.srcK = [Int32Array.from(ks[0]), Int32Array.from(ks[1])];
    this.srcFilt = [Uint8Array.from(fl[0]), Uint8Array.from(fl[1])];
    // dynamic state
    this.cm = L.map(() => new Int32Array(0));
    this.mv = L.map(() => false);
    this.om = [new Uint8Array(size), new Uint8Array(size)];
    this.bm = [new Uint8Array(size), new Uint8Array(size)];
    this.lm = [new Uint8Array(size), new Uint8Array(size)];
    this.hit = this.src.map(() => new Uint32Array(this.NW));
    this.hk = this.src.map(() => new Uint32Array(this.NW));
    this.reached = new Uint32Array(this.NW);
    this.fieldSt = new Int32Array(size);
    this.dilSt = new Int32Array(size);
    this.queue = new Int32Array(size);
    this.update(L.map((_, i) => i));
    if (this.sim && ctx.reuse !== false) {
      const host = { ctx, L, cmOf: (i: number) => this.cm[i], tiles: tiles };
      this.sh = [new StageHarvest(host, b0)];
      if (this.has2) {
        this.sh.push(new StageHarvest(host, b1));
        this.sh[1].peers = [this.sh[0]];
      }
    }
  }

  /** Per stage: the simulated harvest reused run by run (src/reuse.ts); null: harvestFn as before. */
  sh: StageHarvest[] | null = null;

  get canScreen(): boolean {
    return this.sh !== null;
  }

  /** Stage 0's simulated harvest: of the last full evaluation, and of the last accepted state (the bounce repair). */
  private hv0: { bounces: number[]; hit?: number[] } | null = null;
  private hvAcc: { bounces: number[]; hit?: number[] } | null = null;

  /** The search accepted the last scored state. */
  accept(): void {
    this.hvAcc = this.hv0;
    for (const h of this.sh ?? []) h.accept();
  }

  /** layout.FastScore.hv_acc: stage 0's harvest means of the last accepted state (null before one, or without a simulated harvest). */
  acceptedHarvest(): { bounces: number[]; hit?: number[] } | null {
    return this.hvAcc;
  }

  harvestStats(): HarvestStats {
    const out = { runs: 0, reused: 0, evals: 0 };
    for (const h of this.sh ?? []) {
      out.runs += h.stats.runs;
      out.reused += h.stats.reused;
      out.evals += h.stats.evals;
    }
    return out;
  }

  private tilesSet!: Set<number>;

  private idx(x: number, y: number): number {
    return (y - this.gy0) * this.Wd + (x - this.gx0);
  }

  private cells(t: string, x: number, y: number, rot: number): CellSet {
    const key = `${t}|${x}|${y}|${rot}`;
    let c = this.cellCache.get(key);
    if (c === undefined) {
      const fp = footprint(this.ctx.gd, t, rot).cells;
      const grid = new Int32Array(fp.length);
      const keys = new Int32Array(fp.length);
      c = { grid, keys };
      for (let i = 0; i < fp.length; i++) {
        const cx = x + fp[i][0];
        const cy = y + fp[i][1];
        if (!this.tilesSet.has(tkey(cx, cy))) {
          c = null;
          break;
        }
        grid[i] = this.idx(cx, cy);
        keys[i] = tkey(cx, cy);
      }
      if (c) c.keys.sort();
      this.cellCache.set(key, c);
    }
    if (c === null) throw new Error(`FastScore: ${t} at ${x},${y} r${rot} leaves the owned tiles`);
    return c;
  }

  private sortedKeys(t: string, x: number, y: number, rot: number): Int32Array {
    const fp = footprint(this.ctx.gd, t, rot).cells;
    return Int32Array.from(fp.map(([a, c]) => tkey(x + a, y + c))).sort();
  }

  /** Grid cells a ray from x0 passes, in order, until it leaves the owned tiles. */
  private ray(x0: number): Int32Array {
    const { path } = firstHit(this.ctx.gd, new Map(), this.tilesSet, x0, this.ctx.launch.aim);
    return Int32Array.from(path.map(([x, y]) => this.idx(x, y)));
  }

  private colRay(col: number): Int32Array[] {
    let r = this.colRays.get(col);
    if (!r) {
      r = [-0.3, 0.0, 0.3].map((f) => this.ray(pyRoundTo((col + f) * TILE, 3)));
      this.colRays.set(col, r);
    }
    return r;
  }

  private hitsLane(ray: Int32Array, st: number): boolean {
    const bm = this.bm[st];
    for (let q = 0; q < ray.length; q++) if (bm[ray[q]]) return this.lm[st][ray[q]] > 0;
    return false;
  }

  private inRange(i: number, j: number): boolean {
    const s = this.L[i];
    const t = this.L[j];
    if (!this.dyadic) return inRange(this.ctx.gd, s, t);
    const key = ((((this.kind[i] * 4 + s.rot) * this.nKinds + this.kind[j]) * 4 + t.rot) * 2048 + (t.x - s.x + 1024)) * 2048
      + (t.y - s.y + 1024);
    let v = this.pair.get(key);
    if (v === undefined) {
      v = inRange(this.ctx.gd, s, t);
      this.pair.set(key, v);
    }
    return v;
  }

  /** Refresh after the buildings at these indices moved (their Bld objects already hold the new position). */
  update(idxs: readonly number[]): void {
    const L = this.L;
    for (let pass = 0; pass < 2; pass++) { // clear every old footprint first, then set the new ones (a swap trades cells)
      for (const i of idxs) {
        if (pass) {
          const b = L[i];
          this.cm[i] = this.cells(b.type, b.x, b.y, b.rot).grid;
        }
        const c = this.cm[i];
        const d = pass ? 1 : -1;
        for (const st of this.stagesOf[i]) {
          const om = this.om[st], bm = this.bm[st], lm = this.lm[st];
          for (let q = 0; q < c.length; q++) {
            om[c[q]] += d;
            if (this.bounce[i]) bm[c[q]] += d;
            if (this.lane[i]) lm[c[q]] += d;
          }
          if (this.lane[i]) this.laneCells[st] += d * c.length;
        }
      }
    }
    for (const i of idxs) {
      const b = L[i];
      if (this.planned[i]) continue;
      const bk = this.baseKeys.get(b.id);
      let mv = false;
      if (bk) {
        const ck = this.cells(b.type, b.x, b.y, b.rot).keys;
        mv = ck.length !== bk.length || ck.some((v, q) => v !== bk[q]);
      }
      this.nMoved += (mv ? 1 : 0) - (this.mv[i] ? 1 : 0);
      this.mv[i] = mv;
    }
    for (const i of idxs) {
      for (const k of this.ownSrc[i]) {
        const cand = this.src[k].cand;
        const h = this.hit[k];
        h.fill(0);
        for (let w = 0; w < cand.length; w++) {
          let x = cand[w];
          while (x) {
            const lb = x & -x;
            const j = w * 32 + 31 - Math.clz32(lb);
            if (this.inRange(i, j)) h[w] |= lb;
            x ^= lb;
          }
        }
      }
      for (const k of this.depSrc[i]) {
        if (this.inRange(this.src[k].i, i)) setBit(this.hit[k], i);
        else clearBit(this.hit[k], i);
      }
    }
  }

  /** raw_score of one stage (0: built buildings only, 1: planned ones built too). */
  private raw(st: number, subset: readonly number[] | null = null): number {
    const bm = this.bm[st];
    const om = this.om[st];
    const isTile = this.isTile;
    const fs = this.fieldSt;
    const ds = this.dilSt;
    const stamp = ++this.stamp;
    const Wd = this.Wd;
    const q = this.queue;
    let qn = 0;
    let entry = false;
    for (let e = 0; e < this.entryRow.length; e++) {
      const p = this.entryRow[e];
      if (!bm[p]) { // entry cells are tiles
        entry = true;
        fs[p] = stamp;
        q[qn++] = p;
      }
    }
    for (let h = 0; h < qn; h++) {
      const p = q[h];
      let nb = p + 1;
      if (fs[nb] !== stamp && isTile[nb] && !bm[nb]) { fs[nb] = stamp; q[qn++] = nb; }
      nb = p - 1;
      if (fs[nb] !== stamp && isTile[nb] && !bm[nb]) { fs[nb] = stamp; q[qn++] = nb; }
      nb = p + Wd;
      if (fs[nb] !== stamp && isTile[nb] && !bm[nb]) { fs[nb] = stamp; q[qn++] = nb; }
      nb = p - Wd;
      if (fs[nb] !== stamp && isTile[nb] && !bm[nb]) { fs[nb] = stamp; q[qn++] = nb; }
    }
    let empty = 0;
    for (let h = 0; h < qn; h++) {
      const p = q[h];
      if (!om[p]) empty++;
      ds[p + 1] = stamp;
      ds[p - 1] = stamp;
      ds[p + Wd] = stamp;
      ds[p - Wd] = stamp;
    }
    let first = false;
    let reach = false;
    if (this.laneCells[st]) {
      first = this.hitsLane(this.rayLx, st);
      for (let e = 0; e < this.entryRow.length && !reach; e++) {
        if (bm[this.entryRow[e]]) continue;
        for (const r of this.colRay(this.entryX[e])) {
          if (this.hitsLane(r, st)) {
            reach = true;
            break;
          }
        }
      }
    }
    let walls = 0;
    for (const i of this.wallsOf[st]) {
      const c = this.cm[i];
      for (let k = 0; k < c.length; k++) {
        if (ds[c[k]] === stamp) {
          walls++;
          break;
        }
      }
    }
    const reached = this.reached.fill(0);
    for (const i of this.reachOf[st]) {
      const c = this.cm[i];
      for (let k = 0; k < c.length; k++) {
        if (fs[c[k]] === stamp || ds[c[k]] === stamp) {
          reached[i >>> 5] |= 1 << (i & 31);
          break;
        }
      }
    }
    let row0 = 0;
    for (const i of this.laneOf[st]) {
      const c = this.cm[i];
      for (let k = 0; k < c.length; k++) if (this.cellY[c[k]] === 0) row0 = 1;
    }
    const built = this.built[st];
    const ks = this.srcK[st];
    const filt = this.srcFilt[st];
    for (let a = 0; a < ks.length; a++) {
      const k = ks[a];
      if (filt[a]) andInto(this.hk[k], this.hit[k], built);
      else this.hk[k].set(this.hit[k]);
    }
    const { value, info } = evaluate(this.M, ks, ks.length, this.hk, reached, built, this.V, false, false,
      this.sh ? (p) => this.sh![st].evaluate(this.launch, p, subset)
        : harvestFn(this.ctx, this.L, this.tilesSet, built, this.launch));
    const hv = (info?.harvest as { bp_by: number[]; bounces: number[]; hit?: number[] } | null | undefined) ?? null;
    if (st === 0 && subset === null) this.hv0 = hv;
    const sv = structureValue(entry ? 1 : 0, reach ? 1 : 0, first ? 1 : 0, row0, walls, empty, this.laneW[st], this.sim);
    // the same operations in the same order as relations(): value = val + sv - pen
    let pen = wheatPenalty(this.ctx, this.L, built, hv);
    pen += sitePenalty(this.M, built, hv);
    pen += deadPenalty(this.M, ks, ks.length, this.hk, built, hv, reached);
    return (value as number) + sv - pen;
  }

  setLaunch(l: Launch): void {
    this.launch = l;
  }

  /** The total score; subset: the score's runs to average (the search's screen), default all. */
  total(subset: readonly number[] | null = null): number {
    let s = this.raw(0, subset) - MOVE_COST * this.nMoved;
    if (this.has2) s += STAGE2_WEIGHT * this.raw(1, subset);
    return s;
  }
}
