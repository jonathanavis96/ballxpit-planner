// The web app's score and harvest view on the Rust engine (the default) give exactly what they give on web/engine:
// core.ts evaluate / harvestView with the WebAssembly engine (engine-rs/wasm/pkg-node, built by tools/build_engine.sh)
// == without it, on the fixture save. Skipped, with a note, when pkg-node is not built.
import { existsSync, readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import gamedata from '@ballxpit/engine/data/gamedata.json';
import { layoutOf, loadGameData } from '@ballxpit/engine';
import { type Loaded, type RustCore, evaluate, harvestView, loadSave } from './core';
import { rustCore } from './rust';
import type { Layout, PlannedBuilding, ScoreOpts } from './types';

const pkg = fileURLToPath(new URL('../../../../engine-rs/wasm/pkg-node/bxp_wasm.js', import.meta.url));
const engineMjs = fileURLToPath(new URL('../../../../engine-rs/wasm/js/engine.mjs', import.meta.url));
const built = existsSync(pkg);
if (!built) console.warn(`rust-core.test: ${pkg} is not built (tools/build_engine.sh): Rust == TS check skipped`);

async function setup(): Promise<{ S: Loaded; R: RustCore }> {
  const gd = loadGameData(gamedata);
  const S = loadSave(gd, new Uint8Array(readFileSync(fileURLToPath(new URL('./fixtures/town.yankai', import.meta.url)))));
  const wasm = createRequire(import.meta.url)(pkg);
  const { createEngine } = await import(/* @vite-ignore */ engineMjs);
  return { S, R: rustCore(createEngine(wasm, gamedata), S.town) };
}

/** The town's own layout, and the same with one building moved a tile (invalid layouts are scored too). */
function layouts(S: Loaded): Layout[] {
  const own = layoutOf(S.town) as Layout;
  const ids = Object.keys(own).map(Number);
  const moved: Layout = { ...own };
  if (ids.length > 1) moved[ids[0]] = { ...own[ids[0]], x: own[ids[0]].x + 1 };
  return [own, moved];
}

describe.skipIf(!built)('Rust engine == web/engine in the app (core.ts)', () => {
  it('evaluate: human and scripted aim, a moved building, a planned building', async () => {
    const { S, R } = await setup();
    const planned: PlannedBuilding[] = [{ id: 900001, type: 'kWheatField', x: 0, y: 0, rot: 0 }];
    const cases: [Layout, PlannedBuilding[], ScoreOpts][] = [];
    for (const l of layouts(S)) cases.push([l, [], {}], [l, [], { aim: 'scripted' }]);
    cases.push([layouts(S)[0], planned, { goal: 'resources' }]);
    // a planned Gold Mine: assignStaff picks its worker on web/engine, the Rust call gets that staff
    cases.push([layouts(S)[0], [{ id: 900002, type: 'kGoldMine', x: 2, y: 2, rot: 0 }], {}]);
    for (const [l, p, o] of cases) {
      const ts = evaluate(S, l, p, o);
      const rs = evaluate(S, l, p, o, R);
      expect(rs).toEqual(ts);
    }
  }, 300_000);

  it('harvestView, with and without the planned buildings built', async () => {
    const { S, R } = await setup();
    const [own] = layouts(S);
    for (const all of [false, true]) {
      expect(harvestView(S, own, [], {}, all, R)).toEqual(harvestView(S, own, [], {}, all));
    }
  }, 300_000);
});
