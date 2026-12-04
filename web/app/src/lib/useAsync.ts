import { untracked } from '@preact/signals';
import { useEffect, useMemo, useState } from 'preact/hooks';

type St<T> = { value: T | null; error: string | null };

/** What each promise settled to, once it has: a promise asked for again (a cached harvest, score or move order, a sheet
 *  opened again) is shown at its first paint, not after a frame of "Simulating…". */
const settled = new WeakMap<Promise<unknown>, St<unknown>>();
export function track<T>(p: Promise<T>): Promise<T> {
  if (!settled.has(p)) {
    p.then((value) => { settled.set(p, { value, error: null }); }, (e) => { settled.set(p, { value: null, error: (e as Error).message }); });
  }
  return p;
}
export function settledOf<T>(p: Promise<T> | null): St<T> | undefined {
  return p ? settled.get(p) as St<T> | undefined : undefined;
}

/** A promise's value as component state. `keep` holds the last value while the next one loads (no flicker). The promise
 *  is asked for while rendering (outside signal tracking): one that has settled before (a cached answer) is shown at
 *  once. */
export function useAsync<T>(make: () => Promise<T> | null, deps: unknown[], keep = false): St<T> {
  const p = useMemo(() => { const q = untracked(make); return q ? track(q) : null; }, deps);
  const [st, setSt] = useState<St<T> & { for: Promise<T> | null }>(() => ({ ...(settledOf(p) ?? { value: null, error: null }), for: p }));
  useEffect(() => {
    if (!p) return;
    let live = true;
    p.then((v) => { if (live) setSt({ value: v, error: null, for: p }); }).catch((e) => { if (live) setSt({ value: null, error: (e as Error).message, for: p }); });
    return () => { live = false; };
  }, [p]);
  if (st.for === p) return st;
  if (!p) return { value: null, error: null };
  return settledOf(p) ?? (keep ? { value: st.value, error: null } : { value: null, error: null });
}
