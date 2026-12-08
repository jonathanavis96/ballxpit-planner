// A tab left open across a deploy keeps running the old page: its JavaScript, its WebAssembly engine and the game data
// bundled with them (8 Dec 2026: a harvest replay in such a tab read "Gold 0 / 658" and "Build Points 5,700 / 5,700" where
// the live build says 658 and 6,300). Every build writes /version.json ({"build": id}, served uncached: public/_headers)
// and carries the same id in the page (__BUILD_ID__, web/app/vite.config.ts). When the site's id is not the page's own
// the page is older than the site: `siteStale` turns on, and the shell (app.tsx) shows a bar with a Reload button, or
// reloads by itself when no town is loaded and so nothing can be lost.
//
// A check never raises a false alarm: a network error, a non-200 answer, text that is not JSON, a missing id, and a dev
// server (no id of its own, no version.json) all leave the flag as it was.
import { signal } from '@preact/signals';

declare const __BUILD_ID__: string | undefined;

/** The page is older than the site: a newer build went live while it was open. Never turns off again (a reload does). */
export const siteStale = signal(false);

/** this page's own build id; empty under `vite` (dev) and in tests, where the check does nothing */
export const OWN_BUILD = typeof __BUILD_ID__ === 'string' ? __BUILD_ID__ : '';
/** at most one check this often, whatever asks for it */
export const MIN_GAP_MS = 30_000;
/** while the tab is in view, a check this often */
export const EVERY_MS = 5 * 60_000;

export interface CheckEnv {
  /** the page's own build id (default: this build's) */
  own?: string;
  fetchFn?: (url: string, init: RequestInit) => Promise<Pick<Response, 'status' | 'json'>>;
  now?: () => number;
}

let inFlight = false;
let lastAt = -Infinity;

/** Forget the last check (tests). */
export function resetSiteVersion(): void {
  inFlight = false;
  lastAt = -Infinity;
  siteStale.value = false;
}

/**
 * Ask the site which build it serves; sets `siteStale` when it is not this page's own. Resolves to what happened:
 * 'stale' (the site is newer), 'same', 'skipped' (no id of its own, already stale, a check in flight or one less than
 * MIN_GAP_MS ago) or 'unknown' (the answer could not be read: nothing changes).
 */
export async function checkSiteVersion(env: CheckEnv = {}): Promise<'stale' | 'same' | 'skipped' | 'unknown'> {
  const own = env.own ?? OWN_BUILD;
  const now = (env.now ?? Date.now)();
  if (!own || siteStale.value || inFlight || now - lastAt < MIN_GAP_MS) return 'skipped';
  inFlight = true;
  lastAt = now;
  try {
    const r = await (env.fetchFn ?? ((u, i) => fetch(u, i)))('/version.json', { cache: 'no-store' });
    if (r.status !== 200) return 'unknown';
    const d = (await r.json()) as { build?: unknown } | null;
    const live = d && typeof d === 'object' ? d.build : undefined;
    if (typeof live !== 'string' || !live) return 'unknown';
    if (live === own) return 'same';
    siteStale.value = true;
    return 'stale';
  } catch {
    return 'unknown';
  } finally {
    inFlight = false;
  }
}

const RELOAD_KEY = 'bxp-site-version-reload';

/** Reload the page for a newer site, once per session (sessionStorage): whatever the site answers afterwards, it can never loop. */
export function reloadForNewSite(store: Pick<Storage, 'getItem' | 'setItem'> = sessionStorage, reload: () => void = () => location.reload()): boolean {
  try {
    if (store.getItem(RELOAD_KEY)) return false;
    store.setItem(RELOAD_KEY, '1');
  } catch {
    return false;
  }
  reload();
  return true;
}

/** Check whenever the tab comes into view and every EVERY_MS while it is in view. */
export function installSiteVersionCheck(w: Pick<Window, 'setInterval'> = window,
  d: Pick<Document, 'visibilityState' | 'addEventListener'> = document, env: CheckEnv = {}): void {
  if (!(env.own ?? OWN_BUILD)) return;
  const check = () => { if (d.visibilityState === 'visible') void checkSiteVersion(env); };
  d.addEventListener('visibilitychange', check);
  w.setInterval(check, EVERY_MS);
}
