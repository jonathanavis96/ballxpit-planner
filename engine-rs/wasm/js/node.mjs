// Node entry: the WebAssembly engine (pkg-node, built by ../build.sh) with the web app's game data.
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { createEngine } from "./engine.mjs";

const here = dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
export const wasm = require(join(here, "..", "pkg-node", "bxp_wasm.js"));
export const GAMEDATA = join(here, "..", "..", "..", "web", "app", "src", "data", "gamedata.json");
/** The engine with the game data at `gamedata`: a file path (default: the app's bundle) or the bundle itself (an object
 *  or its JSON). Synchronous; `await loadEngine(...)` works too, as with web.mjs. */
export function loadEngine(gamedata = GAMEDATA) {
  const isPath = typeof gamedata === "string" && !gamedata.trimStart().startsWith("{");
  return createEngine(wasm, isPath ? readFileSync(gamedata, "utf8") : gamedata);
}
export { PlanRefused } from "./engine.mjs";
