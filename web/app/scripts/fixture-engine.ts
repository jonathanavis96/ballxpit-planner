// Dev only (served by `vite`, never bundled): runs the engine in the page on a decoded save from data/fixtures/, so
// screens can be screenshotted without a meta1.yankai. Used by scripts/shell-shots.mjs.
import gamedata from '../src/data/gamedata.json';
import { loadEngine } from '@ballxpit/engine-wasm';
import type { GameData, Town as EngineTown } from '../src/engine/engine-types';
import { engine } from '../src/engine';
import * as core from '../src/engine/core';
import { loadSave } from '../src/state';

export async function useFixture(town: EngineTown) {
  const eng = await loadEngine(gamedata);
  const S = core.loadSave(eng, gamedata as unknown as GameData, new TextEncoder().encode(JSON.stringify(town)));
  Object.assign(engine, {
    load: async () => ({ town: S.town, map: core.mapInfo(S), econ: core.econ(S, {}) }),
    evaluate: async (l: never, p: never, o: never) => core.evaluate(S, l, p, o),
    econ: async (o: never) => core.econ(S, o),
    harvestView: async (l: never, p: never, o: never, all: boolean) => core.harvestView(S, l, p, o, all),
    aimView: async (l: never, p: never, o: never) => core.aimView(S, l, p, o),
    bestLaunch: async (l: never, o: never) => core.bestLaunch(S, l, o),
  });
  await loadSave(new Uint8Array([0]), 'fixture.json');
}
