// Browser / Web Worker entry: the WebAssembly engine (pkg-web, built by ../build.sh).
//   import { loadEngine } from "engine-rs/wasm/js/web.mjs";
//   const eng = await loadEngine(gamedataJson);          // fetches bxp_wasm_bg.wasm next to the glue
import init, * as wasm from "../pkg-web/bxp_wasm.js";
import { createEngine } from "./engine.mjs";

let ready = null;
export async function loadEngine(gamedata, wasmUrl) {
  ready ??= init(wasmUrl ? { module_or_path: wasmUrl } : undefined);
  await ready;
  return createEngine(wasm, gamedata);
}
export { PlanRefused } from "./engine.mjs";
