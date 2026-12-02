/**
 * layout.StageHarvest: the simulated harvest of one stage of a FastScore layout, reused run by run (2 Dec).
 *
 * A run's result depends only on what it reads: the grid cells its raycasts examine, the grid cells its wheat pickup
 * looks up, and the state of the buildings found there (src/harvest.ts `Seen`). A run of an earlier evaluation is
 * reused as it is when the launch, worker order, aim spread, staff and run count are the same; no building whose cells
 * changed (old or new cells; for a wheat field the cells whose pickup lookup lists it) is in the cells the run examined
 * or looked up; every building it read holds the same stock at the start of this run; and, if a scaffold moved, the run
 * bounced on no Iron Fortress. Then every operation of the run is the same, so the means (aggregateRuns, in run order)
 * are bit-identical to a fresh ensembleStock. The other stage's last evaluation (the same state, the planned buildings'
 * cells counted as changed) is a source of runs too. `subset` evaluates only some of the runs (the search's screen).
 */
import type { Launch } from "../types.js";
import { bit } from "./bits.js";
import { type StockParam, needsBp } from "./economy.js";
import { type Bld, bounces } from "./geometry.js";
import {
  type Ensemble, type LaunchXY, type RunCore, type Seen, Field, PackBuilder, StockDraws, aggregateRuns, newSeen, run,
  townBonuses,
} from "./harvest.js";
import type { ScoreCtx } from "./score.js";
import { aimSpecOf, scoreLaunches, scoreRuns, stageCrew } from "./sim.js";

/** What StageHarvest needs from FastScore: the layout it mutates, its cell lists (pack grid frame) and the launch. */
export interface ReuseHost {
  readonly ctx: ScoreCtx;
  readonly L: Bld[];
  readonly cmOf: (i: number) => Int32Array;
  readonly tiles: Set<number>;
}

interface Entry { r: RunCore; seen: Seen }
interface Rec {
  key: string;
  cm: Int32Array[];
  inst: Uint8Array;
  wpos: Map<number, Bld>;
  /** grid cells the Guild Hall's / Ball House's circle reaches outside their footprints (PackBuilder.overlayOf). */
  ovc: Map<number, number[]>;
  held: (Int32Array | null)[];
  runs: (Entry | null)[];
  complete: boolean;
}

export interface HarvestStats { runs: number; reused: number; evals: number }

function sameCells(a: Int32Array, b: Int32Array): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  const x = Int32Array.from(a).sort();
  const y = Int32Array.from(b).sort();
  for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return false;
  return true;
}

export class StageHarvest {
  readonly n: number;
  readonly inStage: Uint8Array;
  readonly stats: HarvestStats = { runs: 0, reused: 0, evals: 0 };
  peers: StageHarvest[] = [];
  last: Rec | null = null;
  ref: Rec | null = null;
  lastHv: Ensemble | null = null;
  private readonly ce: number;
  private readonly sm: number;
  private readonly builders = new Map<string, PackBuilder>();
  private readonly draws = new StockDraws(0);
  private readonly wheatAll: Uint8Array;
  private readonly bpAny: boolean[];
  private readonly launchCache = new Map<string, LaunchXY[]>();
  private field!: Field;
  private staffKey: string | null = null;
  private res!: (string | null)[];
  private resIdx!: number[];
  private forts!: number[];
  private hasBp!: boolean[];

  constructor(private readonly host: ReuseHost, readonly bmask: Uint32Array) {
    const { L, ctx } = host;
    this.n = L.length;
    this.inStage = Uint8Array.from(L.map((_, i) => bit(bmask, i)));
    [this.ce, this.sm] = townBonuses(ctx.gd, L, Array.from(this.inStage, (v) => !!v));
    this.wheatAll = Uint8Array.from(L.map((b) => (bounces(ctx.gd, b.type) ? 0 : 1)));
    this.bpAny = L.map((b) => needsBp(b));
    this.setup(JSON.stringify(ctx.staff));
  }

  private setup(staffKey: string): void {
    const { L, ctx, tiles } = this.host;
    const f = new Field(ctx.gd, L, tiles, ctx.town, Array.from(this.inStage, (v) => !!v), { staff: ctx.staff });
    this.field = f;
    this.res = f.res;
    this.resIdx = [...Array(this.n).keys()].filter((i) => f.res[i]);
    this.forts = [...Array(this.n).keys()].filter((i) => f.effect[i]?.[0] === "fort" || f.effect1[i]?.[0] === "fort");
    this.hasBp = f.bpState.map((v) => !!v);
    this.staffKey = staffKey;
  }

