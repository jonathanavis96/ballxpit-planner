// Harvest replay on the engine: engine.harvestView (one traced harvest with its timeline, plus 64 independent
// harvests per aim mode) and engine.aimView (both aim scores, the landmark instruction, the sensitivity tables).
// replayFrame works out the picture at any moment: where every worker is, its trail, what each tile still holds,
// scaffolds filling, coins popping, and the running totals.
import { engine } from '../engine';
import type { AimViewResult, BuildingView, Evaluation, HarvestCheck, HarvestViewResult, Layout, PlannedBuilding, ScoreOpts, Town } from '../engine';
import { perSave, stableKey } from './perSave';
import { centre, WORKER_COLOURS, type AimGuide, type Ball, type Layers, type Pop, type Trail } from './scene';

/** A worker path point: x, y (map units), t (s), what it bounced on (building id, 'wall', 'bottom', or null for the
 *  launch and the end), speed after the bounce (world units / s). */
export type PathPoint = [number, number, number, number | 'wall' | 'bottom' | null, number | null];

export interface Replay {
  launchX: number;
  duration: number;
  workers: { char: string; name: string; speed: number; end: 'returned' | 'clock'; path: PathPoint[] }[];
  /** takes, build points and coins in time order: [t, worker, building id, kind, amount] */
  events: [number, number, number, 'take' | 'bp' | 'gold', number][];
  stock: Record<number, { held: number; cap: number; res: string }>;
  need: Record<number, number>;
  /** 'launch': the coming harvest's stock (the run the score is); 'save': what the save records; 'model': the mean stock */
  stockFrom: 'save' | 'model' | 'launch';
  totals: { collected: Record<string, number>; gold: number; bp: number };
  /** by resource, what every built tile held at launch, reached or not: the counters' "/ available" */
  available?: Record<string, number>;
}

/** Build points every site under construction or being upgraded still needs at the launch (the engine's per-site
 *  `need`), so a harvest's "15 / 71" reads against the whole job: "of 231 the sites need". */
export const sitesNeed = (rep: Replay) => Object.values(rep.need ?? {}).reduce((a, v) => a + v, 0);

/** The "/ N" of the Build points counter: what the sites still need at the launch ("15 / 231"), else (no site, or the
 *  need not known) the harvest's own total. */
export const bpOutOf = (rep: Replay) => sitesNeed(rep) || rep.totals.bp;

export interface HarvestBundle { view: HarvestViewResult; aim: AimViewResult; replay: Replay }

const KIND = ['take', 'take', 'bp', 'gold'] as const;

/** The engine's traced harvest as the replay draws it: each path point tagged with what it hit and the speed after. */
export function toReplay(v: HarvestViewResult, town: Town | null): Replay {
  const t = v.traced;
  const ev = t.events ?? [];
  const names = new Map((town?.chars ?? []).map((c) => [c.type, c.name]));
  const hits = v.paths.map(() => [] as [number, number | 'wall' | 'bottom', number][]);
  for (const [te, w, s, kind, a] of ev) if (kind === 0 && hits[w]) hits[w].push([te, s, a]);
  const workers = v.paths.map((p, w) => {
    const hs = hits[w];
    let j = 0;
    const path: PathPoint[] = p.points.map(([x, y, tt], i) => {
      if (i > 0 && j < hs.length && Math.abs(hs[j][0] - tt) < 1e-9) { const h = hs[j++]; return [x, y, tt, h[1], h[2]]; }
      return [x, y, tt, null, null];
    });
    return { char: p.char, name: names.get(p.char) ?? p.char, speed: t.speed?.[w] ?? 5, end: p.end, path };
  });
  let bp = 0;
  const events: Replay['events'] = [];
  for (const [te, w, s, kind, a] of ev) {
    if (kind === 0 || typeof s !== 'number') continue;
    events.push([te, w, s, KIND[kind], a]);
    if (kind === 2) bp += a;
  }
  return {
    launchX: v.launchFrom[0], duration: t.duration, workers, events, stock: t.stock ?? {}, need: t.need ?? {},
    stockFrom: t.stockFrom ?? 'model', totals: { collected: t.collected, gold: t.gold, bp }, available: t.available ?? {},
  };
}

const bundles = perSave<HarvestBundle>(40);
const scores = perSave<Evaluation>(48);

