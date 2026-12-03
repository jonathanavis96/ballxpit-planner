// Dev scripts (npx tsx): engine-rs in WebAssembly for Node (engine-rs/wasm/pkg-node; `npm run wasm` builds it) with the
// app's game data, and the footprint helpers the scripts lay buildings out with (the engine's own footprints: typeDefs).
import gamedata from '../src/data/gamedata.json';
import type { Engine } from '@ballxpit/engine-wasm';
import { loadEngine } from '../../../engine-rs/wasm/js/node.mjs';
import type { Bld, GameData } from '../src/engine/engine-types';
import type { Cell, Rot } from '../src/engine/types';

export const gd = gamedata as unknown as GameData;
export const TILE = 1.125;
export const DEFAULT_LAUNCH = { x: 18.98130226135254, aim: [0.9053872227668762, 0.42458686232566833] as [number, number] };

/** A new engine instance (each caches one town: setTown). */
export const newEngine = (): Engine => loadEngine(gamedata) as unknown as Engine;

type Shapes = Record<string, { fp: { cells: Cell[]; w: number; h: number }[] }>;
let shapes: Shapes | null = null;
const fp = (t: string, rot: number) => (shapes ??= newEngine().typeDefs() as Shapes)[t].fp[((rot % 4) + 4) % 4];

export const tkey = (x: number, y: number) => (x + 1024) * 4096 + (y + 1024);
export const cellsOf = (b: Bld): Cell[] => fp(b.type, b.rot).cells.map(([a, c]) => [b.x + a, b.y + c]);
export const sizeOf = (b: Bld): [number, number] => [fp(b.type, b.rot).w, fp(b.type, b.rot).h];
export const centre = (b: Bld): [number, number] => {
  const [w, h] = sizeOf(b);
  return [(b.x + (w - 1) / 2) * TILE, (b.y + (h - 1) / 2) * TILE];
};
/** The rotations with distinct footprints, in order (layout.distinct_rots). */
export function distinctRots(t: string): Rot[] {
  const seen = new Set<string>();
  const out: Rot[] = [];
  for (let r = 0; r < 4; r++) {
    const k = JSON.stringify(fp(t, r).cells);
    if (!seen.has(k)) { seen.add(k); out.push(r as Rot); }
  }
  return out;
}
/** The purchased tiles of `town` as tkey values. */
export const ownedTiles = (eng: Engine, town: unknown) => new Set(eng.ownedTiles(town).map(([x, y]) => tkey(x, y)));
