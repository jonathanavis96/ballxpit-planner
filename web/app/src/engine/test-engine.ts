// Tests: engine-rs in WebAssembly for Node (engine-rs/wasm/pkg-node; vitest.config.ts) with the app's game data, and
// a save loaded on its own engine instance (each instance caches one town: setTown).
import gamedata from '../data/gamedata.json';
import { loadEngine } from '@ballxpit/engine-wasm';
import type { GameData } from './engine-types';
import { type Loaded, loadSave } from './core';

export const gd = gamedata as unknown as GameData;

/** A new engine instance (its own cached town). */
export const newEngine = () => loadEngine(gamedata);

/** The save in `bytes` (a .yankai save or a decoded save's JSON) on a new engine instance. */
export async function loadTest(bytes: Uint8Array): Promise<Loaded> {
  return loadSave(await newEngine(), gd, bytes);
}
