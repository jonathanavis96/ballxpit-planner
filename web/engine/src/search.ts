/**
 * The layout search of tools/layout.py (simulated annealing over valid layouts only), with the scoring left
 * pluggable: tools/layout.py's scoring is being rebuilt (branch economy-model), and its incremental FastScore will
 * implement `Scorer` here once that lands. Moves, temperature schedule and acceptance follow layout.search():
 *
 *   relocate (55%): anywhere (15%), next to a partner (20%), nudge by one tile (15%) or back home (5%), keeping
 *                   the rotation half the time; rejected when a cell is off the owned tiles or taken
 *   swap (45%):     two movable buildings trade places, each keeping or picking a rotation that fits
 *   repair (30% of building moves, only while a tile breaks the resource-tile rule; opts.repair): a wheat field,
 *                   forest or boulder out of all its harvesters' range goes onto a spot in a harvester's range
 *                   (displacing up to 2 buildings to the free spot nearest each); one no harvester takes from that
 *                   the accepted state's harvest hits too seldom goes next to a building it bounces on
 *   accept:         s >= current or random() < exp((s - current) / T), T = t0 * (t1 / t0) ^ progress
 *
 * It always runs its whole budget (no early stop, by design): `iters` trial moves, or `seconds`, or both
 * (whichever ends first; the temperature follows the one further along). A trial that is rejected before scoring
 * (no room) still counts, as in Python. Progress goes to a callback, so several searches can run in Web Workers.
 */
import type { GameData, Launch } from "../types.js";
import { type Bld, bounces, cellsOf, distinctRots, footprint, inRange, roles, tkey, tx, ty } from "./geometry.js";
import { Rng } from "./rng.js";
import { simCount } from "./harvest.js";

/** An incremental score of the layout array the search mutates in place. */
export interface Scorer {
  /** The buildings at these indices moved (their Bld objects already hold the new position). */
  update(idxs: readonly number[]): void;
  /** subset: average only these of the score's simulated runs (the screen); default all. */
  total(subset?: readonly number[] | null): number;
  /** The search accepted the last scored state (a scorer that reuses runs keeps them). */
  accept?(): void;
  /** True when total(subset) screens on reused runs (FastScore with the run cache). */
  readonly canScreen?: boolean;
  /** Simulated runs asked for and reused so far. */
  harvestStats?(): { runs: number; reused: number; evals: number };
  /** The launch the score simulates (only scorers of a simulated harvest have it). */
  setLaunch?(l: Launch): void;
  /** Stage 0's simulated harvest means of the last accepted state (the repair move's bounce side). */
  acceptedHarvest?(): { bounces: number[]; hit?: number[] } | null;
}

/** layout.REPAIR_P / REPAIR_WIN: share of building moves that repair a tile breaking the resource-tile rule while one
 * does; how far (tiles) from the harvester's origin the repair looks for slots. */
export const REPAIR_P = 0.3;
export const REPAIR_WIN = 7;
export const REPAIR_MAX_DISPLACED = 2;

export interface AnnealOpts {
  seed: number;
  iters?: number;
  seconds?: number;
  t0?: number;
  t1?: number;
  /** Ids allowed to move (default all). */
  movable?: Iterable<number>;
  /** How often to report progress, in milliseconds (default 250). */
  progressMs?: number;
  /** Set `aborted` to stop a search the user cancelled (the result is the best found so far). */
  signal?: { aborted: boolean };
  /**
   * Stop at this time on the engine's clock (now(), ms) instead of after `seconds`: the cooling schedule then runs from
   * the search's start to the deadline. With `iters` too, whichever comes first.
   */
  deadline?: number;
  /**
   * Tune the launch too (layout.py with the simulated harvest): the start launch (worker order filled in), its x range,
   * and the move generator (src/sim.ts launchMove). Each trial first draws whether it moves the launch instead of a
   * building.
   */
  tune?: { launch: Launch; xr: [number, number]; move: (rnd: Rng, l: Launch, xr: [number, number]) => Launch | null };
  /**
   * Screen each trial on a few of the score's runs first (layout.search's screen): runs = their indices (screenSet),
   * z = margin in RMS screen errors, cal = full evaluations of changed harvests before anything is rejected.
   */
  screen?: { runs: number[]; z: number; cal: number } | null;
  /**
   * The repair move (layout.search): pairs = [tile, its harvesters] (layout.repair_pairs), btiles = tiles no harvester
   * takes from (layout.bounce_tiles), thrHit = the share of harvests each must be hit in (src/score.ts repairInfo).
   */
  repair?: { pairs: [number, number[]][]; btiles: number[]; thrHit: number } | null;
}

