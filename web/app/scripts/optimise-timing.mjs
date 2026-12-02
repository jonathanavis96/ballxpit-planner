// Where a 10 s Optimise spends its wall time in a real browser (the built app, Web Workers):
//   (cd web/app/dist && python3 -m http.server 8791 --bind 127.0.0.1) &
//   node web/app/scripts/optimise-timing.mjs [http://127.0.0.1:8791] [--save FILE] [--seconds 10] [--aim human|scripted]
//     [--engine ts|rust] (the search engine, through the page's localStorage override; default: the page's own)
// Loads the save through the file input, then calls the page's engine.search directly and timestamps: the first
// progress report (worker start-up), the last report of the search loop, and the result. Prints JSON.
import { chromium } from 'playwright-core';
import { existsSync, readdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const root = resolve(here, '../../..');
const args = process.argv.slice(2);
const flag = (n, d) => (args.includes(n) ? args[args.indexOf(n) + 1] : d);
const base = args.find((a) => a.startsWith('http')) ?? 'http://127.0.0.1:8791';
const save = resolve(flag('--save', join(root, 'data/raw/save/meta1.yankai')));
const seconds = Number(flag('--seconds', '10'));
const aim = flag('--aim', 'human');

function chromePath() {
  const cache = join(homedir(), '.cache/ms-playwright');
  const dirs = readdirSync(cache).filter((d) => /^chromium-\d+$/.test(d)).sort((a, b) => Number(b.split('-')[1]) - Number(a.split('-')[1]));
  for (const d of dirs) for (const sub of ['chrome-linux64/chrome', 'chrome-linux/chrome']) if (existsSync(join(cache, d, sub))) return join(cache, d, sub);
  return undefined;
}
const browser = await chromium.launch({ executablePath: chromePath() });
const page = await browser.newPage();
const view = flag('--view', 'map');
const engineFlag = flag('--engine', null);
await page.addInitScript(([v, eng]) => {
  localStorage.setItem('view', v);
  if (eng) localStorage.setItem('ballxpit.searchEngine', eng);
}, [view, engineFlag]);
const errors = [];
page.on('pageerror', (e) => errors.push(String(e)));
await page.goto(`${base}/#/start`);
await page.waitForSelector('.drop');
await page.setInputFiles('input[type=file]', save);
await page.waitForURL(/#\/town/);
const out = await page.evaluate(async ({ seconds, aim }) => {
  const e = globalThis.ballxpitEngine;
  const t0 = performance.now();
  let first = null, lastLoop = null, reports = 0, lastP = null;
  const ac = new AbortController();
  const r = await e.search({}, [], { seed: 1, seconds, aim }, (p) => {
    const t = performance.now() - t0;
    reports++;
    if (first === null) first = t;
    lastLoop = t; lastP = p;
  }, ac.signal);
  const total = performance.now() - t0;
  return { first_report_s: first / 1000, last_report_s: lastLoop / 1000, total_s: total / 1000,
    searches: lastP?.searches, engines: (r.searches ?? []).map((x) => x.engine ?? 'ts'), notes: (r.searches ?? []).map((x) => x.note).filter(Boolean), iters: r.iters, reports, reportedElapsed_s: lastP ? lastP.elapsedMs / 1000 : null, timing: r.timing ?? null };
}, { seconds, aim });
const ui = { started: Date.now() };
if (args.includes('--ui')) {
  // the same search through the Optimise sheet: from the click to the proposal on screen, and the page's long tasks
  await page.evaluate(() => {
    globalThis.__long = [];
    new PerformanceObserver((l) => { for (const e of l.getEntries()) globalThis.__long.push([Math.round(e.startTime), Math.round(e.duration)]); })
      .observe({ type: 'longtask', buffered: false });
  });
  await page.evaluate(() => { location.hash = '#/optimise'; });
  await page.waitForSelector('.opt-form');
  await page.evaluate((s) => {
    const r = document.querySelector('.opt-form input[type=range]');
    r.value = String(s);
    r.dispatchEvent(new Event('input', { bubbles: true }));
  }, seconds);
  const t0 = await page.evaluate(() => performance.now());
  await page.click('.opt-form button[type=submit]');
  await page.waitForSelector('.proposal-head', { timeout: 300000 });
  const t1 = await page.evaluate(() => performance.now());
  ui.click_to_proposal_s = (t1 - t0) / 1000;
  ui.longTasks = (await page.evaluate(() => globalThis.__long)).filter(([st]) => st >= t0).map(([st, d]) => [+((st - t0) / 1000).toFixed(2), d]);
  ui.longTaskCount = ui.longTasks.length;
  ui.longTaskMs = ui.longTasks.reduce((n, [, d]) => n + d, 0);
  ui.longTasks = ui.longTasks.filter(([, d]) => d > 200).slice(0, 20);
}
console.log(JSON.stringify({ view, engine: engineFlag ?? 'page default', save: save.replace(root + '/', ''), seconds, aim, ...out, ui, errors }, null, 1));
await browser.close();
