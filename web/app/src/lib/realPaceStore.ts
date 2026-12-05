// The real-day pace for the town on the page (lib/realPace.ts): the helper's harvest log, read again whenever the save
// changes, and the browser's own mark for every save the page opens.
import { effect, signal } from '@preact/signals';
import type { Helper } from '../helper/client';
import { demo, helper, helperStatus, saveSource, town } from '../state';
import { bestPace, helperPointsFor, type RealPace } from './realPace';
import { remember, wallPoints } from './saveHistory';

/** The helper's points (epoch s -> ms), read again whenever the save changes; null: no helper, or an older one. */
export const helperHarvests = signal<{ h: Helper; points: [number, number][] } | null>(null);

effect(() => {
  const t = town.value;
  const h = helper.value;
  const can = !!helperStatus.value?.harvests && !!h?.harvests && !h.mock;
  // the browser's own mark for every save the page opens (not only when a sheet asks for the pace)
  if (t && !demo.value) remember(t);
  if (!t || !h || !can) { if (helperHarvests.peek()?.h !== h) helperHarvests.value = null; return; }
  h.harvests!().then(
    (pts) => { if (helper.peek() === h) helperHarvests.value = { h, points: pts.map(([s, n]) => [s * 1000, n] as [number, number]) }; },
    () => { /* the fallbacks stand */ },
  );
});

/** The pace for the town on the page now, or null (then the page rate x 24). */
export function currentPace(now = Date.now()): RealPace | null {
  const t = town.value;
  if (!t) return null;
  const src = saveSource.value;
  const hh = helperHarvests.value;
  const hp = helperPointsFor({ demo: demo.value, fromHelper: src?.kind === 'helper' && src.h === helper.value,
    sameHelper: !!hh && hh.h === helper.value, points: hh?.points ?? null });
  if (demo.value) return null;
  return bestPace(hp, wallPoints(t), now);
}
