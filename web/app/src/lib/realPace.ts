// Harvests a real day of the player's own play, for the re-roll paybacks in days (lib/reroll.ts paceOf). The save counts
// harvests but holds no wall clock (its WorldTime counts play and offline time in steps), so the pace comes from the
// times saves were written, best first:
//   1. the helper's harvest log (helper/harvestlog.py, GET /api/harvests): every save it read, at the file's write time,
//      and its backups' saves, so it can know days the page was never open;
//   2. the browser's save marks (lib/saveHistory.ts), each with the wall clock the page first saw that save;
//   3. none with a day of data: the page's harvests an hour x 24, labelled as that (lib/reroll.ts).
// Over the last 7 days: harvests between the oldest point in the window and the newest, per day of the time between.

export const DAY_MS = 86_400_000;
/** The span measured: the last 7 days. */
export const WINDOW_DAYS = 7;
/** A source counts only once its points span this much: a day holds sleep and work, an hour of play would overstate. */
export const MIN_SPAN_DAYS = 1;

export interface RealPace { perDay: number; days: number; harvests: number; source: 'helper' | 'browser' }

/** The pace over the last WINDOW_DAYS from [wall ms, harvests] points, or null when they span under MIN_SPAN_DAYS. */
export function realPace(points: [number, number][], source: RealPace['source'], now = Date.now()): RealPace | null {
  const ok = points.filter(([t, h]) => Number.isFinite(t) && Number.isFinite(h) && t <= now + 3_600_000);
  if (!ok.length) return null;
  const n = ok.reduce((a, b) => (b[0] > a[0] ? b : a));
  const win = ok.filter(([t, h]) => t >= now - WINDOW_DAYS * DAY_MS && t <= n[0] && h <= n[1]);
  if (!win.length) return null;
  const o = win.reduce((a, b) => (b[0] < a[0] ? b : a));
  const days = (n[0] - o[0]) / DAY_MS;
  if (days < MIN_SPAN_DAYS) return null;
  const harvests = n[1] - o[1];
  return { perDay: harvests / days, days, harvests, source };
}

/** The best source with a day of data: the helper's log, else the browser's marks. */
export function bestPace(helperPoints: [number, number][] | null, browserPoints: [number, number][], now = Date.now()): RealPace | null {
  return (helperPoints ? realPace(helperPoints, 'helper', now) : null) ?? realPace(browserPoints, 'browser', now);
}

/** "at your 23 harvests a day, last 7 days" */
export function paceLabel(p: RealPace): string {
  const d = Math.max(1, Math.round(Math.min(p.days, WINDOW_DAYS)));
  const n = Math.round(p.perDay);
  return `at your ${n.toLocaleString('en-US')} harvest${n === 1 ? '' : 's'} a day, last ${d === 1 ? 'day' : `${d} days`}`;
}

/** The helper's history counts only for a save the page read from that same helper: not another player's file, another
 *  slot or the sample town (Codex, PR #303); otherwise the town's own browser marks. */
export function helperPointsFor(o: { demo: boolean; fromHelper: boolean; sameHelper: boolean; points: [number, number][] | null }): [number, number][] | null {
  return !o.demo && o.fromHelper && o.sameHelper ? o.points : null;
}
