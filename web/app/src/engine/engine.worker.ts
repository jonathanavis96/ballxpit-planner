// The engine's Web Worker: web/engine on the save the page loaded. Two kinds run: one service worker (evaluate, econ,
// the harvest and aim views) and one worker per search seed. Messages: {id, op, args}; replies {id, ok, value | error}
// and, for a search, {id, progress}. A search runs synchronously and reads no message until it ends, so the page stops
// it by terminating this worker (local.ts).
// The engine (init's args[1], src/engine/flags.ts) is engine-rs in WebAssembly by default: the search, the score
// (evaluate) and the harvest view run on it. When it cannot load, or a call on it fails, the worker runs the call on
// web/engine (the same numbers) and the reply says which ran ({engine, note}; rust.ts). Buy next always runs on
// web/engine (its worker is started with 'ts', local.ts).

import { loadGameData } from '@ballxpit/engine';
import type { GameData } from '@ballxpit/engine';
import { type Loaded, type RustCore, type SearchArgs, aimView, bestLaunch, buyNextView, econ, evaluate, harvestView, loadSave, mapInfo, searchOne, searchOptions } from './core';
import type { WasmSearchEngine } from '@ballxpit/engine-wasm';
import type { EngineName } from './flags';
import { fallbackNote, pickEngine, rustCore, withFallback } from './rust';

let gd: GameData | null = null;
let gdRaw: unknown = null;
let wasm: Promise<WasmSearchEngine> | null = null;
/** the engine init asked for, and what loading it gave (engine 'ts' + note when the WebAssembly engine failed) */
let want: EngineName = 'ts';
let ran: { engine: EngineName; note?: string } = { engine: 'ts' };
/** the scoring calls on the Rust engine for the loaded save (null: web/engine) */
let R: RustCore | null = null;

/** engine-rs in WebAssembly, loaded once per worker (its own chunk and .wasm file, fetched on first use). */
function wasmEngine(): Promise<WasmSearchEngine> {
  wasm ??= import('@ballxpit/engine-wasm').then((m) => m.loadEngine(gdRaw));
  return wasm;
}
let S: Loaded | null = null;

/** A call's value with the engine that ran it. */
function tagged<T extends object>(r: { value: T; engine: EngineName; note?: string }): T & { engine: EngineName; engineNote?: string } {
  if (r.note) {
    // a call failed on the WebAssembly engine: the rest run on web/engine (a failed instance may be left broken)
    ran = { engine: r.engine, note: r.note };
    R = null;
  }
  return { ...r.value, engine: r.engine, ...(r.note ?? ran.note ? { engineNote: r.note ?? ran.note } : {}) };
}

type Msg = { id: number; op: string; args: unknown[] };

function need(): Loaded {
  if (!S) throw new Error('No save loaded yet.');
  return S;
}

