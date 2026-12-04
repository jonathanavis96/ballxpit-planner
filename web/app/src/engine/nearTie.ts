/** The final pick between the searches' bests, as layout.py's pick_final ranks its rows (onesearch2, 5 Dec): build first,
 *  unlock first, then the check (in helper aim the one exact run); and in helper aim at the coming harvest's stock, a near
 *  tie at the top broken by the next harvests (layout.py TIE_SHARE / NEXT_HARVESTS, next_harvest_scores; engine-rs
 *  keep::TIE_SHARE): among the acceptable bests within TIE_SHARE of the best one exact run, the one whose next harvests
 *  score best on average (each search's nextMean, engine-rs sim::next_harvests). */
export const TIE_SHARE = 0.005;

export interface Ranked { rank?: [number, number, number]; total: number; nextMean?: number }

/** The sort key (smaller first) of each reply; `byTotal`: rank by the search's total under build first and unlock first
 *  (planned buildings), else by the check. */
export function pickKeys(rs: Ranked[], byTotal: boolean): number[][] {
  const keys = rs.map((r) => [r.rank?.[0] ?? 0, r.rank?.[1] ?? 0, byTotal || !r.rank ? -r.total : r.rank[2], 0]);
  if (byTotal) return keys;
  // the acceptable ones with a check (layout.py: ok rows with a one-run score)
  const ok = rs.map((r, i) => (r.rank && r.rank[0] === 0 && r.rank[1] === 0 ? i : -1)).filter((i) => i >= 0);
  if (ok.length < 2) return keys;
  const top = Math.max(...ok.map((i) => -keys[i][2]));
  const tied = ok.filter((i) => -keys[i][2] >= top - TIE_SHARE * Math.abs(top));
  if (tied.length < 2) return keys;
  for (const i of tied) {
    const nm = rs[i].nextMean;
    // layout.py _pick_rank: (1, tie_top, next_mean) for a tied row with next harvests, else its own one run
    if (nm !== undefined && Number.isFinite(nm)) keys[i] = [0, 0, -top, -nm];
    else keys[i] = [keys[i][0], keys[i][1], keys[i][2], Infinity];
  }
  return keys;
}

/** The index of the reply the pick takes (the first of equal keys). */
export function pickIndex(rs: Ranked[], byTotal: boolean): number {
  const keys = pickKeys(rs, byTotal);
  const before = (a: number[], b: number[]) => { const i = a.findIndex((v, j) => v !== b[j]); return i >= 0 && a[i] < b[i]; };
  let best = 0;
  for (let i = 1; i < keys.length; i++) if (before(keys[i], keys[best])) best = i;
  return best;
}
