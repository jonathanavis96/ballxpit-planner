// A sheet in its own chunk: the start page does not download or run the other sheets' code. Each chunk starts loading
// as soon as a save (or the sample town) starts loading (preloadScreens), so it is there before the sheet is shown.
import type { FunctionComponent } from 'preact';
import { useEffect, useState } from 'preact/hooks';
import { freshImport } from './staleChunk';

export interface LazyScreen extends FunctionComponent { preload(): Promise<unknown> }

/** quiet: a part of a sheet, not a sheet (the demo strip): nothing in its place while it loads, and nothing if it fails
 *  (the sheet's own block would push the page down by 60vh, and its message would stand above every sheet) */
export function lazyScreen<M>(load: () => Promise<M>, pick: (m: M) => FunctionComponent, { quiet = false } = {}): LazyScreen {
  let C: FunctionComponent | null = null;
  let p: Promise<unknown> | null = null;
  const preload = () => {
    p ??= freshImport(load).then((m) => { C = pick(m); });
    // a chunk that did not arrive (offline, or a new version of the site went live meanwhile) is asked for again
    p.catch(() => { p = null; });
    return p;
  };
  function Lazy() {
    const [failed, setFailed] = useState(false);
    const [, setReady] = useState(false);
    useEffect(() => {
      // the chunk may have arrived between this render and its effect: render again to show it
      if (C) { setReady(true); return; }
      let live = true;
      preload().then(() => { if (live) setReady(true); }, () => { if (live) setFailed(true); });
      return () => { live = false; };
    }, []);
    if (C) return <C />;
    if (quiet) return null;
    return failed
      ? <p class="lazy-failed" role="alert">This sheet did not load. Check the connection, then reload the page.</p>
      : <div class="lazy-wait" aria-busy="true" />;
  }
  return Object.assign(Lazy, { preload });
}