self.onmessage = async (e: MessageEvent<Msg>) => {
  const { id, op, args } = e.data;
  try {
    let value: unknown;
    switch (op) {
      case 'init': {
        gdRaw = args[0];
        gd = loadGameData(args[0]);
        want = (args[1] as EngineName | undefined) ?? 'ts';
        // load the WebAssembly engine now, so the first score already runs on it (or the fallback is known)
        const c = await pickEngine(want, wasmEngine);
        ran = { engine: c.engine, note: c.note };
        value = ran;
        break;
      }
      case 'load': {
        S = loadSave(gd!, args[0] as Uint8Array);
        R = null;
        if (want === 'rust' && ran.engine === 'rust') {
          try {
            R = rustCore(await wasmEngine(), S.town);
          } catch (err) {
            ran = { engine: 'ts', note: fallbackNote(err) };
          }
        }
        const { town } = S;
        value = { town, map: mapInfo(S), econ: econ(S, {}), engine: ran.engine, engineNote: ran.note };
        break;
      }
      case 'evaluate': {
        const [l, p, o] = args as never[];
        value = tagged(withFallback(R, (r) => evaluate(need(), l, p, o, r), () => evaluate(need(), l, p, o)));
        break;
      }
      case 'econ':
        value = econ(need(), args[0] as never);
        break;
      case 'harvestView':
        value = tagged(withFallback(R, (r) => harvestView(need(), args[0] as never, args[1] as never, args[2] as never, args[3] as boolean, r),
          () => harvestView(need(), args[0] as never, args[1] as never, args[2] as never, args[3] as boolean)));
        break;
      case 'aimView':
        value = aimView(need(), args[0] as never, args[1] as never, args[2] as never);
        break;
      case 'bestLaunch':
        value = bestLaunch(need(), args[0] as never, args[1] as never);
        break;
      case 'buyNext': {
        let last = -Infinity;
        value = buyNextView(need(), args[0] as never, (done, what) => {
          const t = performance.now();
          if (t - last >= 150) {
            last = t;
            (self as unknown as Worker).postMessage({ id, progress: { done, what } });
          }
        });
        break;
      }
      case 'search': {
        const signal = { aborted: false };
        // throttled by wall time (each phase's elapsedMs starts again at 0); a phase change always goes through
        // (the report a phase ended on is sent before the next phase's first, so the counts add up)
        let last = -Infinity, lastPhase = 0;
        let held: unknown = null;
        const post = (p: unknown) => (self as unknown as Worker).postMessage({ id, progress: p });
        const onProgress = (p: { phase?: number }) => {
          const t = performance.now();
          const ph = p.phase ?? 1;
          if (ph !== lastPhase && held) post(held);
          if (t - last >= 400 || ph !== lastPhase) {
            last = t; lastPhase = ph; held = null;
            post(p);
          } else held = p;
        };
        let engineUsed = 'ts';
        let note: string | undefined;
        let r: { layout: unknown; planned: unknown; score: { total: number }; iters: number; movesPerSec: number; launch?: unknown;
          launchExact?: unknown; aim?: unknown; staff?: unknown } | null = null;
        if ((args[1] ?? want) === 'rust') {
          try {
            const eng = await wasmEngine();
            const S0 = need();
            const a = args[0] as SearchArgs;
            let so: Record<string, unknown> = searchOptions(S0, a);
            // the page's end times (local.ts): engine-rs has no deadline, so its seconds are what is left of each
            // phase once the WebAssembly engine has loaded, without the aim report, and a report past the last end
            // stops it (the wrapper's opts.signal, read at each progress report)
            // a fixed trial-move budget (opts.iters) runs in full, as on the TS path: no end time, no hard stop
            const fixedIters = !!(a.opts.iters && a.opts.iters > 0);
            const hardEnd = fixedIters ? undefined : a.planEndAt ?? a.endAt;
            if (a.endAt !== undefined && !fixedIters) {
              const now = Date.now();
              so = { ...so, seconds: Math.max(0.05, (a.endAt - now) / 1000), aimReport: false,
                ...(a.planEndAt !== undefined ? { planSeconds: Math.max(0.05, (a.planEndAt - Math.max(now, a.endAt)) / 1000) } : {}) };
            }
            const late = { aborted: false };
            r = eng.search(S0.town, null, { ...so, signal: late }, (p) => {
              onProgress(p as { phase?: number });
              if (hardEnd !== undefined && Date.now() >= hardEnd + 250) late.aborted = true;
            }) as never;
            engineUsed = 'rust';
          } catch (err) {
            note = fallbackNote(err);
            r = null;
          }
        }
        if (!r) r = searchOne(need(), args[0] as never, onProgress, signal);
        value = { layout: r.layout, planned: r.planned, total: r.score.total, iters: r.iters, movesPerSec: r.movesPerSec,
          launch: r.launch, launchExact: r.launchExact, aim: r.aim, staff: r.staff, aborted: signal.aborted, engine: engineUsed, note };
        break;
      }
      default:
        throw new Error(`unknown engine call ${op}`);
    }
    (self as unknown as Worker).postMessage({ id, ok: true, value });
  } catch (err) {
    (self as unknown as Worker).postMessage({ id, ok: false, error: (err as Error).message ?? String(err) });
  }
};
