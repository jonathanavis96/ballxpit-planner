import { useEffect, useState } from 'preact/hooks';

/** A promise's value as component state. `keep` holds the last value while the next one loads (no flicker). */
export function useAsync<T>(make: () => Promise<T> | null, deps: unknown[], keep = false): { value: T | null; error: string | null } {
  const [st, setSt] = useState<{ value: T | null; error: string | null }>({ value: null, error: null });
  useEffect(() => {
    const p = make();
    if (!p) { setSt({ value: null, error: null }); return; }
    let live = true;
    if (!keep) setSt({ value: null, error: null });
    p.then((v) => { if (live) setSt({ value: v, error: null }); }).catch((e) => { if (live) setSt({ value: null, error: (e as Error).message }); });
    return () => { live = false; };
  }, deps);
  return st;
}