/** One traced harvest of a layout and its aim report (cached per save, per aim mode). With the coming harvest's time
 *  in the options (launchSecs, helper aim) it is the run the score is: the stock the tiles hold at that launch, the town
 *  ticking in flight (8 Dec: flown on the save's hours-old stock, a search's pick lost 10 of 19 workers in the replay
 *  and 5 in the run the search had scored); otherwise the tiles hold what the save records. "Helper aims" plays the
 *  helper's own run: the one exact harvest in the game's 32-bit physics at its fixed
 *  frame time, the run the helper's forecast is (5 Dec, harvest job 1c0dee: the hand-aim model this used for both modes,
 *  64-bit with jittered frames, lost all 17 workers in a pocket at that launch where the game and the exact run lost
 *  none, so the playback showed them vanishing). "By hand" plays one harvest of the hand-aim model. Each mode's bundle
 *  is kept: switching back and forth simulates each only once. */
export function harvestFor(layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts, town: Town | null): Promise<HarvestBundle> {
  const o: ScoreOpts = opts.aim === 'scripted' ? opts : { ...opts, aim: 'human' };
  return bundles(town, stableKey([layout, planned, o]), () =>
    Promise.all([engine.harvestView(layout, planned, { ...o, replayStock: 'save' }), engine.aimView(layout, planned, o)])
      .then(([view, aim]) => ({ view, aim, replay: toReplay(view, town) })));
}

/** A layout's score, worked out once per save and kept: asked again (the aim switched there and back, a sheet opened
 *  again), the answer is the same promise. Not for drag previews, whose layouts are asked for once. */
export function evaluateOnce(layout: Layout, planned: PlannedBuilding[], opts: ScoreOpts, town: Town | null): Promise<Evaluation> {
  return scores(town, stableKey([layout, planned, opts]), () => engine.evaluate(layout, planned, opts));
}

export interface ReplayFrame {
  layers: Layers;
  /** units taken so far, per resource, plus gold and build points */
  got: Record<string, number>;
  bounces: number;
  speed: number;
  left: number;
  out: number;
  /** workers that left the field before the clock ran out (out of bounds: lost to this harvest) */
  lost: number;
}

/** How long a worker that leaves the field (its path ends 'returned': past a bound line, lost to the harvest) is still
 *  drawn flying on along its last heading and fading, with a "lost" mark where it left, so it is seen leaving instead of
 *  vanishing (5 Dec: a launch into a pocket lost every worker under the bottom wall within seconds, and the replay showed
 *  them simply disappear). */
export const LEAVE_SECS = 0.8;
const LOST_COLOUR = '#ff8a65';

/** A worker that has left the field, as drawn dt seconds after it left (dt < LEAVE_SECS): its ball on along its last
 *  heading, fading, the trail's last leg and the "lost" mark. */
function leaving(pts: PathPoint[], c: string, dt: number, trailLen: number): { ball: Ball; trail: Trail; pop: Pop } {
  const n = pts.length;
  const last = pts[n - 1], prev = pts[Math.max(0, n - 2)];
  const seg = last[2] - prev[2];
  const [vx, vy] = seg > 0 ? [(last[0] - prev[0]) / seg, (last[1] - prev[1]) / seg] : [0, 0];
  const x = last[0] + vx * dt, y = last[1] + vy * dt;
  const tr: [number, number][] = [];
  for (let j = Math.max(0, n - trailLen); j < n; j++) tr.push([pts[j][0], pts[j][1]]);
  tr.push([x, y]);
  return {
    ball: { x, y, c, a: 1 - dt / LEAVE_SECS },
    trail: { pts: tr, c },
    pop: { x: last[0], y: last[1] + 0.3, text: 'lost', age: dt / LEAVE_SECS, c: LOST_COLOUR },
  };
}