/** layout.screen_set: indices of the screen's k runs among `runs` stratified ones. */
export function screenSet(runs: number, k = 3): number[] {
  const out = new Set<number>();
  for (let j = 0; j < k; j++) out.add(Math.floor((runs * (2 * j + 1)) / (2 * k)));
  return [...out].sort((a, b) => a - b);
}

export interface AnnealProgress {
  iters: number;
  best: number;
  current: number;
  elapsedMs: number;
  temperature: number;
  /** single harvests simulated since this anneal started (scripted aim: about one per layout tried; by hand: a spread) */
  harvests: number;
  /** ids of the buildings the best layout so far has moved or turned from the save */
  changed: number[];
}

export interface AnnealResult {
  layout: Bld[];
  score: number;
  iters: number;
  elapsedMs: number;
  movesPerSec: number;
  /** Simulated runs asked for / reused, and trials the screen rejected out of those scored. */
  harvest?: { runs: number; reused: number; evals: number };
  screened?: number;
  fullEvals?: number;
  /** The launch of the best layout (the start launch when the launch is not tuned). */
  launch?: Launch;
}

/** Buildings b wants to be near (layout.partners: targets for the 'move next to a partner' step). */
export function partners(gd: GameData, b: Bld, L: Bld[]): Bld[] {
  const ro = roles(gd, b.type);
  const out: Bld[] = [];
  for (const o of L) {
    if (o === b) continue;
    const rr = roles(gd, o.type);
    const res = rr.resource ?? null; // Python rr.get(...): None when absent, and None == None
    if ((ro.harvest && res === ro.harvest[0])
      || ("regrow" in ro && res === ro.regrow)
      || ("resource" in ro && ((rr.harvest && rr.harvest[0] === ro.resource) || (rr.regrow ?? null) === ro.resource))
      || (ro.aura === "house" && rr.cat === "kHousing")
      || (ro.cat === "kHousing" && rr.aura === "house")) out.push(o);
  }
  return out;
}

const perf = (globalThis as { performance?: { now(): number } }).performance;
const now = (): number => (perf ? perf.now() : Date.now());

/**
 * Simulated annealing from `start` over the owned `tiles`; `base` is the save's town (the "back home" move).
 * `makeScorer` receives the working copy the search mutates.
 */
