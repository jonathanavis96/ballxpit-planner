/**
 * The pocket check of tools/layout.py (`pocket_check`, harvest_sim `pocket_spans`, 2 Dec): does a layout trap a worker?
 * A worker whose bounces stay inside a 2 x 2 tile box for more than 4 s of harvest clock is trapped (harvest 6, the
 * Guild Hall pocket: dozens of bounces a second in one spot until the clock ends). 12 simulated harvests over the aim
 * mode's spread (seed 11) around the launch, at the tiles' mean stock. The same harvests as Python's (the loop is
 * bit-identical), so the counts match `pocket_check`.
 */
import type { Launch } from "../types.js";
import { type Bld } from "./geometry.js";
import { type RunEvent, BOTTOM, Field, aimLaunches, pack, run, sampleStock, townBonuses, TILE } from "./harvest.js";
import type { ScoreCtx } from "./score.js";
import { type AimMode, aimSpecOf, fullLaunch, stageCrew, stockModel } from "./sim.js";

export const POCKET_BOX = 2 * TILE;
export const POCKET_SECS = 4.0;

/** One worker's longest stay in a box: seconds, from t0 to t1, and the shapes (layout indices; walls < 0) it bounced on. */
export type PocketSpan = [number, number, number, number[]];

/**
 * harvest_sim.pocket_spans over traced paths: per worker the longest stretch in which every bounce stays inside a
 * box x box square. `paths` are run(..., trace) paths ([x, y, t]: the launch point, every bounce, the exit or the
 * clock's end); `shapes` the shape each bounce hit, in the same order (optional). Only the bounces count, as in
 * Python's log: the launch point and the last point are dropped.
 */
export function pocketSpans(paths: [number, number, number][][], shapes: number[][] | null = null, box = POCKET_BOX): PocketSpan[] {
  return paths.map((path, w) => {
    const p = path.slice(1, -1);
    const sh = shapes?.[w] ?? [];
    let best: PocketSpan = [0, 0, 0, []];
    // monotonic deques of indices: min x, max x, min y, max y
    const qs: { q: number[]; key: 0 | 1; low: boolean }[] = [
      { q: [], key: 0, low: true }, { q: [], key: 0, low: false }, { q: [], key: 1, low: true }, { q: [], key: 1, low: false },
    ];
    let i = 0;
    for (let j = 0; j < p.length; j++) {
      for (const { q, key, low } of qs) {
        while (q.length && (low ? p[q[q.length - 1]][key] >= p[j][key] : p[q[q.length - 1]][key] <= p[j][key])) q.pop();
        q.push(j);
      }
      while (p[qs[1].q[0]][0] - p[qs[0].q[0]][0] > box || p[qs[3].q[0]][1] - p[qs[2].q[0]][1] > box) {
        i++;
        for (const { q } of qs) while (q.length && q[0] < i) q.shift();
      }
      if (p[j][2] - p[i][2] > best[0]) {
        best = [p[j][2] - p[i][2], p[i][2], p[j][2], [...new Set(sh.slice(i, j + 1))].sort((a, b) => a - b)];
      }
    }
    return best;
  });
}

export interface PocketCheck {
  runs: number;
  /** runs in which a worker stays in a pocket longer than secs */
  trapped: number;
  secs: number;
  worst: { secs: number; char: string; run: number; shapes: string[] } | null;
  text: string;
}

/** layout.pocket_check: runs simulated harvests of L's built stage over the aim mode's spread (seed 11). */
export function pocketCheck(ctx: ScoreCtx, L: Bld[], tiles: Set<number>, launch: Launch, runs = 12, mode?: AimMode,
  secs = POCKET_SECS, buildAll = false): PocketCheck {
  const stage = L.map((b) => buildAll || !b.planned);
  const bmask = new Uint32Array(Math.max(1, (L.length + 31) >>> 5));
  stage.forEach((v, i) => { if (v) bmask[i >>> 5] |= 1 << (i & 31); });
  const field = new Field(ctx.gd, L, tiles, ctx.town, stage, { staff: ctx.staff });
  const [ce, sm] = townBonuses(ctx.gd, L, stage);
  const full = fullLaunch(ctx.town, launch);
  const crew = stageCrew(ctx, L, bmask, full);
  const stock = sampleStock(stockModel(ctx, L, tiles, buildAll));
  const P = pack(field, crew, stock, ce, sm);
  const m = mode ?? ctx.aim;
  let trapped = 0;
  let worst: PocketCheck["worst"] = null;
  aimLaunches([full.x, full.aim], runs, aimSpecOf(ctx, m), 11).forEach(([lx, [ax, ay]], k) => {
    const events: RunEvent[] = [];
    const r = run(P, lx, ax, ay, k, true, null, null, events);
    const shapes: number[][] = crew.map(() => []);
    for (const [, w, s, kind] of events) if (kind === 0) shapes[w].push(s);
    const sp = pocketSpans(r.paths!, shapes);
    if (sp.some((v) => v[0] > secs)) trapped++;
    sp.forEach((v, w) => {
      if (!worst || v[0] > worst.secs) {
        worst = {
          secs: v[0], char: crew[w].char, run: k,
          shapes: v[3].map((s) => (s < 0 ? (s === BOTTOM ? "the bottom wall" : "the town wall") : `${ctx.gd.buildings[L[s].type].name ?? L[s].type} #${L[s].id}`)),
        };
      }
    });
  });
  const w = worst as PocketCheck["worst"];
  const text = `${trapped} of ${runs} simulated harvests (${m} aim) trap a worker in a pocket for more than ${secs} s`
    + (w && w.secs > secs ? `; worst: ${w.char} for ${w.secs.toFixed(1)} s against ${w.shapes.join(", ")}` : "");
  return { runs, trapped, secs, worst: w, text };
}
