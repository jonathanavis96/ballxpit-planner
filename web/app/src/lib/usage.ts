// Anonymous usage counts from the page (the site's Worker keeps them: scripts/usage-worker.mjs; the helper sends its own,
// helper/usage.py): one 'visit' per browser session, and each search this browser runs itself (a search the helper runs
// is counted by the helper). What goes: a random id this browser keeps (localStorage), the kind, and for a search its
// seconds, aim and frame rate. No name, no save, no town. Only on the site itself (never in development, tests or an
// automated browser: countable), fire and forget: a blocked or failed send changes nothing on the page.
import { SITE_HOST } from './links';

const URL_ = '/api/usage';
const ID_KEY = 'bxp-usage-id';
const VISIT_KEY = 'bxp-usage-visit';

type Value = string | number | boolean;

/** Counted only on the site itself, and never from an automated browser (navigator.webdriver: Playwright, Selenium,
 *  headless Chrome; on 8 Dec our own checks were 12 of the day's 13 visits). */
export function countable(loc: { hostname: string } | undefined = globalThis.location,
  nav: { webdriver?: boolean } | undefined = globalThis.navigator): boolean {
  return !!loc && loc.hostname === SITE_HOST && !nav?.webdriver;
}

function onSite(): boolean {
  try { return countable(); } catch { return false; }
}

function newId(): string {
  const b = new Uint8Array(16);
  crypto.getRandomValues(b);
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
}

/** This browser's random id (made once), or null where storage is not to be had. A browser that blocks storage throws on
 *  merely reading localStorage, so it is read inside the try. */
export function visitorId(store?: Storage | null): string | null {
  try {
    if (store === undefined) store = globalThis.localStorage ?? null;
    if (!store) return null;
    const have = store.getItem(ID_KEY);
    if (have && /^[0-9a-f]{32}$/.test(have)) return have;
    const id = newId();
    store.setItem(ID_KEY, id);
    return id;
  } catch { return null; }
}

/** The request body of one event; exported for the tests. */
export function body(id: string, kind: 'visit' | 'search', d: Record<string, Value | null | undefined> = {}): string {
  const clean: Record<string, Value> = {};
  for (const [k, v] of Object.entries(d)) {
    if (v == null || !/^[a-z]{1,12}$/.test(k)) continue;
    clean[k] = typeof v === 'number' ? Math.round(v * 100) / 100 : v;
  }
  return JSON.stringify({ src: 'site', id, kind, d: clean });
}

export function send(kind: 'visit' | 'search', d: Record<string, Value | null | undefined> = {}, fetcher: typeof fetch | null = null): void {
  try {   // a count is never worth an error: nothing here may throw into the page
    if (!fetcher && !onSite()) return;
    const id = visitorId();
    if (!id) return;
    void (fetcher ?? fetch)(URL_, { method: 'POST', body: body(id, kind, d), headers: { 'Content-Type': 'application/json' }, keepalive: true })
      .catch(() => undefined);
  } catch { /* dropped */ }
}

/** Once per browser session (a tab's sessionStorage): this visit. */
export function countVisit(): void {
  try {
    if (!onSite() || sessionStorage.getItem(VISIT_KEY)) return;
    sessionStorage.setItem(VISIT_KEY, '1');
  } catch { return; }
  send('visit');
}

/** A search this browser ran itself (WebAssembly; the helper counts its own). */
export function countSearch(secs: number, aim: string | undefined, frameDt: number | undefined, seeds: number): void {
  try {
    const hz = frameDt && frameDt > 0 ? Math.round(1 / frameDt) : null;
    send('search', { secs, aim: aim ?? null, hz: hz !== null && Number.isFinite(hz) ? hz : null, seeds, engine: 'wasm' });
  } catch { /* dropped */ }
}