export function anneal(gd: GameData, start: Bld[], tiles: Set<number>, base: Bld[],
  makeScorer: (L: Bld[]) => Scorer, opts: AnnealOpts, onProgress?: (p: AnnealProgress) => void): AnnealResult {
  const t0 = opts.t0 ?? 30.0;
  const t1 = opts.t1 ?? 0.3;
  if (opts.iters === undefined && opts.seconds === undefined && opts.deadline === undefined) throw new Error("anneal: give iters, seconds or a deadline");
  const cur = start.map((b) => ({ ...b }));
  const scorer = makeScorer(cur);
  const rnd = new Rng(opts.seed);
  const tl = [...tiles].sort((a, b) => tx(a) - tx(b) || ty(a) - ty(b));
  const movSet = opts.movable ? new Set(opts.movable) : null;
  const mov = cur.filter((b) => !movSet || movSet.has(b.id));
  const part = new Map(cur.map((b) => [b.id, partners(gd, b, cur)]));
  const home = new Map(base.map((b) => [b.id, [b.x, b.y] as const]));
  const saved = new Map(base.map((b) => [b.id, b]));
  const h0 = simCount.harvests;
  const changedOf = (L: Bld[]) => L.filter((q) => { const o = saved.get(q.id); return o && (o.x !== q.x || o.y !== q.y || o.rot !== q.rot); }).map((q) => q.id);
  const idx = new Map(cur.map((b, k) => [b.id, k]));
  const drot = new Map<string, number[]>();
  for (const b of cur) if (!drot.has(b.type)) drot.set(b.type, distinctRots(gd, b.type));

  // cell -> building index (-1 free), over the tiles' bounding box with a margin
  let minx = Infinity, miny = Infinity, maxx = -Infinity, maxy = -Infinity;
  for (const k of tiles) {
    minx = Math.min(minx, tx(k)); maxx = Math.max(maxx, tx(k));
    miny = Math.min(miny, ty(k)); maxy = Math.max(maxy, ty(k));
  }
  const gx0 = minx - 1, gy0 = miny - 1, Wd = maxx - gx0 + 2, Hd = maxy - gy0 + 2;
  const isTile = new Uint8Array(Wd * Hd);
  for (const k of tiles) isTile[(ty(k) - gy0) * Wd + (tx(k) - gx0)] = 1;
  const owner = new Int32Array(Wd * Hd).fill(-1);
  const maskCache = new Map<string, Int32Array | null>();
  const mask = (t: string, x: number, y: number, rot: number): Int32Array | null => {
    const key = `${t}|${x}|${y}|${rot}`;
    let m = maskCache.get(key);
    if (m === undefined) {
      const fp = footprint(gd, t, rot).cells;
      m = new Int32Array(fp.length);
      for (let i = 0; i < fp.length; i++) {
        const cx = x + fp[i][0] - gx0;
        const cy = y + fp[i][1] - gy0;
        if (cx < 0 || cy < 0 || cx >= Wd || cy >= Hd || !isTile[cy * Wd + cx]) {
          m = null;
          break;
        }
        m[i] = cy * Wd + cx;
      }
      maskCache.set(key, m);
    }
    return m;
  };
  const cm: (Int32Array | null)[] = cur.map((b) => mask(b.type, b.x, b.y, b.rot));
  cur.forEach((b, i) => {
    const m = cm[i];
    if (m) for (const c of m) owner[c] = i;
    else for (const [x, y] of cellsOf(gd, b)) if (tiles.has(tkey(x, y))) owner[(y - gy0) * Wd + (x - gx0)] = i;
  });
  const fits = (m: Int32Array, a: number, b = -1, extra: Int32Array | null = null): boolean => {
    for (const c of m) {
      const o = owner[c];
      if (o !== -1 && o !== a && o !== b) return false;
      if (extra && extra.includes(c)) return false;
    }
    return true;
  };
  const lift = (i: number) => { const m = cm[i]; if (m) for (const c of m) if (owner[c] === i) owner[c] = -1; };
  const drop = (i: number) => { const m = cm[i]; if (m) for (const c of m) owner[c] = i; };
  /** layout.search's swap_fit: the first rotations in which a and b trade places, with their masks, or null. */
  const swapFit = (ia: number, ib: number): [number, number, Int32Array, Int32Array] | null => {
    const a = cur[ia], b = cur[ib];
    for (const r1 of [a.rot, ...drot.get(a.type)!]) {
      const m1 = mask(a.type, b.x, b.y, r1);
      if (m1 === null || !fits(m1, ia, ib)) continue;
      for (const r2 of [b.rot, ...drot.get(b.type)!]) {
        const m2 = mask(b.type, a.x, a.y, r2);
        if (m2 !== null && fits(m2, ia, ib, m1)) return [r1, r2, m1, m2];
      }
    }
    return null;
  };
  /** layout.search's occupants: ascending indices of the buildings other than k on type typ's cells at (x, y, rot). */
  const occupants = (k: number, typ: string, x: number, y: number, rot: number): number[] | null => {
    const m = mask(typ, x, y, rot);
    if (m === null) return null;
    const out = new Set<number>();
    for (const c of m) if (owner[c] !== -1 && owner[c] !== k) out.add(owner[c]);
    return [...out].sort((p, q) => p - q);
  };
  /** layout.search's displace: tile t to (x, y, rot), each of dsp to the free spot nearest where it was (nearest_free). */
  const displace = (t: number, x: number, y: number, rot: number, dsp: number[]): [number, number, number, number][] | null => {
    const taken = new Uint8Array(owner.length);
    for (let c = 0; c < owner.length; c++) if (owner[c] !== -1 && owner[c] !== t && !dsp.includes(owner[c])) taken[c] = 1;
    for (const c of mask(cur[t].type, x, y, rot)!) taken[c] = 1;
    const out: [number, number, number, number][] = [[t, x, y, rot]];
    for (const j of dsp) {
      const d = cur[j];
      let best: [number, number, number] | null = null;
      let bd = -1;
      for (const k of tl) {
        const px = tx(k), py = ty(k);
        const dd = (px - d.x) ** 2 + (py - d.y) ** 2;
        if (best !== null && dd >= bd) continue;
        for (const r of drot.get(d.type)!) {
          const m = mask(d.type, px, py, r);
          if (m !== null && m.every((c) => !taken[c])) {
            best = [px, py, r];
            bd = dd;
            break;
          }
        }
      }
      if (best === null) return null;
      for (const c of mask(d.type, ...best)!) taken[c] = 1;
      out.push([j, ...best]);
    }
    return out;
  };
  const rep = opts.repair ?? null;
  const pairs = rep?.pairs ?? [];
  const hsOf = new Map(pairs);
  const btiles = rep?.btiles ?? [];
  const thrHit = rep?.thrHit ?? 0;
  const movT = cur.map((b) => !movSet || movSet.has(b.id));
  const probe = (t: string, x: number, y: number, rot: number): Bld => ({ id: 0, type: t, x, y, rot, lvl: 0, state: "kNormal", planned: false });
  /** layout.repair_lists: tiles out of range, tiles hit too seldom, and the buildings a weak tile goes next to. */
  const repairLists = (): [number[], number[], number[]] => {
    const broken: number[] = [];
    for (const [t, hs] of pairs) if (movT[t] && !hs.some((h) => inRange(gd, cur[h], cur[t]))) broken.push(t);
    const weak: number[] = [];
    const hot: number[] = [];
    const hv = btiles.length ? scorer.acceptedHarvest?.() ?? null : null;
    if (btiles.length && hv && thrHit && hv.hit) {
      const hit = hv.hit, bn = hv.bounces;
      for (const t of btiles) if (movT[t] && hit[t] < thrHit) weak.push(t);
      if (weak.length) cur.forEach((b, k) => { if (!b.planned && bounces(gd, b.type) && bn[k] >= 1 && hit[k] >= thrHit) hot.push(k); });
    }
    return [broken, weak, hot];
  };

  const tune = opts.tune;
  let launch = tune?.launch;
  if (tune && launch) scorer.setLaunch?.(launch);
  let curS = scorer.total();
  scorer.accept?.();
  const screen = opts.screen && scorer.canScreen ? opts.screen : null;
  const S = screen ? screen.runs : null;
  let curScr = S ? scorer.total(S) : 0;
  const errs: number[] = [];
  let nScr = 0, nFull = 0;
  const rerun = () => { const h = scorer.harvestStats?.(); return h ? h.runs - h.reused : 0; };
  /** Score the trial state: [accept, score, screen score]; with the screen a trial may be rejected on its screen. */
  const judge = (T: number): [boolean, number, number] => {
    if (!S) {
      const s = scorer.total();
      return [s >= curS || rnd.random() < Math.exp((s - curS) / T), s, 0];
    }
    const u = rnd.random();
    const thr = u > 0 ? curS + T * Math.log(u) : -Infinity;
    const before = rerun();
    const s3 = scorer.total(S);
    const changed = rerun() > before || s3 !== curScr;
    if (errs.length >= screen!.cal) {
      const w = errs.slice(-400);
      let q = 0;
      for (const e of w) q += e * e;
      const margin = screen!.z * Math.sqrt(q / w.length);
      if (curS + (s3 - curScr) < Math.min(thr, curS) - margin) {
        nScr++;
        return [false, NaN, s3];
      }
    }
    const s = scorer.total();
    nFull++;
    if (changed) errs.push((s - curS) - (s3 - curScr));
    return [s >= curS || s >= thr, s, s3];
  };
  let best = cur.map((b) => ({ ...b }));
  let bestS = curS;
  let bestL = launch;
  const tStart = now();
  // a deadline fixes the time left now, so everything set up above counts against it
  const seconds = opts.deadline !== undefined ? Math.max(0, (opts.deadline - tStart) / 1000) : opts.seconds;
  const every = opts.progressMs ?? 250;
  let lastReport = 0;
  let i = 0;
  let T = t0;
  for (;;) {
    const el = now() - tStart;
    let frac = 0;
    if (opts.iters !== undefined) {
      if (i >= opts.iters) break;
      frac = i / opts.iters;
    }
    if (seconds !== undefined) {
      if (el > seconds * 1000 || (opts.deadline !== undefined && el >= seconds * 1000)) break;
      frac = Math.max(frac, seconds > 0 ? el / (seconds * 1000) : 1);
    }
    if (opts.signal?.aborted) break;
    if (onProgress && el - lastReport >= every) {
      lastReport = el;
      onProgress({ iters: i, best: bestS, current: curS, elapsedMs: el, temperature: T, harvests: simCount.harvests - h0, changed: changedOf(best) });
    }
    T = t0 * (t1 / t0) ** frac;
    i++;
    const nl = tune && launch ? tune.move(rnd, launch, tune.xr) : null;
    if (nl !== null) {
      const oldL = launch!;
      launch = nl;
      scorer.setLaunch!(launch);
      const [ok, s, s3] = judge(T);
      if (ok) {
        curS = s;
        curScr = s3;
        scorer.accept?.();
        if (s > bestS) {
          bestS = s;
          best = cur.map((q) => ({ ...q }));
          bestL = launch;
        }
      } else {
        launch = oldL;
        scorer.setLaunch!(launch);
      }
      continue;
    }
    // a move: relocate a to (x, y, rot), or swap a and b (h: a repair swap must bring a into h's range)
    let a: Bld;
    let rel: [number, number, number] | null = null;
    let multi: [number, number, number, number][] | null = null;
    let sb: Bld | null = null;
      const [broken, weak, hot] = pairs.length || btiles.length ? repairLists() : [[], [], []];
    if ((broken.length || weak.length) && rnd.random() < REPAIR_P) { // repair: a tile breaking the rule
      const t = rnd.choice([...broken, ...weak]);
      a = cur[t];
      const hs = hsOf.get(t);
      if (!hs) { // too few bounces: next to a building the harvest bounces on
        if (!hot.length) continue;
        const q = cur[rnd.choice(hot)];
        const fq = footprint(gd, q.type, q.rot);
        const x = q.x + rnd.randint(-1, fq.w);
        const y = q.y + rnd.randint(-1, fq.h);
        rel = [x, y, rnd.choice(drot.get(a.type)!)];
      } else { // out of range: onto a spot in range of one of its harvesters, displacing up to 2 buildings
        const hk = rnd.choice(hs);
        const h = cur[hk];
        const spots: [number, number, number][] = [];
        for (const k of tl) {
          const x = tx(k), y = ty(k);
          if (Math.abs(x - h.x) > REPAIR_WIN || Math.abs(y - h.y) > REPAIR_WIN) continue;
          for (const r of drot.get(a.type)!) {
            const o = occupants(t, a.type, x, y, r);
            if (o === null || o.length > REPAIR_MAX_DISPLACED || o.includes(hk) || !o.every((j) => movT[j])) continue;
            if (inRange(gd, h, probe(a.type, x, y, r))) spots.push([x, y, r]);
          }
        }
        if (!spots.length) continue;
        const [x, y, r] = rnd.choice(spots);
        const dsp = occupants(t, a.type, x, y, r)!;
        if (!dsp.length) rel = [x, y, r];
        else {
          multi = displace(t, x, y, r, dsp);
          if (multi === null) continue;
        }
      }
    } else {
      a = rnd.choice(mov);
      const kind = rnd.random();
      if (kind < 0.55) {
        let x: number, y: number;
        const pa = part.get(a.id)!;
        if (kind < 0.15) {
          const k = rnd.choice(tl);
          x = tx(k);
          y = ty(k);
        } else if (kind < 0.35 && pa.length) {
          const p = rnd.choice(pa);
          x = p.x + rnd.randint(-4, 4);
          y = p.y + rnd.randint(-4, 4);
        } else if (kind < 0.5) {
          x = a.x + rnd.choice([-1, 0, 1]);
          y = a.y + rnd.choice([-1, 0, 1]);
        } else if (home.has(a.id)) {
          [x, y] = home.get(a.id)!;
        } else {
          continue;
        }
        const rots = drot.get(a.type)!;
        const rot = rnd.random() < 0.5 && rots.includes(a.rot) ? a.rot : rnd.choice(rots);
        rel = [x, y, rot];
      } else {
        sb = rnd.choice(mov);
        if (sb === a) continue;
      }
    }
    let moved: number[];
    let old: [number, number, number][];
    if (multi) {
      moved = multi.map(([k]) => k);
      old = moved.map((k) => [cur[k].x, cur[k].y, cur[k].rot]);
      for (const k of moved) lift(k);
      for (const [k, x, y, r] of multi) {
        const q = cur[k];
        q.x = x; q.y = y; q.rot = r;
        cm[k] = mask(q.type, x, y, r);
      }
      for (const k of moved) drop(k);
    } else if (rel) {
      const [x, y, rot] = rel;
      const ia = idx.get(a.id)!;
      const m = mask(a.type, x, y, rot);
      if (m === null || !fits(m, ia)) continue;
      moved = [ia];
      old = [[a.x, a.y, a.rot]];
      lift(ia);
      a.x = x; a.y = y; a.rot = rot;
      cm[ia] = m;
      drop(ia);
    } else {
      const b = sb!;
      const ia = idx.get(a.id)!;
      const ib = idx.get(b.id)!;
      const f = swapFit(ia, ib);
      if (f === null) continue;
      const [ra, rb, ma, mb] = f;
      moved = [ia, ib];
      old = [[a.x, a.y, a.rot], [b.x, b.y, b.rot]];
      lift(ia); lift(ib);
      const ax = a.x, ay = a.y;
      a.x = b.x; a.y = b.y; a.rot = ra;
      b.x = ax; b.y = ay; b.rot = rb;
      cm[ia] = ma; cm[ib] = mb;
      drop(ia); drop(ib);
    }
    scorer.update(moved);
    const [ok, s, s3] = judge(T);
    if (ok) {
      curS = s;
      curScr = s3;
      scorer.accept?.();
      if (s > bestS) {
        bestS = s;
        best = cur.map((q) => ({ ...q }));
        bestL = launch;
      }
    } else {
      for (const k of moved) lift(k);
      moved.forEach((k, j) => {
        const q = cur[k];
        [q.x, q.y, q.rot] = old[j];
        cm[k] = mask(q.type, q.x, q.y, q.rot);
      });
      for (const k of moved) drop(k);
      scorer.update(moved);
    }
  }
  const elapsedMs = now() - tStart;
  onProgress?.({ iters: i, best: bestS, current: curS, elapsedMs, temperature: T, harvests: simCount.harvests - h0, changed: changedOf(best) });
  return { layout: best, score: bestS, iters: i, elapsedMs, movesPerSec: i / Math.max(elapsedMs / 1000, 1e-9), launch: bestL,
    harvest: scorer.harvestStats?.(), screened: nScr, fullEvals: nFull };
}

/** A Scorer that recomputes a full score function after every move (layout.py's reference loop). */
export function fullScorer(L: Bld[], score: (L: Bld[], launch?: Launch) => number): Scorer {
  let launch: Launch | undefined;
  return { update() {}, total: () => score(L, launch), setLaunch(l: Launch) { launch = l; } };
}
