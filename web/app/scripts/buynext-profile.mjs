// What Buy next's workers do, task by task, in a real browser: every engine worker call's start, length and worker, so a
// stall (one long task) or idle cores show up, with the CPU the browser used (from /proc, so a busy machine's queueing
// does not count).
//   node web/app/scripts/buynext-profile.mjs [https://ballxpit.alldonesites.com] [--save FILE] [--aim human|scripted]
//        [--hph 4.9] [--cores 8] [--cap 600] [--out FILE] [--alone]
import { chromium } from 'playwright-core';
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const save = resolve(flag('--save', join(root, 'data/fixtures/save-3dec-30rows/meta1.yankai')));
const aim = flag('--aim', 'human');
const cores = Number(flag('--cores', '8'));
const cap = Number(flag('--cap', '600'));
const hph = flag('--hph', '4.9');

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
/** CPU seconds of every process of this browser (its user-data-dir is in none of the others' command lines). */
function cpu(pids) {
  let s = 0;
  for (const p of pids) try { const f = readFileSync(`/proc/${p}/stat`, 'utf8').split(') ')[1].split(' '); s += (Number(f[11]) + Number(f[12])) / 100; } catch { /* gone */ }
  return s;
}
function kids(pid) {
  const all = readdirSync('/proc').filter((d) => /^\d+$/.test(d));
  const ppid = new Map();
  for (const p of all) try { ppid.set(Number(p), Number(readFileSync(`/proc/${p}/stat`, 'utf8').split(') ')[1].split(' ')[1])); } catch { /* gone */ }
  const out = [];
  const walk = (x) => { out.push(x); for (const [c, q] of ppid) if (q === x) walk(c); };
  walk(pid);
  return out;
}
const srv = await chromium.launchServer({ executablePath: chromePath() });
const pid = srv.process().pid;
const browser = await chromium.connect(srv.wsEndpoint());
const page = await browser.newPage();
const errors = [], jobLog = [];
page.on('pageerror', (e) => errors.push(String(e)));
page.on('console', (m) => { if (m.text().startsWith('[buy next] ')) jobLog.push([m.text().slice(11)]); });
await page.addInitScript((n) => {
  Object.defineProperty(navigator, 'hardwareConcurrency', { get: () => n });
  const W = globalThis.Worker;
  let k = 0;
  globalThis.__calls = [];
  globalThis.Worker = class extends W {
    constructor(...a) {
      super(...a);
      this.__k = k++;
      this.__open = new Map();
      this.addEventListener('message', (e) => {
        const c = this.__open.get(e.data?.id);
        if (c && e.data.ok !== undefined) { c.t1 = performance.now(); c.ok = e.data.ok; c.ticks = e.data.value?.ticks; this.__open.delete(e.data.id); }
      });
    }
    postMessage(m, t) {
      if (m && m.op) { const c = { w: this.__k, op: m.op, id: m.op === 'buyNextTask' ? m.args.join(':') : m.op === 'buyNextDone' ? m.args.slice(0, 2).join(':') : '', t0: performance.now() }; this.__open.set(m.id, c); globalThis.__calls.push(c); }
      return super.postMessage(m, t);
    }
  };
}, cores);
await page.goto(`${base}/#/start`);
await page.waitForSelector('.drop');
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/);
await page.waitForTimeout(2000);
// --alone: the run the page starts by itself once a save is loaded (buyStore.ts, hand aim for a save from a file) ends
// first, so the profiled run has the workers to itself
if (args.includes('--alone')) {
  const t = Date.now();
  while (!jobLog.some((l) => / s in all$/.test(l[0])) && Date.now() - t < cap * 1000) await new Promise((r) => setTimeout(r, 100));
  jobLog.length = 0;
}
const pids = kids(pid);
const c0 = cpu(pids), t0 = Date.now();
const r = await page.evaluate(async ({ aim, cap, hph }) => {
  const e = globalThis.ballxpitEngine;
  globalThis.__calls.length = 0;
  const t0 = performance.now();
  const prog = [];
  const ac = new AbortController();
  const to = setTimeout(() => ac.abort(), cap * 1000);
  let v = null, err = null;
  try {
    v = await e.buyNext({ aim, harvestsPerHour: Number(hph), harvestsPerHourSource: 'given', goldPerRun: null, steps: 5 },
      (p) => prog.push([Math.round(performance.now() - t0), p.done, p.what]), ac.signal);
  } catch (x) { err = String(x); }
  clearTimeout(to);
  const calls = globalThis.__calls.map((c) => ({ ...c, t0: Math.round(c.t0 - t0), t1: c.t1 === undefined ? null : Math.round(c.t1 - t0) }));
  return { s: (performance.now() - t0) / 1000, err, calls, prog, rows: v?.out?.rows?.map((x) => [x.key, x.label, x.gain_h]) };
}, { aim, cap, hph });
const wall = (Date.now() - t0) / 1000, used = cpu(pids) - c0;
const tasks = r.calls.filter((c) => c.op === 'buyNextTask');
const dur = (c) => (c.t1 ?? r.s * 1000) - c.t0;
const by = {};
for (const c of r.calls) { const b = (by[c.op] ??= { n: 0, s: 0, max: 0 }); b.n++; b.s += dur(c) / 1000; b.max = Math.max(b.max, dur(c) / 1000); }
const batches = {};
for (const c of tasks) { const id = c.id.split(':')[0]; const b = (batches[id] ??= { n: 0, from: Infinity, to: 0, busy: 0, max: 0, eg: '' }); b.n++; b.from = Math.min(b.from, c.t0 / 1000); b.to = Math.max(b.to, (c.t0 + dur(c)) / 1000); b.busy += dur(c) / 1000; if (dur(c) / 1000 > b.max) { b.max = dur(c) / 1000; b.eg = (c.ticks ?? []).slice(0, 2).join(' | '); } }
let gap = { s: 0 };
for (let i = 1; i < r.prog.length; i++) if (r.prog[i][0] - r.prog[i - 1][0] > gap.s * 1000) gap = { s: (r.prog[i][0] - r.prog[i - 1][0]) / 1000, at: r.prog[i - 1][0] / 1000, what: r.prog[i - 1][2] };
const sum = { base, save: save.replace(root + '/', ''), aim, cores, answer_s: r.s, err: r.err, cpu_s: used, cores_used: used / wall, rows: r.rows?.length,
  progress_lines: r.prog.length, longest_line: gap, ops: by, batches, longest: tasks.sort((a, b) => dur(b) - dur(a)).slice(0, 8).map((c) => [c.id, c.w, c.t0 / 1000, dur(c) / 1000, (c.ticks ?? []).slice(0, 2)]), log: jobLog.map((x) => x[0]).filter((l) => !l.startsWith('    (its')), errors };
console.log(JSON.stringify(sum, (k, v) => (typeof v === 'number' ? Math.round(v * 100) / 100 : v), 1));
if (flag('--out', null)) writeFileSync(flag('--out'), JSON.stringify({ ...sum, all: r }, null, 1));
await browser.close(); await srv.close();
