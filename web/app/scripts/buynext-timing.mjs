// How long Buy next takes in a real browser (the built app: the job on the service worker, its tasks on the search
// workers), and what it answers:
//   (cd web/app/dist && python3 -m http.server 8793 --bind 127.0.0.1) &
//   node web/app/scripts/buynext-timing.mjs [http://127.0.0.1:8793] [--save FILE] [--aim human|scripted] [--hph 4.9]
//        [--runs 1] [--out FILE] [--ui] [--auto]
// Loads the save through the file input, then calls the page's engine.buyNext directly and timestamps the first
// progress line and the answer (the ranked rows). --out writes the answer's rows and order (to compare with
// `bxp buy-next --out`). --ui also times the Buy next tab: from opening it to the ranked list on screen. --auto times
// the run the page starts by itself once the save is loaded (buyStore.ts, in --aim's mode, set before the load), alone:
// the job's own total from its last log line, and the wall time from the save's load. Prints JSON.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8793';
const save = resolve(flag('--save', join(root, 'data/raw/save/meta1.yankai')));
const aim = flag('--aim', 'scripted');
const hph = Number(flag('--hph', '4.9'));
const runs = Number(flag('--runs', '1'));

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
const browser = await chromium.launch({ executablePath: chromePath() });
const page = await browser.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(String(e)));
// the job's log lines (local.ts: console.debug '[buy next] ...'), with the page's clock
const jobLog = [];
page.on('console', (m) => { if (m.text().startsWith('[buy next] ')) jobLog.push(m.text().slice(11)); });
if (args.includes('--auto')) await page.addInitScript((a) => localStorage.setItem('aimMode', a), aim);
await page.goto(`${base}/#/start`);
await page.waitForSelector('.drop');
const tLoad = Date.now();
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/);
if (args.includes('--auto')) {
  const t = Date.now();
  while (!jobLog.some((l) => / s in all$/.test(l)) && Date.now() - t < 600000) await new Promise((r) => setTimeout(r, 100));
  const last = jobLog.find((l) => / s in all$/.test(l)) ?? '';
  console.log(JSON.stringify({ save, aim, auto: true, job_s: Number((last.match(/([0-9.]+) s in all$/) ?? [])[1]),
    from_load_s: (Date.now() - tLoad) / 1000, workers: await page.evaluate(() => navigator.hardwareConcurrency),
    log: jobLog.filter((l) => !l.startsWith('  step ') && !l.startsWith('    (its')), errors }, null, 1));
  await browser.close();
  process.exit(0);
}
const times = [];
let answer = null;
for (let k = 0; k < runs; k++) {
  const r = await page.evaluate(async ({ aim, hph }) => {
    const e = globalThis.ballxpitEngine;
    const t0 = performance.now();
    let first = null, lines = 0;
    const req = { aim, harvestsPerHour: hph, harvestsPerHourSource: 'given', goldPerRun: null, steps: 5 };
    const v = await e.buyNext(req, () => { lines++; if (first === null) first = performance.now() - t0; }, new AbortController().signal);
    return {
      first_progress_s: first / 1000, answer_s: (performance.now() - t0) / 1000, progress_lines: lines,
      workers: navigator.hardwareConcurrency,
      rows: v.out.rows.map((x) => [x.key, x.label, x.gain_h]), order: v.out.order.map((x) => [x.key, x.gain_h]),
    };
  }, { aim, hph });
  times.push({ first_progress_s: r.first_progress_s, answer_s: r.answer_s, progress_lines: r.progress_lines, workers: r.workers,
    log: jobLog.splice(0).filter((l) => !l.startsWith('  step ') && !l.startsWith('    (its')) });
  answer = { rows: r.rows, order: r.order };
}
const ui = {};
if (args.includes('--ui')) {
  const t0 = Date.now();
  await page.evaluate(() => { location.hash = '#/upgrades'; });
  await page.waitForSelector('.buy-rank', { timeout: 600000 });
  ui.tab_to_ranked_s = (Date.now() - t0) / 1000;
}
if (flag('--out', null)) writeFileSync(flag('--out'), JSON.stringify(answer, null, 1));
console.log(JSON.stringify({ save: save.replace(root + '/', ''), aim, hph, times, ui, rows: answer.rows.length, errors }, null, 1));
await browser.close();
