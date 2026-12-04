// Layouts tried per second by one WebAssembly search (one core), for comparing engine builds on the same request:
//   node web/app/scripts/wasm-rate.mjs --wasm-js DIR/engine-rs/wasm/js/node.mjs --gamedata FILE --req REQ.json [--seconds S]
// REQ.json: {town, opts} as native-search-check.ts --write-req writes it (the page's request for seed 1). Prints JSON.
import { readFileSync } from 'node:fs';
import { pathToFileURL } from 'node:url';

const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const { loadEngine } = await import(pathToFileURL(flag('--wasm-js')).href);
const gd = JSON.parse(readFileSync(flag('--gamedata'), 'utf8'));
const req = JSON.parse(readFileSync(flag('--req'), 'utf8'));
const seconds = Number(flag('--seconds', '20'));
const eng = await loadEngine(gd);
let last = null;
const t0 = performance.now();
eng.search(req.town, null, { ...req.opts, seconds, wallSeconds: undefined, planWallSeconds: undefined }, (p) => {
  if (!p.start && (p.phase ?? 1) === 1 && p.elapsedMs) last = p;
});
const wall = performance.now() - t0;
console.log(JSON.stringify({ wasm: flag('--wasm-js'), seconds, iters: last?.iters, elapsedMs: last?.elapsedMs,
  layoutsPerSec: last ? Math.round(last.iters / (last.elapsedMs / 1000)) : null,
  harvestsPerSec: last?.harvests != null ? Math.round(last.harvests / (last.elapsedMs / 1000)) : null, wallMs: Math.round(wall) }));
