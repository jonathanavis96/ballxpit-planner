// A page opened before a deploy asks for code chunks by the old build's names; the new build has removed them, so the
// next lazy sheet or engine load fails ("Failed to fetch dynamically imported module: .../assets/web-B0x1kWUf.js", 5 Dec
// on Apply). The page then reloads once to pick up the new build. The search's result survives the reload: it is kept
// in the browser under its save (lib/foundStore) and shown again when that save is open. A second failure within a
// minute does not reload again (sessionStorage), so a chunk that is really missing can never loop.

const KEY = 'bxp-stale-chunk-reload';
/** reloads closer together than this are not repeated */
export const RELOAD_GAP_MS = 60_000;
const STALE = /Failed to fetch dynamically imported module|error loading dynamically imported module|Importing a module script failed|Unable to preload CSS/i;

/** Whether an error is a chunk of an earlier build that is no longer served. */
export function isStaleChunk(e: unknown): boolean {
  const m = e instanceof Error ? e.message : typeof e === 'string' ? e : (e as { message?: unknown } | null)?.message;
  return typeof m === 'string' && STALE.test(m);
}

/** Reload the page, unless it already reloaded for this within RELOAD_GAP_MS (or the storage cannot say). */
export function reloadOnce(store: Pick<Storage, 'getItem' | 'setItem'> = sessionStorage, reload: () => void = () => location.reload(),
  now = Date.now()): boolean {
  try {
    const last = Number(store.getItem(KEY) ?? 0);
    if (last && now - last < RELOAD_GAP_MS) return false;
    store.setItem(KEY, String(now));
  } catch {
    return false;
  }
  reload();
  return true;
}

/** A dynamic import that reloads the page when its chunk is from an earlier build (the error still goes to the caller). */
export function freshImport<T>(load: () => Promise<T>): Promise<T> {
  return load().catch((e: unknown) => {
    if (isStaleChunk(e)) reloadOnce();
    throw e;
  });
}

/** Vite's own preload failures and any stale-chunk error nobody caught: reload once. */
export function installStaleChunkReload(w: Pick<Window, 'addEventListener'> = window): void {
  w.addEventListener('vite:preloadError', (e: Event) => { if (reloadOnce()) e.preventDefault(); });
  w.addEventListener('unhandledrejection', (e: PromiseRejectionEvent) => { if (isStaleChunk(e.reason)) reloadOnce(); });
}