/** The picture at time t (seconds since the first launch). */
export function replayFrame(rep: Replay, t: number, buildings: BuildingView[], trailLen = 40): ReplayFrame {
  const balls: Ball[] = [];
  const trails: Trail[] = [];
  const gone: Pop[] = [];
  let bounces = 0, speedSum = 0, out = 0, lost = 0;
  rep.workers.forEach((w, k) => {
    const pts = w.path;
    if (!pts.length || t < pts[0][2]) return;
    const c = WORKER_COLOURS[k % WORKER_COLOURS.length];
    let i = 0;
    while (i + 1 < pts.length && pts[i + 1][2] <= t) i++;
    for (let j = 1; j <= i; j++) if (pts[j][3] != null) bounces++;
    const ended = i >= pts.length - 1;
    let x: number, y: number;
    if (ended) {
      if (w.end === 'returned') {
        lost++;
        const dt = t - pts[pts.length - 1][2];
        if (dt < LEAVE_SECS) {
          const g = leaving(pts, c, dt, trailLen);
          balls.push(g.ball);
          trails.push(g.trail);
          gone.push(g.pop);
        }
        return;
      }
      [x, y] = [pts[pts.length - 1][0], pts[pts.length - 1][1]];
    } else {
      const a = pts[i], b = pts[i + 1];
      const f = b[2] > a[2] ? (t - a[2]) / (b[2] - a[2]) : 1;
      x = a[0] + (b[0] - a[0]) * f;
      y = a[1] + (b[1] - a[1]) * f;
    }
    out++;
    let sp = w.speed;
    for (let j = i; j >= 1; j--) if (pts[j][4] != null) { sp = pts[j][4]!; break; }
    speedSum += sp;
    balls.push({ x, y, c });
    const tr: [number, number][] = pts.slice(Math.max(0, i - trailLen + 1), i + 1).map((p) => [p[0], p[1]]);
    tr.push([x, y]);
    trails.push({ pts: tr, c });
  });

  const held = new Map<number, number>(Object.entries(rep.stock).map(([id, v]) => [Number(id), v.held]));
  const added = new Map<number, number>();
  const got: Record<string, number> = {};
  const pops: Pop[] = [];
  const bc = new Map(buildings.map((b) => [b.id, centre(b.cells)]));
  for (const [te, , id, kind, amt] of rep.events) {
    if (te > t) break;
    if (kind === 'take') {
      held.set(id, Math.max(0, (held.get(id) ?? 0) - amt));
      const r = rep.stock[id]?.res ?? 'kStone';
      got[r] = (got[r] ?? 0) + amt;
    } else if (kind === 'bp') {
      added.set(id, (added.get(id) ?? 0) + amt);
      got.bp = (got.bp ?? 0) + amt;
    } else {
      got.kGold = (got.kGold ?? 0) + amt;
    }
    const age = (t - te) / 1.1;
    if (age < 1) {
      const c = bc.get(id);
      if (c) pops.push({ x: c[0], y: c[1] + 0.3, text: `+${amt}`, age, c: kind === 'gold' ? '#ffd54f' : kind === 'bp' ? '#ffdca0' : '#f1e6cc' });
    }
  }
  const stock = new Map<number, number>();
  for (const [id, h] of held) {
    const s = rep.stock[id];
    stock.set(id, h / Math.max(1, s?.cap ?? h, s?.held ?? 0));
  }
  const built = new Map<number, number>();
  for (const [id, need] of Object.entries(rep.need)) built.set(Number(id), (added.get(Number(id)) ?? 0) / Math.max(1, need));

  pops.push(...gone);
  // worker speed in world units per second; the map counts in tiles (1 tile = 1.125 world units)
  return {
    layers: { balls, trails, stock, built, pops, launchX: rep.launchX },
    got, bounces, speed: out ? speedSum / out : 0, left: Math.max(0, rep.duration - t), out, lost,
  };
}

/** replayFrame for a replay that plays forward: the same frame at each t, but each call only walks the path points and
 *  events since the last one (a 20,000-hit harvest walked every one of them from the start, for each map, every frame).
 *  A t before the last one starts again from the beginning. */
export class ReplayCursor {
  private t = -Infinity;
  private idx: number[] = [];
  private bounces: number[] = [];
  private ev = 0;
  private held = new Map<number, number>();
  private added = new Map<number, number>();
  private got: Record<string, number> = {};
  private readonly bc: Map<number, [number, number]>;

  constructor(readonly rep: Replay, readonly buildings: BuildingView[], readonly trailLen = 40) {
    this.bc = new Map(buildings.map((b) => [b.id, centre(b.cells)]));
    this.reset();
  }

  private reset() {
    this.t = -Infinity;
    this.idx = this.rep.workers.map(() => 0);
    this.bounces = this.rep.workers.map(() => 0);
    this.ev = 0;
    this.held = new Map(Object.entries(this.rep.stock).map(([id, v]) => [Number(id), v.held]));
    this.added = new Map();
    this.got = {};
  }

