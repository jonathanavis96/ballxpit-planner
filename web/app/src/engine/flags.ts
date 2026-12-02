// Which engine runs the layout search in the browser: 'ts' (web/engine, the default) or 'rust' (engine-rs compiled to
// WebAssembly: the same score bit for bit, tools/parity_check.py --engines ts,rust). Rust is switched off by default
// until the maintainer turns it on. Everything else (evaluate, the views) runs on web/engine either way.
// Override: ?engine=ts or ?engine=rust in the page URL, or localStorage 'ballxpit.searchEngine'.

export type SearchEngine = 'rust' | 'ts';

export const DEFAULT_SEARCH_ENGINE: SearchEngine = 'ts';

export function searchEngine(): SearchEngine {
  const ok = (v: string | null | undefined): v is SearchEngine => v === 'rust' || v === 'ts';
  try {
    const q = new URLSearchParams(globalThis.location?.search ?? '').get('engine');
    if (ok(q)) return q;
  } catch { /* no location (tests) */ }
  try {
    const s = globalThis.localStorage?.getItem('ballxpit.searchEngine');
    if (ok(s)) return s;
  } catch { /* storage blocked */ }
  return DEFAULT_SEARCH_ENGINE;
}
