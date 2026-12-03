// Which engine the web app runs: 'rust' (engine-rs compiled to WebAssembly, the default since PR #17: the same score bit
// for bit as web/engine, tools/parity_check.py --engines ts,rust) or 'ts' (web/engine, the TypeScript port). The search,
// the score (evaluate) and the harvest view run on it; the rest (map, values, aim view, writer) stays on web/engine.
// When the WebAssembly engine fails to load, every worker falls back to web/engine and says so (rust.ts; the footer).
// Override: ?engine=ts or ?engine=rust in the page URL, or localStorage 'ballxpit.searchEngine'.

export type EngineName = 'rust' | 'ts';

export const DEFAULT_ENGINE: EngineName = 'rust';

export function engineChoice(): EngineName {
  const ok = (v: string | null | undefined): v is EngineName => v === 'rust' || v === 'ts';
  try {
    const q = new URLSearchParams(globalThis.location?.search ?? '').get('engine');
    if (ok(q)) return q;
  } catch { /* no location (tests) */ }
  try {
    const s = globalThis.localStorage?.getItem('ballxpit.searchEngine');
    if (ok(s)) return s;
  } catch { /* storage blocked */ }
  return DEFAULT_ENGINE;
}