  at(t: number): ReplayFrame {
    const rep = this.rep;
    if (t < this.t) this.reset();
    this.t = t;
    const balls: Ball[] = [];
    const trails: Trail[] = [];
    const gone: Pop[] = [];
    let bounces = 0, speedSum = 0, out = 0, lost = 0;
    rep.workers.forEach((w, k) => {
      const pts = w.path;
      if (!pts.length || t < pts[0][2]) return;
      const c = WORKER_COLOURS[k % WORKER_COLOURS.length];
      let i = this.idx[k], nb = this.bounces[k];
      while (i + 1 < pts.length && pts[i + 1][2] <= t) { i++; if (pts[i][3] != null) nb++; }
      this.idx[k] = i;
      this.bounces[k] = nb;
      bounces += nb;
      const ended = i >= pts.length - 1;
      let x: number, y: number;
      if (ended) {
        if (w.end === 'returned') {
          lost++;
          const dt = t - pts[pts.length - 1][2];
          if (dt < LEAVE_SECS) {
            const g = leaving(pts, c, dt, this.trailLen);
            balls.push(g.ball);
            trails.push(g.trail);
            gone.push(g.pop);
          }
          return;
        }
        [x, y] = [pts[pts.length - 1][0], pts[pts.length - 1][1]];
      } else {
        const a = pts[i], b = pts[i + 1];
        const f = b[2] > a[2] ? (t - a[2]) / (b[2] - a[2]) : 1;
        x = a[0] + (b[0] - a[0]) * f;
        y = a[1] + (b[1] - a[1]) * f;
      }
      out++;
      let sp = w.speed;
      for (let j = i; j >= 1; j--) if (pts[j][4] != null) { sp = pts[j][4]!; break; }
      speedSum += sp;
      balls.push({ x, y, c });
      const tr: [number, number][] = [];
      for (let j = Math.max(0, i - this.trailLen + 1); j <= i; j++) tr.push([pts[j][0], pts[j][1]]);
      tr.push([x, y]);
      trails.push({ pts: tr, c });
    });

    const evs = rep.events;
    for (; this.ev < evs.length && evs[this.ev][0] <= t; this.ev++) {
      const [, , id, kind, amt] = evs[this.ev];
      if (kind === 'take') {
        this.held.set(id, Math.max(0, (this.held.get(id) ?? 0) - amt));
        const r = rep.stock[id]?.res ?? 'kStone';
        this.got[r] = (this.got[r] ?? 0) + amt;
      } else if (kind === 'bp') {
        this.added.set(id, (this.added.get(id) ?? 0) + amt);
        this.got.bp = (this.got.bp ?? 0) + amt;
      } else {
        this.got.kGold = (this.got.kGold ?? 0) + amt;
      }
    }
    // the +n pops: the events of the last 1.1 s, oldest first
    const pops: Pop[] = [];
    let j = this.ev - 1;
    while (j >= 0 && (t - evs[j][0]) / 1.1 < 1) j--;
    for (j++; j < this.ev; j++) {
      const [te, , id, kind, amt] = evs[j];
      const c = this.bc.get(id);
      if (c) pops.push({ x: c[0], y: c[1] + 0.3, text: `+${amt}`, age: (t - te) / 1.1, c: kind === 'gold' ? '#ffd54f' : kind === 'bp' ? '#ffdca0' : '#f1e6cc' });
    }
    pops.push(...gone);
    const stock = new Map<number, number>();
    for (const [id, h] of this.held) {
      const s = rep.stock[id];
      stock.set(id, h / Math.max(1, s?.cap ?? h, s?.held ?? 0));
    }
    const built = new Map<number, number>();
    for (const [id, need] of Object.entries(rep.need)) built.set(Number(id), (this.added.get(Number(id)) ?? 0) / Math.max(1, need));
    return {
      layers: { balls, trails, stock, built, pops, launchX: rep.launchX },
      got: { ...this.got }, bounces, speed: out ? speedSum / out : 0, left: Math.max(0, rep.duration - t), out, lost,
    };
  }
}

/** The game's aim preview for the exact launch: from the launch spot to the first thing the first worker hits, and
 *  the angle window that still first touches the same face. */
export function aimLine(rep: Replay, aim: AimViewResult | null) {
  const p = rep.workers[0]?.path;
  if (!p || p.length < 2) return null;
  const w = aim?.aim.landmark.window_deg;
  return { from: [p[0][0], p[0][1]] as [number, number], to: [p[1][0], p[1][1]] as [number, number],
    angleDeg: aim?.launchExact.angle_deg ?? Math.atan2(p[1][1] - p[0][1], p[1][0] - p[0][0]) * 180 / Math.PI,
    window: w ? [w[0], w[1]] as [number, number] : undefined };
}

export type { HarvestCheck };

/** The aiming guide for a layout: the exact launch, the first touch of the preview line (the first worker's first
 *  bounce of the traced harvest, which starts at exactly that launch), and the landmark window. */
export function aimGuide(b: HarvestBundle): AimGuide | null {
  const p = b.replay.workers[0]?.path;
  if (!p || !p.length) return null;
  const lm = b.aim.aim.landmark;
  const first = p.find((q, i) => i > 0 && q[3] != null);
  const hitId = first && typeof first[3] === 'number' ? first[3] : null;
  const strip = (s: string) => s.replace(/ #\d+/g, '');
  return {
    stand: [p[0][0], p[0][1]], angleDeg: b.aim.launchExact.angle_deg,
    hit: first ? [first[0], first[1]] : null, hitId,
    window: lm.window_deg ? [lm.window_deg[0], lm.window_deg[1]] : null,
    target: strip(lm.target), standText: strip(lm.stand), xWorld: b.aim.launchExact.x_world,
  };
}
