// The best layout of the last search, in the browser's storage under the save it was found for. A search's result lived
// only in the page: a tab that froze or was closed before "Use this layout" lost it (4 Dec, a player's 120 s search).
import { signal, type Signal } from '@preact/signals';
import { staffPlanOf, type AimMode, type Layout, type PlannedBuilding, type SearchOpts, type SearchProgress, type SearchResult, type StaffPlan, type WorldLaunch } from '../engine/types';

export interface StoredFound extends StaffPlan {
  /** SHA-1 of the save's bytes */
  sha1: string;
  at: number;
  layout: Layout; planned: PlannedBuilding[];
  launch?: WorldLaunch; staff?: Record<number, string>;
  aim?: AimMode;
  iters: number;
  /** the search ran to its end or was stopped, and its result was shown */
  ended: boolean;
}

const KEY = 'foundLayout';

function read(): StoredFound | null {
  try {
    const f = JSON.parse(localStorage.getItem(KEY) ?? 'null') as StoredFound | null;
    return f && typeof f.sha1 === 'string' && f.layout && Array.isArray(f.planned) ? f : null;
  } catch { return null; }
}
export const storedFound = signal<StoredFound | null>(read());

function write(f: StoredFound | null) {
  storedFound.value = f;
  try {
    if (f) localStorage.setItem(KEY, JSON.stringify(f)); else localStorage.removeItem(KEY);
  } catch { /* storage full or off: kept for this page only */ }
}
/** Forget the kept layout (Discard). */
export const forgetFound = () => write(null);

/** Keeps what one search finds: at most every 2 s while it runs, and its result. */
export function foundKeeper(sha1: Signal<string | null>, opts: Pick<SearchOpts, 'aim'>) {
  const sha = sha1.value;
  let last = -Infinity, best = -Infinity, phase = 1, mine = false;
  // what an earlier search found for this save: put back if this one ends with nothing
  const before = storedFound.value && storedFound.value.sha1 === sha ? storedFound.value : null;
  const put = (f: Omit<StoredFound, 'sha1' | 'at' | 'aim'>) => {
    if (sha) { mine = true; write({ sha1: sha, at: Date.now(), aim: opts.aim, ...f }); }
  };
  return {
    progress(p: SearchProgress) {
      const f = p.found;
      // the planned buildings' own search scores on another scale: its first layout replaces the main search's
      if (p.phase === 2 && phase !== 2) { phase = 2; best = -Infinity; last = -Infinity; }
      // the start layout itself is nothing found: only once the best moved a building
      if (!f || !(f.total > best) || !p.changed?.length || p.elapsedMs - last < 2000) return;
      last = p.elapsedMs;
      best = f.total;
      put({ layout: f.layout, planned: f.planned, launch: f.launch, staff: f.staff, ...staffPlanOf(f), iters: p.iters, ended: false });
    },
    result(r: SearchResult) {
      // nothing moved, nothing placed and nobody changes work: nothing to keep
      if (!r.evaluation.relations?.moved?.length && !r.planned.length && !r.staffingChanges?.length) {
        if (mine) write(before);
        return;
      }
      put({ layout: r.layout, planned: r.planned, launch: r.evaluation.sim?.launch ?? r.launch, staff: r.evaluation.sim?.staff, ...staffPlanOf(r.staffing ? r : r.evaluation.sim), iters: r.iters, ended: true });
    },
  };
}
