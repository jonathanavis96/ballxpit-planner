// The helper's native search against the page's WebAssembly one, on one save:
//   npx tsx web/app/scripts/native-search-check.ts [--save FILE] [--bxp PATH] [--seeds N] [--iters N] [--seconds S] [--aim scripted|human]
// 1. Identity: each seed's request, made as the page makes it (core.ts searchRequest, fixed --iters), run by the wasm
//    engine here and by `bxp web-search`: the layouts, launches and scores must be the same.
// 2. Speed: one search for --seconds on each (one core each), layouts tried per second.
// Prints JSON; exits 1 when a seed's result differs.
import { spawn } from 'node:child_process';
import { readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { gd, newEngine } from './engine-node';
import { loadSave, searchRequest, type SearchArgs } from '../src/engine/core';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n: string, d: string) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const save = resolve(flag('--save', join(root, 'data/raw/save/meta1.yankai')));
const bxp = resolve(flag('--bxp', join(root, 'engine-rs/target/release/bxp')));
const seeds = Number(flag('--seeds', '3'));
const iters = Number(flag('--iters', '3000'));
const seconds = Number(flag('--seconds', '20'));
const aim = flag('--aim', 'scripted');

const S = loadSave(newEngine(), gd, new Uint8Array(readFileSync(save)));
const argsOf = (k: number, o: Record<string, unknown>): SearchArgs =>
  ({ start: {}, planned: [], opts: { seed: 1 + k, seconds, aim, oneRun: aim === 'scripted', ...o }, mix: k } as unknown as SearchArgs);

/** `bxp web-search` on one request: its last report and its answer. */
function native(req: { town: unknown; opts: unknown }): Promise<{ result: Record<string, unknown>; last: Record<string, number> | null; ms: number }> {
  return new Promise((ok, fail) => {
    const t0 = performance.now();
    const p = spawn(bxp, ['web-search'], { cwd: root, env: { ...process.env, BXP_REPO: root } });
    let buf = '', last: Record<string, number> | null = null, result: Record<string, unknown> | null = null, error: string | null = null;
    p.stdout.on('data', (d) => {
      buf += d;
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const m = JSON.parse(buf.slice(0, i)); buf = buf.slice(i + 1);
        if (m.progress && !m.progress.start) last = m.progress;
        if (m.result) result = m.result;
        if (m.error) error = m.error;
      }
    });
    p.on('close', () => (result ? ok({ result, last, ms: performance.now() - t0 }) : fail(new Error(error ?? 'no answer'))));
    p.stdin.write(JSON.stringify(req) + '\n');
  });
}

const pick = (r: Record<string, unknown>) => JSON.stringify({ layout: r.layout, planned: r.planned, launch: r.launch, score: r.score, iters: r.iters, staff: r.staff });

// --write-req FILE: the page's request for seed 1 (timed), for wasm-rate.mjs, and stop
if (args.includes('--write-req')) {
  const r = searchRequest(S, argsOf(0, {}));
  writeFileSync(flag('--write-req', ''), JSON.stringify({ town: r.town, opts: r.opts }));
  process.exit(0);
}

const same: { seed: number; same: boolean; wasm: number; native: number }[] = [];
for (let k = 0; k < seeds; k++) {
  const req = searchRequest(S, argsOf(k, { iters }));
  const w = S.eng.search('', null, req.opts, () => undefined) as Record<string, unknown>;
  const n = (await native({ town: req.town, opts: req.opts })).result;
  same.push({ seed: 1 + k, same: pick(w) === pick(n), wasm: (w.score as { total: number }).total, native: (n.score as { total: number }).total });
}

// speed: the same search for `seconds` on one core each, layouts tried per second over the main search
const timed = searchRequest(S, argsOf(0, {}));
let wLast: Record<string, number> | null = null;
const tw = performance.now();
S.eng.search('', null, timed.opts, (p: Record<string, number>) => { if (!(p as unknown as { start?: unknown }).start && (p.phase ?? 1) === 1) wLast = p; });
const wasmMs = performance.now() - tw;
const nat = await native({ town: timed.town, opts: timed.opts });
const rate = (p: Record<string, number> | null) => (p && p.elapsedMs ? Math.round(p.iters / (p.elapsedMs / 1000)) : null);
const out = {
  save, bxp, aim, iters, seeds: same,
  speed: { seconds, wasm: { layoutsPerSec: rate(wLast), harvestsPerSec: wLast ? Math.round((wLast as Record<string, number>).harvests / ((wLast as Record<string, number>).elapsedMs / 1000)) : null, wallMs: Math.round(wasmMs) },
    native: { layoutsPerSec: rate(nat.last), harvestsPerSec: nat.last ? Math.round(nat.last.harvests / (nat.last.elapsedMs / 1000)) : null, wallMs: Math.round(nat.ms) } },
};
console.log(JSON.stringify(out, null, 1));
process.exit(same.every((s) => s.same) ? 0 : 1);
