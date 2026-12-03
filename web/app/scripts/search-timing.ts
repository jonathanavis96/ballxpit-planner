// Where a search's wall time goes, in one process (what one search Web Worker plus the service worker do, on engine-rs
// in WebAssembly):
//   npx tsx web/app/scripts/search-timing.ts [SAVE=data/raw/save/meta1.yankai] [--seconds 10] [--aim human|scripted]
// Prints JSON: load, the search (anneal and after), the final evaluate, and the total against the budget.
import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { evaluate, loadSave, searchOne } from '../src/engine/core';
import { gd, newEngine } from './engine-node';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n: string, d: string) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const savePath = args.find((a) => !a.startsWith('--') && !/^\d/.test(a) && !['human', 'scripted'].includes(a)) ?? join(root, 'data/raw/save/meta1.yankai');
const seconds = Number(flag('--seconds', '10'));
const aim = flag('--aim', 'human') as 'human' | 'scripted';

const t = performance.now();
const S = loadSave(newEngine(), gd, new Uint8Array(readFileSync(savePath)));
const tLoad = performance.now();
let lastProg = 0, phase1End = 0;
const r = searchOne(S, { start: {}, planned: [], opts: { aim, seed: 1, seconds } as never }, (p) => {
  lastProg = performance.now();
  if ((p.phase ?? 1) === 1) phase1End = p.elapsedMs;
});
const tSearch = performance.now();
evaluate(S, r.layout, r.planned, { aim, launch: r.launch, staff: r.staff } as never);
const tEval = performance.now();
console.log(JSON.stringify({
  save: savePath.replace(root + '/', ''), aim, budget_s: seconds,
  load_s: +((tLoad - t) / 1000).toFixed(2),
  anneal_s: +(phase1End / 1000).toFixed(2),
  after_anneal_s: +((tSearch - lastProg) / 1000).toFixed(2),
  search_s: +((tSearch - tLoad) / 1000).toFixed(2),
  evaluate_s: +((tEval - tSearch) / 1000).toFixed(2),
  total_s: +((tEval - t) / 1000).toFixed(2),
  iters: r.iters,
}));