  private builder(launch: Launch): PackBuilder {
    const { L, ctx } = this.host;
    const staff = JSON.stringify(ctx.staff);
    const key = `${staff}|${(launch.order ?? []).join(",")}`;
    let b = this.builders.get(key);
    if (!b) {
      if (staff !== this.staffKey) this.setup(staff);
      b = new PackBuilder(ctx.gd, this.field, stageCrew(ctx, L, this.bmask, launch), this.ce, this.sm);
      this.builders.set(key, b);
    }
    return b;
  }

  evaluate(launch: Launch, params: StockParam[], subset: readonly number[] | null): Ensemble {
    const { L, ctx } = this.host;
    const runs = scoreRuns(ctx);
    const sp = aimSpecOf(ctx);
    const spec = ctx.aim === "scripted" ? "exact" : `${sp.deg}|${sp.x}|${sp.dist}`;
    const bld = this.builder(launch);
    const P0 = bld.P0;
    const key = `${launch.x}|${launch.aim[0]}|${launch.aim[1]}|${(launch.order ?? []).join(",")}|${spec}|`
      + `${JSON.stringify(ctx.staff)}|${runs}|${ctx.aim}|${P0.chars.join(",")}|${P0.clock0}|${Array.from(P0.w_speed).join(",")}`;
    let lk = this.launchCache.get(key);
    if (!lk) {
      if (this.launchCache.size > 256) this.launchCache.clear();
      lk = scoreLaunches(ctx, launch, runs);
      this.launchCache.set(key, lk);
    }
    const ks = subset === null ? [...Array(runs).keys()] : subset.filter((k) => k < runs);
    const cm = L.map((_, i) => this.host.cmOf(i));
    const wpos = new Map<number, Bld>();
    for (let i = 0; i < this.n; i++) if (this.inStage[i] && this.wheatAll[i]) wpos.set(i, { ...L[i] });
    const ovc = new Map<number, number[]>();
    for (const i of bld.ovb) if (this.inStage[i]) ovc.set(i, bld.overlayOf(L[i]));
    const nw: Rec = { key, cm, inst: this.inStage, wpos, ovc, held: new Array(runs).fill(null), runs: new Array(runs).fill(null),
      complete: false };
    const cands: { rec: Rec; ray: number[]; pick: number[]; fort: boolean }[] = [];
    for (const rec of [this.last, this.ref, ...this.peers.map((h) => h.last)]) {
      if (!rec || rec.key !== key || cands.some((c) => c.rec === rec)) continue;
      const ray: number[] = [];
      const pick: number[] = [];
      let movedBp = false;
      for (let i = 0; i < this.n; i++) {
        const a = this.inStage[i], b = rec.inst[i];
        if (!(a || b) || (a && b && sameCells(cm[i], rec.cm[i]))) continue;
        if (this.wheatAll[i]) {
          if (a) pick.push(...bld.wheatCellsOf(L[i]));
          if (b) pick.push(...bld.wheatCellsOf(rec.wpos.get(i)!));
        } else {
          if (a) ray.push(...cm[i], ...(ovc.get(i) ?? []));
          if (b) ray.push(...rec.cm[i], ...(rec.ovc.get(i) ?? []));
        }
        movedBp ||= this.hasBp[i] || this.bpAny[i];
      }
      cands.push({ rec, ray, pick, fort: movedBp && this.forts.length > 0 });
    }
    let P = null;
    const results: RunCore[] = [];
    const st = this.stats;
    st.evals++;
    for (const k of ks) {
      const held = this.draws.held(params, k, P0.held);
      let got: Entry | null = null;
      for (const { rec, ray, pick, fort } of cands) {
        const e = rec.runs[k];
        if (!e) continue;
        if (ray.some((c) => e.seen.ray[c]) || pick.some((c) => e.seen.pick[c])) continue;
        if (fort && this.forts.some((f) => e.r.bounces[f])) continue;
        const hd = rec.held[k]!;
        let bad = false;
        for (const i of this.resIdx) {
          if (hd[i] !== held[i] && e.seen.shape[i]) {
            bad = true;
            break;
          }
        }
        if (bad) continue;
        got = e;
        break;
      }
      st.runs++;
      if (!got) {
        if (P === null) P = bld.build(L);
        const [lx, [ax, ay]] = lk[k];
        const seen = newSeen(P);
        const r = run(P, lx, ax, ay, k, false, held, seen);
        got = { r: { bounces: r.bounces, took: r.took, bp: r.bp, gold: r.gold }, seen };
      } else {
        st.reused++;
      }
      nw.runs[k] = got;
      nw.held[k] = held;
      results.push(got.r);
    }
    nw.complete = nw.runs.every((e) => e !== null);
    this.last = nw;
    this.lastHv = aggregateRuns(this.res, this.n, results);
    return this.lastHv;
  }

  /** The last evaluation is the search's current state now: keep it as the reference. */
  accept(): void {
    if (this.last && this.last.complete) this.ref = this.last;
  }
}
