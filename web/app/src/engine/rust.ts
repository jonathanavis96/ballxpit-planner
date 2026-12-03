// Which engine a worker runs on: engine-rs in WebAssembly (the default, flags.ts) or web/engine (TypeScript), with the
// fallback: when the WebAssembly engine cannot load (not built, blocked, an old browser) or a call on it fails, the
// worker runs the same call on web/engine and says so. Both give the same numbers (tools/parity_check.py --engines ts,rust).

import type { Bld, Launch } from '@ballxpit/engine';
import type { WasmSearchEngine } from '@ballxpit/engine-wasm';
import type { RustCore } from './core';
import type { EngineName } from './flags';

export interface EngineChoice<T> {
  /** the engine that will run: 'rust' only when the WebAssembly engine loaded */
  engine: EngineName;
  wasm: T | null;
  /** why it fell back to web/engine, when it did */
  note?: string;
}

const msg = (err: unknown) => (err as Error)?.message ?? String(err);

/** The fallback note for a WebAssembly engine that failed (to load, or on a call). */
export const fallbackNote = (err: unknown) => `WebAssembly engine unavailable, ran on web/engine: ${msg(err)}`;

/** `want` 'rust': load the WebAssembly engine, or fall back to web/engine with a note when it fails to load. */
export async function pickEngine<T>(want: EngineName, load: () => Promise<T>): Promise<EngineChoice<T>> {
  if (want !== 'rust') return { engine: 'ts', wasm: null };
  try {
    return { engine: 'rust', wasm: await load() };
  } catch (err) {
    return { engine: 'ts', wasm: null, note: fallbackNote(err) };
  }
}

/** Run `rust` when there is a Rust engine, else (or when it throws) `ts`; reports which ran. */
export function withFallback<T>(R: RustCore | null, rust: (R: RustCore) => T, ts: () => T): { value: T; engine: EngineName; note?: string } {
  if (R) {
    try {
      return { value: rust(R), engine: 'rust' };
    } catch (err) {
      return { value: ts(), engine: 'ts', note: fallbackNote(err) };
    }
  }
  return { value: ts(), engine: 'ts' };
}

const J = (v: unknown) => JSON.stringify(v ?? null);

/** The scoring and harvest calls of core.ts on a loaded WebAssembly engine, for the town it was given (setTown). */
export function rustCore(eng: WasmSearchEngine, town: unknown): RustCore {
  const raw = eng.raw;
  raw.setTown(J(town));
  return {
    evaluateBlds: (L: Bld[], base: Bld[], opts: Record<string, unknown>, launch: Launch) =>
      JSON.parse(raw.evaluateBlds('', J(L), J(base), J(opts), J(launch))),
    harvestViewBlds: (L: Bld[], base: Bld[], opts: Record<string, unknown>, launch: Launch, buildAll: boolean, replay: 'save' | 'model' | null) =>
      JSON.parse(raw.harvestViewBlds('', J(L), J(base), J(opts), J(launch), buildAll, replay ?? '')),
  };
}

/** What ran, as the page tracks it (local.ts): the service worker's engine (score, harvest view) and the last search's. */
export interface EngineStatus {
  choice: EngineName;
  score?: { engine: EngineName; note?: string };
  search?: { engine: EngineName; note?: string };
}

const NAME: Record<EngineName, string> = {
  rust: 'engine-rs (Rust, WebAssembly) in this browser',
  ts: 'web/engine (TypeScript) in this browser',
};

/** The footer's "Engine: ..." text: the engine that ran, and why it fell back when it did. */
export function engineLabel(st: EngineStatus): string {
  const ran = [st.score, st.search].filter((x): x is { engine: EngineName; note?: string } => !!x);
  if (!ran.length) return st.choice === 'rust' ? NAME.rust : `${NAME.ts} (chosen with ?engine=ts)`;
  const fell = ran.find((x) => x.engine === 'ts' && st.choice === 'rust');
  if (fell) return `${NAME.ts}: the Rust engine did not run (${fell.note ?? 'not loaded'})`;
  if (ran.every((x) => x.engine === ran[0].engine)) return NAME[ran[0].engine] + (ran[0].engine === 'ts' ? ' (chosen with ?engine=ts)' : '');
  return `${NAME.rust}; part on ${NAME.ts}`;
}
