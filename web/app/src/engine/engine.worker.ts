// The engine's Web Worker: engine-rs in WebAssembly (engine-rs/wasm, loaded once per worker: its own chunk and .wasm
// file) on the save the page loaded. Two kinds run: one service worker (evaluate, econ, the harvest and aim views, the
// best launch) and one worker per search seed (the same workers run Buy next's tasks, one of them its coordinator).
// Messages: {id, op, args}; replies {id, ok, value | error} and, for a search or Buy next, {id, progress}. A search runs synchronously and reads no message until
// it ends, so the page stops it by terminating this worker (local.ts).

import type { Engine } from '@ballxpit/engine-wasm';
import type { GameData } from './engine-types';
import { type EngineProgress, type Loaded, type SearchArgs, aimView, assess, bestLaunch, buyNextDone, buyNextSoFar, buyNextStart, buyNextView, buyOpts, econ, evaluate, harvestView, loadSave, mapInfo, moveOrder, pickRows, playOrder, rankPlay, reroll, roundsNext, roundsPlan, searchOne, searchRequest } from './core';
import { searchReplyOf } from './searchReply';

let gd: GameData | null = null;
let eng: Promise<Engine> | null = null;
let S: Loaded | null = null;

type Msg = { id: number; op: string; args: unknown[] };

function need(): Loaded {
  if (!S) throw new Error('No save loaded yet.');
  return S;
}

const post = (m: unknown) => (self as unknown as Worker).postMessage(m);

self.onmessage = async (e: MessageEvent<Msg>) => {
  const { id, op, args } = e.data;
  try {
    let value: unknown;
    switch (op) {
      case 'init': {
        // the game data: given by the page, or (as the app does) this worker's own copy of the chunk, so the page
        // does not copy 208 KB of objects into every worker it starts
        gd = (args[0] as GameData | undefined) ?? ((await import('../data/gamedata.json')).default as unknown as GameData);
        // load the WebAssembly engine now, so the first score already runs on it
        eng = import('@ballxpit/engine-wasm').then((m) => m.loadEngine(gd));
        await eng;
        value = { engine: 'rust' };
        break;
      }
      case 'load': {
        S = loadSave(await eng!, gd!, args[0] as Uint8Array);
        // a search or Buy next worker only needs the save loaded (args[1]): the town, map and economy are the service
        // worker's to send, and copying them back from every worker kept the page busy when Optimise opened
        value = args[1] ? true : { town: S.town, map: mapInfo(S), econ: econ(S, {}) };
        break;
      }
      case 'evaluate': {
        const [l, p, o] = args as never[];
        const t = performance.now();
        value = { ...evaluate(need(), l, p, o), ms: performance.now() - t };
        break;
      }
      case 'moveOrder':
        value = moveOrder(need(), args[0] as never, args[1] as number);
        break;
      case 'assess': {
        const [l, p, o] = args as never[];
        value = assess(need(), l, p, o);
        break;
      }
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
      case 'reroll': {
        let last = -Infinity;
        value = reroll(need(), args[0] as never, (done, total, what) => {
          const t = performance.now();
          if (t - last >= 150) { last = t; post({ id, progress: { done, total, what } }); }
        });
        break;
      }
      case 'playOrder': {
        let last = -Infinity;
        value = playOrder(need(), args[0] as never, (done, total, what) => {
          const t = performance.now();
          if (t - last >= 150) { last = t; post({ id, progress: { done, total, what } }); }
        });
        break;
      }
      case 'rankPlay':
        value = rankPlay(need(), args[0] as never);
        break;
      case 'roundsPlan':
        value = roundsPlan(need(), args[0] as SearchArgs, args[1] as number);
        break;
      case 'roundsNext':
        value = roundsNext(need(), args[0] as never);
        break;
      case 'pickRows':
        value = pickRows(need(), args[0] as never);
        break;
      case 'buyNext': {
        let last = -Infinity;
        value = buyNextView(need(), args[0] as never, (done, what) => {
          const t = performance.now();
          if (t - last >= 150) {
            last = t;
            post({ id, progress: { done, what } });
          }
        });
        break;
      }
      // Buy next as a job on several workers (local.ts): this one's steps as its coordinator, and a helper's tasks
      case 'buyNextStart':
        value = buyNextStart(need(), args[0] as never);
        break;
      case 'buyNextDone':
        value = buyNextDone(need(), args[0] as number, args[1] as number, args[2] as string | null);
        break;
      case 'buyNextSoFar':
        value = buyNextSoFar(need(), args[0] as boolean);
        break;
      case 'buyNextBatch':
        value = need().eng.buyNextBatch(args[0] as number);
        break;
      case 'buyNextLoad':
        need().eng.buyNextLoad(buyOpts(args[0] as never), args[1] as number, args[2] as string);
        value = null;
        break;
      case 'buyNextTask': {
        const S0 = need();
        const done = S0.eng.buyNextTask(args[0] as number, args[1] as number);
        value = { done, ticks: S0.eng.buyNextTicks() };
        break;
      }
      case 'buyNextDrop':
        need().eng.buyNextDrop(args[0] as number);
        value = null;
        break;
      case 'search': {
        // throttled by wall time (each phase's elapsedMs starts again at 0); a phase change always goes through
        // (the report a phase ended on is sent before the next phase's first, so the counts add up)
        let last = -Infinity, lastPhase = 0;
        let held: EngineProgress | null = null;
        // the best layout travels only when it changed: one a throttled report carried goes with the next report sent
        let found: EngineProgress['found'];
        const send = (p: EngineProgress) => { post({ id, progress: found ? { ...p, found } : p }); found = undefined; };
        const onProgress = (p: EngineProgress) => {
          const t = performance.now();
          const ph = p.phase ?? 1;
          if (ph !== lastPhase && held) send(held);
          if (p.start) { post({ id, progress: p }); return; }
          if (p.found) found = p.found;
          if (t - last >= 400 || ph !== lastPhase) {
            last = t; lastPhase = ph; held = null;
            send(p);
          } else held = p;
        };
        value = searchReplyOf(searchOne(need(), args[0] as SearchArgs, onProgress));
        break;
      }
      case 'searchRequest':
        // the request one search gets, for the helper's native search (local.ts nativeSearch)
        value = searchRequest(need(), args[0] as SearchArgs);
        break;
      default:
        throw new Error(`unknown engine call ${op}`);
    }
    post({ id, ok: true, value });
  } catch (err) {
    post({ id, ok: false, error: (err as Error).message ?? String(err) });
  }
};
