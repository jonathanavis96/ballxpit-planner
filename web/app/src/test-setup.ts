// Just enough of a browser for state.ts and engine/local.ts to load in Node (vitest).
const g = globalThis as Record<string, unknown>;
const store = new Map<string, string>();
g.localStorage ??= {
  getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => void store.set(k, String(v)),
  removeItem: (k: string) => void store.delete(k), clear: () => store.clear(),
};
const session = new Map<string, string>();
g.sessionStorage ??= {
  getItem: (k: string) => session.get(k) ?? null, setItem: (k: string, v: string) => void session.set(k, String(v)),
  removeItem: (k: string) => void session.delete(k), clear: () => session.clear(),
};
g.location ??= { hash: '', search: '' };
g.addEventListener ??= () => undefined;
g.removeEventListener ??= () => undefined;
g.matchMedia ??= () => ({ matches: false });
g.document ??= { documentElement: { dataset: {}, classList: { toggle: () => false } } };
g.window ??= globalThis;
