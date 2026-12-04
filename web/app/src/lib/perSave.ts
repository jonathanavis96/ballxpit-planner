// Answers kept per loaded save: every load gives a new Town, and a newer save with the same positions still has other
// stock, construction, upgrades and launch, so it never reuses another save's answers.
import type { Town } from '../engine';

/** JSON with every object's keys sorted: the key of a layout and its options does not depend on the order they were
 *  written in. Every option is in it, not a chosen few: the aim report depends on the scoring settings too (goal,
 *  harvests per hour, site minimum, values), and an option added later must not be missed. */
export function stableKey(v: unknown): string {
  return JSON.stringify(v, (_k, x) => (x && typeof x === 'object' && !Array.isArray(x)
    ? Object.fromEntries(Object.keys(x).sort().filter((n) => x[n] !== undefined).map((n) => [n, x[n]]))
    : x));
}

/** A per-save memo of promises, at most `max` a save (the one asked for longest ago goes first). A failed one is
 *  asked again. */
export function perSave<T>(max: number): (town: Town | null, key: string, make: () => Promise<T>) => Promise<T> {
  const caches = new WeakMap<Town, Map<string, Promise<T>>>();
  const noSave = new Map<string, Promise<T>>();
  return (town, key, make) => {
    let c = town ? caches.get(town) : noSave;
    if (!c) caches.set(town!, (c = new Map()));
    const cache = c;
    let p = cache.get(key);
    if (p) cache.delete(key);              // set again below: last in the order
    else {
      p = make();
      const mine = p;
      p.catch(() => { if (cache.get(key) === mine) cache.delete(key); });
      while (cache.size >= max) cache.delete(cache.keys().next().value!);
    }
    cache.set(key, p);
    return p;
  };
}
