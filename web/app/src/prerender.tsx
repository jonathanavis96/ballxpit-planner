// Build time only (scripts/prerender.mjs, after `vite build`): the start page as HTML, as a first-time visitor sees it before any
// script runs, written into dist/index.html so its text paints with the CSS instead of after the script. main.tsx then
// renders over that markup in place.
//
// It runs in Node, where the browser's globals do not exist: the few that the app's modules read while loading are put
// in first (an empty localStorage, the start page's address, no-op listeners), and only then is the app imported.
export async function prerender() {
  // defined, not assigned: newer Node versions have a localStorage global of their own (an accessor), which a plain
  // assignment may fail on
  const g: Record<string, unknown> = {};
  const store = new Map<string, string>();
  const noop = () => undefined;
  g.localStorage = {
    getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => { store.set(k, String(v)); },
    removeItem: (k: string) => { store.delete(k); }, clear: () => store.clear(), key: () => null, length: 0,
  };
  g.location = { hash: '#/start', search: '', pathname: '/', href: 'https://ballxpit.alldonesites.com/#/start', origin: 'https://ballxpit.alldonesites.com' };
  g.history = { replaceState: noop, pushState: noop };
  g.addEventListener = noop;
  g.removeEventListener = noop;
  g.matchMedia = () => ({ matches: false, addEventListener: noop, removeEventListener: noop, addListener: noop, removeListener: noop });
  g.requestAnimationFrame = () => 0;
  g.cancelAnimationFrame = noop;
  for (const [k, value] of Object.entries(g)) Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });

  const [{ renderToString }, { App }] = await Promise.all([import('preact-render-to-string'), import('./app')]);
  return renderToString(<App />);
}
