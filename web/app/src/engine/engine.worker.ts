// The engine's Web Worker: web/engine on the save the page loaded. Two kinds run: one service worker (evaluate, econ,
// the harvest and aim views) and one worker per search seed. Messages: {id, op, args}; replies {id, ok, value | error}
// and, for a search, {id, progress}. A search runs synchronously and reads no message until it ends, so the page stops
// it by terminating this worker (local.ts).

import { loadGameData } from '@ballxpit/engine';
import type { GameData } from '@ballxpit/engine';
import { type Loaded, aimView, bestLaunch, econ, evaluate, harvestView, loadSave, mapInfo, searchOne } from './core';

let gd: GameData | null = null;
let S: Loaded | null = null;

type Msg = { id: number; op: string; args: unknown[] };

function need(): Loaded {
  if (!S) throw new Error('No save loaded yet.');
  return S;
}

self.onmessage = (e: MessageEvent<Msg>) => {
  const { id, op, args } = e.data;
  try {
    let value: unknown;
    switch (op) {
      case 'init':
        gd = loadGameData(args[0]);
        value = true;
        break;
      case 'load': {
        S = loadSave(gd!, args[0] as Uint8Array);
        const { town } = S;
        value = { town, map: mapInfo(S), econ: econ(S, {}) };
        break;
      }
      case 'evaluate':
        value = evaluate(need(), args[0] as never, args[1] as never, args[2] as never);
        break;
      case 'econ':
        value = econ(need(), args[0] as never);
        break;
      case 'harvestView':
        value = harvestView(need(), args[0] as never, args[1] as never, args[2] as never, args[3] as boolean);
        break;
      case 'aimView':
        value = aimView(need(), args[0] as never, args[1] as never, args[2] as never);
        break;
      case 'bestLaunch':
        value = bestLaunch(need(), args[0] as never, args[1] as never);
        break;
      case 'search': {
        const signal = { aborted: false };
        // throttled by wall time (each phase's elapsedMs starts again at 0); a phase change always goes through
        // (the report a phase ended on is sent before the next phase's first, so the counts add up)
        let last = -Infinity, lastPhase = 0;
        let held: unknown = null;
        const post = (p: unknown) => (self as unknown as Worker).postMessage({ id, progress: p });
        const r = searchOne(need(), args[0] as never, (p) => {
          const t = performance.now();
          const ph = p.phase ?? 1;
          if (ph !== lastPhase && held) post(held);
          if (t - last >= 400 || ph !== lastPhase) {
            last = t; lastPhase = ph; held = null;
            post(p);
          } else held = p;
        }, signal);
        value = { layout: r.layout, planned: r.planned, total: r.score.total, iters: r.iters, movesPerSec: r.movesPerSec,
          launch: r.launch, launchExact: r.launchExact, aim: r.aim, staff: r.staff, aborted: signal.aborted };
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
