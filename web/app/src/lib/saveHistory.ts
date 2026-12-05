// Harvests a game day of recent play, for the Market's price (Buy next). A game day passes only when a run finishes
// (BuildingMgr.PassDay), so a player who harvests every ~10 min between runs makes many a day, and the save's lifetime
// average (harvests / CurDay) is history. The page keeps a point for each save it sees (game day, harvests, hours of
// play) in the browser and measures the recent rate from them, as engine-rs economy::recent_harvests_per_day does (the
// same rule; its tests and these use the same numbers).
//
// Points of another game (another save slot, another player) must never count: the save holds no game id the page
// reads, so a point counts only when it can be the same game earlier: its characters unlocked in the same order (a
// prefix of this save's CharUnlockOrder, which only grows) and none of its counters above this save's (game day,
// harvests, play time, runs, kills, gold ever). Anything else is left out, and with no earlier day left the engine takes
// the save's lifetime average.

/** [game day, harvests, seconds of play (Stats.PlayTime)] */
export type SavePoint = [number, number, number];

/** What the browser keeps of a save: its point, the counters that only grow, its unlock order, and (marks since 5 Dec)
 *  `w`, the wall clock (epoch ms) the page first saw it: the real-day pace (lib/realPace.ts). */
export interface SaveMark { p: SavePoint; k: number[]; u: string[]; w?: number }

interface SaveLike { cur_day: unknown; num_harvests: unknown; stats: Record<string, unknown>;
  total_resources_ever?: Record<string, number>; char_unlock_order?: string[] }

const KEY = 'bxpSaveMarks';
/** Marks kept (the oldest go first). */
const MAX_MARKS = 400;
/** The span measured: the saves of the last 12 hours of play. */
export const WINDOW_S = 12 * 3600;

export function markOf(t: SaveLike): SaveMark | null {
  const p: SavePoint = [Number(t.cur_day), Number(t.num_harvests), Number(t.stats?.PlayTime)];
  if (!p.every((x) => Number.isFinite(x)) || p[2] <= 0) return null;
  const k = [Number(t.stats?.NumBattlesPlayed ?? 0), Number(t.stats?.NumKills ?? 0), Number(t.total_resources_ever?.kGold ?? 0)]
    .map((x) => (Number.isFinite(x) ? x : 0));
  return { p, k, u: Array.isArray(t.char_unlock_order) ? t.char_unlock_order.map(String) : [] };
}

/** `a` can be an earlier save of `b`'s game. */
export function sameGameBefore(a: SaveMark, b: SaveMark): boolean {
  return a.u.length > 0 && a.u.length <= b.u.length && a.u.every((c, i) => b.u[i] === c)
    && a.p.every((x, i) => x <= b.p[i]!) && a.k.every((x, i) => x <= (b.k[i] ?? 0));
}

/** The recent rate: [harvests a game day, game days, harvests] of the span used; without an earlier day, today so far
 *  when it beats the lifetime average (harvests / game day), else null. */
export function recentHarvestsPerDay(points: SavePoint[], windowS = WINDOW_S): [number, number, number] | null {
  const ok = points.filter((p) => p.every((x) => Number.isFinite(x)));
  if (!ok.length) return null;
  const n = ok.reduce((a, b) => (b[2] > a[2] ? b : a));
  const mine = ok.filter((p) => p[0] <= n[0] && p[1] <= n[1] && p[2] <= n[2]);
  const earlier = mine.filter((p) => p[0] < n[0]);
  const firstToday = mine.filter((p) => p[0] === n[0]).reduce((a, b) => (b[2] < a[2] ? b : a), n);
  const today = n[1] - firstToday[1];
  // no earlier day seen yet (5 Dec: the page went live mid-day, every save it kept was of that day, and it fell back to
  // the lifetime ~2.6 a day while he made 30): today so far, when it is more than the lifetime average
  if (!earlier.length) return n[0] > 0 && today > n[1] / n[0] ? [today, 1, today] : null;
  const prev = earlier.reduce((a, b) => (b[2] > a[2] ? b : a));
  const inWin = earlier.filter((p) => p[2] >= n[2] - windowS);
  const o = inWin.length ? inWin.reduce((a, b) => (b[2] < a[2] ? b : a)) : prev;
  const days = n[0] - o[0], harvests = n[1] - o[1];
  if (today > harvests / days) return [today, 1, today];
  return [harvests / days, days, harvests];
}

function load(): SaveMark[] {
  if (typeof localStorage === 'undefined') return [];
  try {
    const v = JSON.parse(localStorage.getItem(KEY) ?? '[]') as unknown;
    return Array.isArray(v) ? v.filter((m): m is SaveMark => !!m && Array.isArray(m.p) && m.p.length === 3 && Array.isArray(m.k) && Array.isArray(m.u)) : [];
  } catch {
    return [];
  }
}

/** [wall clock ms, harvests] of `t`'s game, from the marks that carry a wall clock (lib/realPace.ts). */
export function wallPoints(t: SaveLike): [number, number][] {
  const m = markOf(t);
  if (!m) return [];
  return load().filter((q) => q.w != null && Number.isFinite(q.w) && sameGameBefore(q, m)).map((q) => [q.w!, q.p[1]] as [number, number]);
}

/** The points of `mine`'s game among `marks` (itself included). */
export function pointsOfGame(marks: SaveMark[], mine: SaveMark): SavePoint[] {
  return [...marks.filter((m) => sameGameBefore(m, mine)).map((m) => m.p), mine.p];
}

/** Keep the save's mark (once, with the wall clock it was first seen at) and give the points of its game. */
export function remember(t: SaveLike, now = Date.now()): SavePoint[] {
  const m = markOf(t);
  if (!m) return [];
  m.w = now;
  let marks = load();
  if (!marks.some((q) => q.p.every((x, i) => x === m.p[i]) && q.u.join() === m.u.join())) {
    marks = [...marks, m].sort((a, b) => a.p[2] - b.p[2]).slice(-MAX_MARKS);
    if (typeof localStorage !== 'undefined') {
      try { localStorage.setItem(KEY, JSON.stringify(marks)); } catch { /* storage full: measured without it */ }
    }
  }
  return pointsOfGame(marks, m);
}

/** Buy next's harvests a game day and the words for it, for a save (null: the engine takes the save's lifetime). */
export function harvestsPerDay(t: SaveLike): { rate: number; source: string } | null {
  const r = recentHarvestsPerDay(remember(t));
  if (!r) return null;
  const [rate, days, harvests] = r;
  return { rate, source: days === 1 && harvests === rate ? `${harvests} harvests so far in today's game day` : `${harvests} harvests in your last ${days} game days` };
}
